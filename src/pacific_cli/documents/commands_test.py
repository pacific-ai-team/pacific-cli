"""``pacific documents``: listing an organization with more documents than anyone wants to wait for, and what ``upload --wait`` tells a script."""

import json
import re
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
from click.testing import CliRunner
from pydantic import SecretStr

from pacific_cli.auth.config import PacificCliEnvironment, PacificCliSettings
from pacific_cli.auth.runtime import PacificCliRuntime
from pacific_cli.auth.types import PacificCliApiKeyCredential
from pacific_cli.documents.commands import documents_group

BASE = "http://pacific.test"


class FakeDocuments:
    """``GET /public/v1/documents`` over ``size`` documents, newest first."""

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


def test_without_a_limit_it_shows_the_newest_page_and_says_there_are_more(
    tmp_path: Path,
) -> None:
    server = FakeDocuments(10_000)

    listed = CliRunner().invoke(
        documents_group, ["list"], obj=_runtime(tmp_path, server)
    )

    assert listed.exit_code == 0, listed.output
    assert _ids(listed.stdout) == list(range(10_000, 9_950, -1))
    assert server.asked == [50], "one request, for no more than it shows"
    assert "more exist" in listed.stderr


def test_all_prints_every_page_as_it_arrives(tmp_path: Path) -> None:
    server = FakeDocuments(45)

    listed = CliRunner().invoke(
        documents_group,
        ["list", "--all"],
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
        documents_group,
        ["list", "--limit", "3", "--json"],
        obj=_runtime(tmp_path, FakeDocuments(size)),
    )

    assert listed.exit_code == 0, listed.output
    assert [doc["document_id"] for doc in json.loads(listed.stdout)] == expected


def test_a_limit_and_all_together_are_refused(tmp_path: Path) -> None:
    server = FakeDocuments(5)

    listed = CliRunner().invoke(
        documents_group,
        ["list", "--limit", "3", "--all"],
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
        documents_group,
        ["upload", *files, "--wait", *extra],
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
