"""``pacific try`` against a fake server: a first run uploads and finds the samples, a rerun only searches again."""

import re
from pathlib import Path

import httpx
import pytest
from pydantic import JsonValue, SecretStr

from pacific_cli.auth.client import PacificCliApiClient
from pacific_cli.auth.config import PacificCliEnvironment, PacificCliSettings
from pacific_cli.auth.oauth import PacificCliOAuthService
from pacific_cli.auth.profiles import PacificCliProfileService
from pacific_cli.auth.types import (
    PacificCliApiKeyCredential,
    PacificCliError,
    PacificCliProfileSource,
    PacificCliResolvedProfile,
)
from pacific_cli.documents.config import PacificCliDocumentSettings
from pacific_cli.samples.service import PacificCliSampleService
from pacific_cli.tryout.config import PACIFIC_CLI_TRY_QUERY
from pacific_cli.tryout.service import PacificCliTryService

BASE = "http://pacific.test"
SAMPLES = [sample.file_name for sample in PacificCliSampleService().list_samples()]
#: What search answers in an organization with nothing indexed: the web.
WEB_RESULT = "ludwig.guru"


class FakePacific:
    """The documents, ingest, jobs and search routes, holding what was uploaded."""

    def __init__(self) -> None:
        self.documents: list[str] = []
        self.ingested: list[list[str]] = []
        self.searches: list[bytes] = []
        #: Whether search finds the uploaded samples yet (indexing can lag).
        self.indexed = True

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/public/v1/documents":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "document_id": index,
                            "file_name": name,
                            "source": "Upload",
                            "mime_type": "application/pdf",
                            "metadata": {"labels": []},
                            "external_url": None,
                            "created_at": "2026-12-05T00:00:00Z",
                            "updated_at": "2026-12-05T00:00:00Z",
                        }
                        for index, name in enumerate(self.documents, start=1)
                    ],
                    "has_more": False,
                    "next_cursor": "",
                },
            )
        if path == "/public/v1/ingest/bulk":
            names = [
                name.decode()
                for name in re.findall(
                    rb'name="files"; filename="([^"]+)"', request.read()
                )
            ]
            self.ingested.append(names)
            self.documents.extend(names)
            return httpx.Response(
                202,
                json={
                    "data": [
                        {"file_name": name, "job_id": f"job-{name}"} for name in names
                    ]
                },
            )
        if path.startswith("/public/v1/jobs/"):
            return httpx.Response(
                200,
                json={
                    "job_id": path.rsplit("/", 1)[1],
                    "kind": "ingest",
                    "status": "running",
                    "stage": "searchable",
                    "resource_id": 7,
                },
            )
        if path == "/public/v1/search/content":
            self.searches.append(request.read())
            files = [WEB_RESULT]
            if self.indexed:
                files = [SAMPLES[0], WEB_RESULT]
            return httpx.Response(200, json={"chunks": [_chunk(n) for n in files]})
        return httpx.Response(404)


def _chunk(file_name: str) -> dict[str, JsonValue]:
    return {
        "source_name": "Uploads",
        "citation": {
            "citation_id": f"c-{file_name}",
            "content": f"Text from {file_name}",
            "url": f"{BASE}/c/{file_name}",
            "metadata": {"file_name": file_name},
        },
    }


@pytest.fixture
def server() -> FakePacific:
    return FakePacific()


def _service(
    server: FakePacific, tmp_path: Path, *, signed_in: bool = True
) -> PacificCliTryService:
    settings = PacificCliSettings(config_dir=tmp_path / "config")
    http = httpx.Client(transport=httpx.MockTransport(server.handle))
    client = PacificCliApiClient(
        PacificCliResolvedProfile(
            name="prod",
            source=PacificCliProfileSource.DEFAULT,
            base_url=BASE,
            credential=PacificCliApiKeyCredential(api_key=SecretStr("sk_live_k"))
            if signed_in
            else None,
            credential_from_environment=False,
        ),
        http=http,
        profiles=PacificCliProfileService(
            settings,
            environment=PacificCliEnvironment(
                profile=None, api_key=None, base_url=None
            ),
        ),
        oauth=PacificCliOAuthService(http, settings=settings),
        settings=settings,
    )
    return PacificCliTryService(
        client, settings=PacificCliDocumentSettings(job_poll_interval=0)
    )


def test_a_first_run_copies_uploads_and_shows_only_hits_in_the_samples(
    server: FakePacific, tmp_path: Path
) -> None:
    outcome = _service(server, tmp_path).run(tmp_path / "pacific-samples")

    assert [path.name for path in outcome.samples.files] == SAMPLES
    assert outcome.samples.kept == []
    assert server.ingested == [SAMPLES], "every sample, in one bulk upload"
    assert [item.file_name for item in outcome.uploaded] == SAMPLES
    assert outcome.skipped == []
    assert outcome.query == PACIFIC_CLI_TRY_QUERY
    assert [chunk.citation.metadata.file_name for chunk in outcome.hits] == [
        SAMPLES[0]
    ], "the web result is left out"


def test_a_rerun_reuses_the_files_and_uploads_nothing(
    server: FakePacific, tmp_path: Path
) -> None:
    directory = tmp_path / "pacific-samples"
    _service(server, tmp_path).run(directory)

    again = _service(server, tmp_path).run(directory)

    assert len(again.samples.kept) == len(SAMPLES)
    assert server.ingested == [SAMPLES], "no second upload"
    assert again.uploaded == []
    assert [item.file_name for item in again.skipped] == SAMPLES
    assert len(server.searches) == 2


def test_no_hits_in_the_samples_is_an_empty_list_not_the_web(
    server: FakePacific, tmp_path: Path
) -> None:
    server.indexed = False

    outcome = _service(server, tmp_path).run(tmp_path / "pacific-samples")

    assert outcome.hits == []


def test_signed_out_it_fails_before_writing_anything(
    server: FakePacific, tmp_path: Path
) -> None:
    directory = tmp_path / "pacific-samples"

    with pytest.raises(PacificCliError, match="signed out; run `pacific login`"):
        _service(server, tmp_path, signed_in=False).run(directory)

    assert not directory.exists()
    assert server.ingested == [] and server.searches == []
