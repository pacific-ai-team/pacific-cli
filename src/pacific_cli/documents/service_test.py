import json
import re
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr

from pacific_cli.auth.client import PacificCliApiClient
from pacific_cli.auth.config import PacificCliEnvironment, PacificCliSettings
from pacific_cli.auth.oauth import PacificCliOAuthService
from pacific_cli.auth.profiles import PacificCliProfileService
from pacific_cli.auth.types import (
    PacificCliApiError,
    PacificCliApiKeyCredential,
    PacificCliError,
    PacificCliProfileSource,
    PacificCliResolvedProfile,
)
from pacific_cli.documents.config import PacificCliDocumentSettings
from pacific_cli.documents.service import PacificCliDocumentService
from pacific_cli.documents.types import (
    PacificCliDocumentsPage,
    PacificCliJobId,
    PacificCliJobStatus,
)

BASE = "http://pacific.test"


class FakeIngest:
    """The ingest, jobs and documents routes, recording what each call carried."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, bytes]] = []
        self.refuse_bulk_call: int | None = None
        self.drop_bulk_call: int | None = None
        self.job_polls: dict[str, int] = {}
        self.corpus = [1, 2, 3, 4, 5]
        self.page_sizes: list[int] = []
        #: A listing too slow for the proxy in front of the server.
        self.list_times_out = False

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        body = request.read()
        self.calls.append((path, body))
        if path == "/public/v1/ingest":
            return httpx.Response(
                202, json={"job_id": "job-single", "stage": "received"}
            )
        if path == "/public/v1/ingest/bulk":
            bulk_calls = sum(1 for called, _ in self.calls if called == path)
            if bulk_calls == self.drop_bulk_call:
                raise httpx.ConnectError("Connection reset by peer", request=request)
            if bulk_calls == self.refuse_bulk_call:
                return httpx.Response(
                    422,
                    json={
                        "detail": {
                            "reason": "files_refused",
                            "files": [
                                {"file_name": "e.exe", "error_code": "unsupported_type"}
                            ],
                        }
                    },
                )
            names = re.findall(rb'name="files"; filename="([^"]+)"', body)
            return httpx.Response(
                202,
                json={
                    "data": [
                        {"file_name": name.decode(), "job_id": f"job-{name.decode()}"}
                        for name in names
                    ]
                },
            )
        if path.startswith("/public/v1/jobs/"):
            job_id = path.rsplit("/", 1)[1]
            polls = self.job_polls[job_id] = self.job_polls.get(job_id, 0) + 1
            stage = "received" if polls < 2 else "searchable"
            return httpx.Response(
                200,
                json={
                    "job_id": job_id,
                    "kind": "ingest",
                    "status": "running",
                    "stage": stage,
                    "resource_id": 7,
                },
            )
        if path == "/public/v1/documents" and self.list_times_out:
            return httpx.Response(
                524,
                text="<html><head><title>524: A timeout occurred</title></head></html>",
                headers={"content-type": "text/html"},
            )
        if path == "/public/v1/documents":
            # Pages through ``corpus`` as the route does: at most ``limit`` a page,
            # the cursor being where the next page starts.
            start = int(request.url.params.get("cursor", "0"))
            size = int(request.url.params["limit"])
            self.page_sizes.append(size)
            rows = self.corpus[start : start + size]
            end = start + len(rows)
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "document_id": row,
                            "file_name": f"{row}.pdf",
                            "source": "Upload",
                            "mime_type": "application/pdf",
                            "metadata": {"labels": ["board"]},
                            "external_url": None,
                            "created_at": "2026-11-25T00:00:00Z",
                            "updated_at": "2026-11-25T00:00:00Z",
                        }
                        for row in rows
                    ],
                    "has_more": end < len(self.corpus),
                    "next_cursor": str(end),
                },
            )
        return httpx.Response(404)


@pytest.fixture
def ingest() -> FakeIngest:
    return FakeIngest()


def _service(
    ingest: FakeIngest,
    tmp_path: Path,
    *,
    batch: int = 100,
    wait_timeout: timedelta = timedelta(minutes=15),
) -> PacificCliDocumentService:
    settings = PacificCliSettings(config_dir=tmp_path)
    http = httpx.Client(transport=httpx.MockTransport(ingest.handle))
    client = PacificCliApiClient(
        PacificCliResolvedProfile(
            name=None,
            source=PacificCliProfileSource.ENVIRONMENT_ONLY,
            base_url=BASE,
            credential=PacificCliApiKeyCredential(api_key=SecretStr("sk_live_key")),
            credential_from_environment=True,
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
    return PacificCliDocumentService(
        client,
        settings=PacificCliDocumentSettings(
            upload_batch_size=batch,
            documents_page_size=2,
            job_poll_interval=0,
            job_wait_timeout=wait_timeout,
        ),
    )


def _files(tmp_path: Path, *names: str) -> list[Path]:
    paths = [tmp_path / name for name in names]
    for path in paths:
        path.write_bytes(b"%PDF-1.4 " + path.name.encode())
    return paths


def test_metadata_groups_repeated_attributes_and_lowercases_labels() -> None:
    metadata = PacificCliDocumentService.metadata(
        labels=["Board", "refcode:R100", "board"],
        attributes=["deal_stage=diligence", "region=emea", "region=us"],
    )

    assert metadata.labels == ["board", "refcode:r100"]
    assert metadata.attributes.root == {
        "deal_stage": ["diligence"],
        "region": ["emea", "us"],
    }


@pytest.mark.parametrize(
    ("attributes", "message"),
    [
        (["no-separator"], "KEY=VALUE"),
        (["=value"], "KEY=VALUE"),
        (["k="], "would be refused"),
    ],
)
def test_metadata_the_server_would_refuse_is_refused_before_upload(
    attributes: list[str], message: str
) -> None:
    with pytest.raises(PacificCliError, match=message):
        PacificCliDocumentService.metadata(labels=[], attributes=attributes)


def test_one_file_goes_to_ingest_with_its_metadata_part(
    ingest: FakeIngest, tmp_path: Path
) -> None:
    service = _service(ingest, tmp_path)
    metadata = service.metadata(labels=["board"], attributes=["deal_stage=diligence"])

    started = service.upload(_files(tmp_path, "deck.pdf"), metadata=metadata)

    assert [(item.file_name, item.job_id) for item in started] == [
        ("deck.pdf", "job-single")
    ]
    ((path, body),) = ingest.calls
    assert path == "/public/v1/ingest"
    assert b'name="file"; filename="deck.pdf"' in body
    sent = re.search(rb'name="metadata"\r\n\r\n(.+?)\r\n', body)
    assert sent is not None
    assert json.loads(sent.group(1)) == {
        "labels": ["board"],
        "attributes": {"deal_stage": ["diligence"]},
    }


def test_many_files_go_to_bulk_ingest_in_batches(
    ingest: FakeIngest, tmp_path: Path
) -> None:
    service = _service(ingest, tmp_path, batch=2)

    started = service.upload(
        _files(tmp_path, "a.pdf", "b.pdf", "c.pdf"),
        metadata=service.metadata(labels=["board"], attributes=[]),
    )

    assert [item.job_id for item in started] == ["job-a.pdf", "job-b.pdf", "job-c.pdf"]
    assert [path for path, _ in ingest.calls] == ["/public/v1/ingest/bulk"] * 2
    assert all(b'"labels":["board"]' in body for _, body in ingest.calls)


def test_a_refused_later_batch_names_what_was_already_accepted(
    ingest: FakeIngest, tmp_path: Path
) -> None:
    service = _service(ingest, tmp_path, batch=2)
    ingest.refuse_bulk_call = 2

    with pytest.raises(
        PacificCliError,
        match=r"Already accepted from earlier batches: a.pdf \(job-a.pdf\)",
    ):
        service.upload(
            _files(tmp_path, "a.pdf", "b.pdf", "e.exe"),
            metadata=service.metadata(labels=[], attributes=[]),
        )


def test_a_dropped_connection_on_a_later_batch_keeps_the_accepted_jobs(
    ingest: FakeIngest, tmp_path: Path
) -> None:
    service = _service(ingest, tmp_path, batch=2)
    ingest.drop_bulk_call = 2

    with pytest.raises(PacificCliError) as raised:
        service.upload(
            _files(tmp_path, "a.pdf", "b.pdf", "c.pdf"),
            metadata=service.metadata(labels=[], attributes=[]),
        )

    message = raised.value.message
    assert "Could not reach http://pacific.test/public/v1/ingest/bulk" in message
    assert (
        "Already accepted from earlier batches: a.pdf (job-a.pdf), b.pdf (job-b.pdf)"
        in message
    )


def test_a_dropped_connection_on_the_first_batch_is_the_network_error_itself(
    ingest: FakeIngest, tmp_path: Path
) -> None:
    """Nothing was accepted, so there is nothing to name; the root command reports it."""
    service = _service(ingest, tmp_path, batch=2)
    ingest.drop_bulk_call = 1

    with pytest.raises(httpx.ConnectError):
        service.upload(
            _files(tmp_path, "a.pdf", "b.pdf", "c.pdf"),
            metadata=service.metadata(labels=[], attributes=[]),
        )


def test_a_missing_file_is_refused_before_anything_is_sent(
    ingest: FakeIngest, tmp_path: Path
) -> None:
    with pytest.raises(PacificCliError, match="Not a file"):
        _service(ingest, tmp_path).upload(
            [tmp_path / "absent.pdf"],
            metadata=PacificCliDocumentService.metadata(labels=[], attributes=[]),
        )
    assert ingest.calls == []


def test_wait_returns_once_each_document_is_searchable(
    ingest: FakeIngest, tmp_path: Path
) -> None:
    jobs = _service(ingest, tmp_path).wait_until_searchable(
        [PacificCliJobId("job-a"), PacificCliJobId("job-b")]
    )

    assert [(job.job_id, job.status, job.resource_id) for job in jobs] == [
        ("job-a", PacificCliJobStatus.RUNNING, 7),
        ("job-b", PacificCliJobStatus.RUNNING, 7),
    ]
    assert ingest.job_polls == {"job-a": 2, "job-b": 2}


def _listed(pages: Iterator[PacificCliDocumentsPage]) -> tuple[list[int], bool]:
    seen = list(pages)
    return [doc.document_id for page in seen for doc in page.data], seen[-1].has_more


def test_every_page_is_read_only_when_asked_for(
    ingest: FakeIngest, tmp_path: Path
) -> None:
    service = _service(ingest, tmp_path)

    assert _listed(service.document_pages(limit=None)) == ([1, 2, 3, 4, 5], False)
    assert ingest.page_sizes == [2, 2, 2]


def test_a_limit_asks_for_no_more_than_it_shows_and_says_more_exist(
    ingest: FakeIngest, tmp_path: Path
) -> None:
    service = _service(ingest, tmp_path)

    assert _listed(service.document_pages(limit=3)) == ([1, 2, 3], True)
    assert ingest.page_sizes == [2, 1], "never a full page past the limit"


def test_a_listing_too_slow_for_the_proxy_stops_skip_existing_before_any_upload(
    ingest: FakeIngest, tmp_path: Path
) -> None:
    ingest.list_times_out = True
    deck = tmp_path / "deck.pdf"
    deck.write_bytes(b"%PDF-1.4")

    service = _service(ingest, tmp_path)

    with pytest.raises(PacificCliApiError) as refused:
        service.skip_existing(
            [deck], metadata=service.metadata(labels=["board"], attributes=[])
        )

    assert refused.value.message.startswith(
        "524 from GET /public/v1/documents: 524: A timeout occurred"
    )
    assert "Nothing was uploaded" in refused.value.message
    assert [path for path, _ in ingest.calls] == ["/public/v1/documents"]


def test_a_wait_that_runs_out_names_the_jobs_still_going(
    ingest: FakeIngest, tmp_path: Path
) -> None:
    service = _service(ingest, tmp_path, wait_timeout=timedelta(0))

    with pytest.raises(PacificCliError, match=r"1 job\(s\) not searchable.*: job-a"):
        service.wait_until_searchable([PacificCliJobId("job-a")])
