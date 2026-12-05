"""``pacific documents``: listing an organization with more documents than anyone wants to wait for, and what ``upload --wait`` tells a script."""

import json
import re
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
from click.testing import CliRunner, Result
from pydantic import SecretStr

from pacific_cli.auth.config import PacificCliEnvironment, PacificCliSettings
from pacific_cli.auth.runtime import PacificCliRuntime
from pacific_cli.auth.types import PacificCliApiKeyCredential
from pacific_cli.documents.commands import ls_command, upload_command

BASE = "http://pacific.test"


class FakeDocuments:
    """``GET /public/v1/documents`` over ``size`` documents, in the order the server pages them."""

    def __init__(self, size: int) -> None:
        self.corpus = list(range(size, 0, -1))
        self.asked: list[int] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/public/v1/documents"
        start = int(request.url.params.get("cursor", "0"))
        limit = int(request.url.params["limit"])
        self.asked.append(limit)
        rows = self.corpus[start : start + limit]
        end = start + len(rows)
        return httpx.Response(
            200,
            json={
                "data": [
                    {
                        "document_id": row,
                        "file_name": f"doc-{row}.pdf",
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


def _runtime(
    tmp_path: Path,
    server: FakeDocuments,
    *,
    handle: Callable[[httpx.Request], httpx.Response] | None = None,
) -> PacificCliRuntime:
    runtime = PacificCliRuntime(
        PacificCliSettings(config_dir=tmp_path),
        environment=PacificCliEnvironment(profile=None, api_key=None, base_url=None),
        http=httpx.Client(transport=httpx.MockTransport(handle or server.handle)),
        requested_profile=None,
    )
    runtime.profiles.add("prod", base_url=BASE, make_current=True)
    runtime.profiles.save_credential(
        "prod", credential=PacificCliApiKeyCredential(api_key=SecretStr("sk_live_k"))
    )
    return runtime


def _ids(output: str) -> list[int]:
    return [
        int(line.split()[0])
        for line in output.splitlines()
        if line.strip()[:1].isdigit()
    ]


def test_without_a_limit_it_shows_the_first_page_and_says_there_are_more(
    tmp_path: Path,
) -> None:
    server = FakeDocuments(10_000)

    listed = CliRunner().invoke(ls_command, [], obj=_runtime(tmp_path, server))

    assert listed.exit_code == 0, listed.output
    assert _ids(listed.stdout) == list(range(10_000, 9_950, -1))
    assert server.asked == [50], "one request, for no more than it shows"
    assert "more exist" in listed.stderr


def test_all_prints_every_page_as_it_arrives(tmp_path: Path) -> None:
    server = FakeDocuments(45)

    listed = CliRunner().invoke(
        ls_command,
        ["--all"],
        obj=_runtime(tmp_path, server),
        env={"PACIFIC_CLI_DOCUMENTS_PAGE_SIZE": "20"},
    )

    assert listed.exit_code == 0, listed.output
    assert _ids(listed.stdout) == list(range(45, 0, -1))
    assert server.asked == [20, 20, 20]
    assert "more exist" not in listed.stderr


@pytest.mark.parametrize(("size", "expected"), [(5, [5, 4, 3]), (0, [])])
def test_json_is_one_array_however_many_pages(
    tmp_path: Path, size: int, expected: list[int]
) -> None:
    listed = CliRunner().invoke(
        ls_command,
        ["--limit", "3", "--json"],
        obj=_runtime(tmp_path, FakeDocuments(size)),
    )

    assert listed.exit_code == 0, listed.output
    assert [doc["document_id"] for doc in json.loads(listed.stdout)] == expected


def test_a_limit_and_all_together_are_refused(tmp_path: Path) -> None:
    server = FakeDocuments(5)

    listed = CliRunner().invoke(
        ls_command,
        ["--limit", "3", "--all"],
        obj=_runtime(tmp_path, server),
    )

    assert listed.exit_code == 2
    assert server.asked == []


class FakeUploads:
    """Bulk ingest, and each job settling as ``outcomes`` says (searchable by default)."""

    def __init__(self, outcomes: dict[str, tuple[str, str | None, str | None]]) -> None:
        self.outcomes = outcomes

    def handle(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/public/v1/ingest/bulk":
            names = re.findall(rb'filename="([^"]+)"', request.read())
            return httpx.Response(
                202,
                json={
                    "data": [
                        {"file_name": name.decode(), "job_id": f"job-{name.decode()}"}
                        for name in names
                    ]
                },
            )
        job_id = request.url.path.rsplit("/", 1)[1]
        status, stage, error = self.outcomes.get(
            job_id, ("running", "searchable", None)
        )
        return httpx.Response(
            200,
            json={
                "job_id": job_id,
                "kind": "ingest",
                "status": status,
                "stage": stage,
                "resource_id": None if error else 7,
                "error": error,
            },
        )


def _upload(tmp_path: Path, uploads: FakeUploads, *extra: str):
    files = []
    for name in ("a.pdf", "b.pdf"):
        path = tmp_path / name
        path.write_bytes(b"%PDF-1.4")
        files.append(str(path))
    return CliRunner().invoke(
        upload_command,
        [*files, "--wait", *extra],
        obj=_runtime(tmp_path / "config", FakeDocuments(0), handle=uploads.handle),
        env={"PACIFIC_CLI_JOB_POLL_INTERVAL": "PT0S"},
    )


def test_wait_exits_cleanly_when_every_document_is_searchable(tmp_path: Path) -> None:
    result = _upload(tmp_path, FakeUploads({}))

    assert result.exit_code == 0, result.output
    assert "searchable" in result.stdout


@pytest.mark.parametrize("status", ["failed", "cancelled"])
def test_wait_prints_every_result_then_fails_for_a_stopped_upload(
    tmp_path: Path, status: str
) -> None:
    uploads = FakeUploads({"job-b.pdf": (status, None, "Unsupported file")})

    result = _upload(tmp_path, uploads)

    assert result.exit_code == 1
    assert "a.pdf" in result.stdout and "b.pdf" in result.stdout
    assert "Unsupported file" in result.stdout
    assert "1 of 2 upload(s) failed or were cancelled: b.pdf" in result.stderr


def test_wait_json_stays_one_valid_array_when_an_upload_failed(tmp_path: Path) -> None:
    uploads = FakeUploads({"job-a.pdf": ("failed", None, "Corrupt PDF")})

    result = _upload(tmp_path, uploads, "--json")

    assert result.exit_code == 1
    jobs = json.loads(result.stdout)
    assert [(job["job_id"], job["status"]) for job in jobs] == [
        ("job-a.pdf", "failed"),
        ("job-b.pdf", "running"),
    ]
    assert "a.pdf" in result.stderr


class FakeLibrary:
    """Documents already uploaded, and the ingest routes, recording each file sent."""

    def __init__(self, existing: list[tuple[int, str, list[str]]]) -> None:
        self.existing = existing
        self.calls: list[tuple[str, str]] = []
        self.sent: list[str] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.calls.append((request.method, path))
        if path == "/public/v1/documents":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "document_id": document_id,
                            "file_name": name,
                            "source": "Upload",
                            "metadata": {"labels": labels},
                            "created_at": "2026-11-25T00:00:00Z",
                            "updated_at": "2026-11-25T00:00:00Z",
                        }
                        for document_id, name, labels in self.existing
                    ],
                    "has_more": False,
                    "next_cursor": "",
                },
            )
        if path in ("/public/v1/ingest", "/public/v1/ingest/bulk"):
            names = [
                n.decode() for n in re.findall(rb'filename="([^"]+)"', request.read())
            ]
            self.sent.extend(names)
            if path == "/public/v1/ingest":
                return httpx.Response(202, json={"job_id": f"job-{names[0]}"})
            return httpx.Response(
                202,
                json={"data": [{"file_name": n, "job_id": f"job-{n}"} for n in names]},
            )
        return httpx.Response(404, json={"detail": "Not Found"})


def _upload_skipping(tmp_path: Path, library: FakeLibrary, *extra: str) -> Result:
    files = []
    for name in ("a.pdf", "b.pdf"):
        path = tmp_path / name
        path.write_bytes(b"%PDF-1.4")
        files.append(str(path))
    return CliRunner().invoke(
        upload_command,
        [*files, "-l", "Demo", "-l", "tier:general", *extra],
        obj=_runtime(tmp_path / "config", FakeDocuments(0), handle=library.handle),
    )


def test_skip_existing_sends_only_the_files_not_already_uploaded(
    tmp_path: Path,
) -> None:
    library = FakeLibrary([(11, "a.pdf", ["tier:general", "demo"])])

    result = _upload_skipping(tmp_path, library, "--skip-existing")

    assert result.exit_code == 0, result.output
    assert library.sent == ["b.pdf"]
    assert "Skipped a.pdf: already uploaded as document 11" in result.stderr
    assert "job-b.pdf" in result.stdout


def test_a_name_uploaded_with_other_labels_stops_everything(tmp_path: Path) -> None:
    library = FakeLibrary([(11, "a.pdf", ["demo", "tier:restricted"])])

    result = _upload_skipping(tmp_path, library, "--skip-existing")

    assert result.exit_code == 1
    assert library.sent == [], "nothing is sent, not even b.pdf"
    assert "Nothing was uploaded" in result.stderr
    assert "a.pdf: document 11 has labels ['demo', 'tier:restricted']" in result.stderr
    assert "not ['demo', 'tier:general']" in result.stderr


def test_everything_already_uploaded_sends_nothing_and_json_stays_an_array(
    tmp_path: Path,
) -> None:
    library = FakeLibrary(
        [
            (11, "a.pdf", ["demo", "tier:general"]),
            (12, "b.pdf", ["demo", "tier:general"]),
        ]
    )

    result = _upload_skipping(tmp_path, library, "--skip-existing", "--json")

    assert result.exit_code == 0, result.output
    assert library.sent == []
    assert json.loads(result.stdout) == []
    assert "Nothing to upload." in result.stderr


def test_attributes_are_said_not_to_be_compared(tmp_path: Path) -> None:
    library = FakeLibrary([(11, "a.pdf", ["demo", "tier:general"])])

    result = _upload_skipping(tmp_path, library, "-a", "region=emea", "--skip-existing")

    assert result.exit_code == 0, result.output
    assert "Attributes were not compared" in result.stderr


def test_without_the_flag_nothing_is_listed_and_every_file_is_sent(
    tmp_path: Path,
) -> None:
    library = FakeLibrary([(11, "a.pdf", ["demo", "tier:general"])])

    result = _upload_skipping(tmp_path, library)

    assert result.exit_code == 0, result.output
    assert ("GET", "/public/v1/documents") not in library.calls
    assert library.sent == ["a.pdf", "b.pdf"]


def test_an_empty_listing_says_so_and_what_to_try(tmp_path: Path) -> None:
    listed = CliRunner().invoke(
        ls_command, [], obj=_runtime(tmp_path, FakeDocuments(0))
    )

    assert listed.exit_code == 0, listed.output
    assert listed.output == "No documents yet. Try `pacific try`.\n"
