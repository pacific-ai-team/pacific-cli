"""Document uploads, the jobs they start, and the documents list."""

from __future__ import annotations

import itertools
import time
from collections.abc import Iterator, Sequence
from http import HTTPMethod
from pathlib import Path
from urllib.parse import quote

import httpx
from pydantic import ValidationError

from pacific_cli.auth.client import PacificCliApiClient
from pacific_cli.auth.types import (
    PacificCliApiError,
    PacificCliError,
    PacificCliUploadPart,
)
from pacific_cli.documents.config import (
    PACIFIC_CLI_ATTRIBUTE_SEPARATOR,
    PACIFIC_CLI_BULK_INGEST_FILES_FIELD,
    PACIFIC_CLI_BULK_INGEST_PATH,
    PACIFIC_CLI_DOCUMENTS_PATH,
    PACIFIC_CLI_GATEWAY_TIMEOUTS,
    PACIFIC_CLI_INGEST_FILE_FIELD,
    PACIFIC_CLI_INGEST_METADATA_FIELD,
    PACIFIC_CLI_INGEST_PATH,
    PACIFIC_CLI_JOBS_PATH,
    PacificCliDocumentSettings,
)
from pacific_cli.documents.types import (
    PacificCliBulkIngestReceipt,
    PacificCliDocument,
    PacificCliDocumentsPage,
    PacificCliIngestReceipt,
    PacificCliIngestStage,
    PacificCliJob,
    PacificCliJobId,
    PacificCliJobStatus,
    PacificCliSkippedUpload,
    PacificCliUploadAttributes,
    PacificCliUploadMetadata,
    PacificCliUploadPlan,
    PacificCliUploadStarted,
)


class PacificCliDocumentService:
    """Uploads files, waits for them to become searchable, and lists what the caller can read."""

    def __init__(
        self, client: PacificCliApiClient, *, settings: PacificCliDocumentSettings
    ) -> None:
        self._client = client
        self._settings = settings

    @staticmethod
    def metadata(
        *, labels: Sequence[str], attributes: Sequence[str]
    ) -> PacificCliUploadMetadata:
        """The upload's metadata from ``--label`` and ``--attr KEY=VALUE`` options.

        A malformed option is refused before any file is sent; the server's caps
        on how many keys and values a document holds are the server's to enforce.
        """
        given = []
        for text in attributes:
            key, separator, value = text.partition(PACIFIC_CLI_ATTRIBUTE_SEPARATOR)
            if not separator or not key.strip():
                raise PacificCliError(f"--attr takes KEY=VALUE; got {text!r}")
            given.append((key.strip(), value))
        # A key given twice keeps both values, in the order given.
        keys = dict.fromkeys(key for key, _value in given)
        try:
            return PacificCliUploadMetadata(
                labels=list(labels),
                attributes=PacificCliUploadAttributes(
                    {
                        key: [value for name, value in given if name == key]
                        for key in keys
                    }
                ),
            )
        except ValidationError as exc:
            problems = "; ".join(error["msg"] for error in exc.errors())
            raise PacificCliError(f"The metadata would be refused: {problems}") from exc

    def upload(
        self, paths: Sequence[Path], *, metadata: PacificCliUploadMetadata
    ) -> list[PacificCliUploadStarted]:
        """Send the files with one set of metadata; every file is labelled alike.

        One file goes to ``/ingest``, whose refusal names the file's problem;
        more go to ``/ingest/bulk`` in batches, each accepted whole or not at all.
        """
        missing = [str(path) for path in paths if not path.is_file()]
        if missing:
            raise PacificCliError(f"Not a file: {', '.join(missing)}")
        form = {PACIFIC_CLI_INGEST_METADATA_FIELD: metadata.model_dump_json()}
        if len(paths) == 1:
            (path,) = paths
            response = self._client.request(
                HTTPMethod.POST,
                path=PACIFIC_CLI_INGEST_PATH,
                form=form,
                files=[
                    PacificCliUploadPart(field=PACIFIC_CLI_INGEST_FILE_FIELD, path=path)
                ],
            )
            receipt = PacificCliIngestReceipt.model_validate_json(response.content)
            return [PacificCliUploadStarted(file_name=path.name, job_id=receipt.job_id)]
        started: list[PacificCliUploadStarted] = []
        for batch in itertools.batched(paths, self._settings.upload_batch_size):
            try:
                response = self._client.request(
                    HTTPMethod.POST,
                    path=PACIFIC_CLI_BULK_INGEST_PATH,
                    form=form,
                    files=[
                        PacificCliUploadPart(
                            field=PACIFIC_CLI_BULK_INGEST_FILES_FIELD, path=path
                        )
                        for path in batch
                    ],
                )
            except (PacificCliApiError, httpx.TransportError) as exc:
                # A refusal and a dropped connection alike: the earlier batches'
                # jobs are running, and a retry of the whole command would
                # upload those files a second time.
                if not started:
                    raise
                reason = (
                    exc.message
                    if isinstance(exc, PacificCliApiError)
                    else f"Could not reach {exc.request.url}: {exc}"
                )
                accepted = ", ".join(
                    f"{item.file_name} ({item.job_id})" for item in started
                )
                raise PacificCliError(
                    f"{reason}\nAlready accepted from earlier batches: {accepted}"
                ) from exc
            started.extend(
                PacificCliUploadStarted(file_name=item.file_name, job_id=item.job_id)
                for item in PacificCliBulkIngestReceipt.model_validate_json(
                    response.content
                ).data
            )
        return started

    def skip_existing(
        self, paths: Sequence[Path], *, metadata: PacificCliUploadMetadata
    ) -> PacificCliUploadPlan:
        """Which of ``paths`` are already uploaded, from one pass over every document the caller can read.

        A document with the file's name and the same labels counts as the file,
        so it is skipped. One with the name and other labels is refused before
        anything is sent: uploading would make a second copy, and skipping would
        leave the file carrying labels nobody asked for. Attributes are not
        compared, because the documents list does not return them.
        """
        wanted = {path.name for path in paths}
        by_name: dict[str, list[PacificCliDocument]] = {}
        try:
            for page in self.document_pages(limit=None):
                for document in page.data:
                    if document.file_name in wanted:
                        by_name.setdefault(document.file_name, []).append(document)
        except PacificCliApiError as exc:
            if exc.status_code not in PACIFIC_CLI_GATEWAY_TIMEOUTS:
                raise
            raise PacificCliApiError(
                f"{exc.message}\n--skip-existing reads every document you can read to "
                "find copies, and the server did not finish listing them. Nothing was "
                "uploaded. In an organization this large, upload without "
                "--skip-existing (a rerun then makes copies).",
                status_code=exc.status_code,
                body=exc.body,
            ) from exc
        labels = sorted(set(metadata.labels))
        to_upload: list[Path] = []
        skipped: list[PacificCliSkippedUpload] = []
        conflicts: list[str] = []
        for path in paths:
            found = by_name.get(path.name, [])
            same = next(
                (doc for doc in found if sorted(set(doc.metadata.labels)) == labels),
                None,
            )
            if same is not None:
                skipped.append(
                    PacificCliSkippedUpload(
                        file_name=path.name, document_id=same.document_id
                    )
                )
            elif found:
                conflicts.append(
                    f"{path.name}: document {found[0].document_id} has labels "
                    f"{sorted(found[0].metadata.labels)}, not {labels}"
                )
            else:
                to_upload.append(path)
        if conflicts:
            raise PacificCliError(
                "Nothing was uploaded: these files are already uploaded with other "
                "labels, so uploading would make a second copy\n  "
                + "\n  ".join(conflicts)
            )
        return PacificCliUploadPlan(to_upload=to_upload, skipped=skipped)

    def job(self, job_id: PacificCliJobId) -> PacificCliJob:
        return self._client.parsed(
            PacificCliJob,
            method=HTTPMethod.GET,
            path=f"{PACIFIC_CLI_JOBS_PATH}/{quote(job_id, safe='')}",
        )

    def wait_until_searchable(
        self, job_ids: Sequence[PacificCliJobId]
    ) -> list[PacificCliJob]:
        """Poll each job until its document is searchable, or the job has stopped.

        Searchable is what a policy test needs; extraction can run on for minutes
        after it, so waiting for ``completed`` would hold the terminal for nothing.
        """
        deadline = time.monotonic() + self._settings.job_wait_timeout.total_seconds()
        settled: dict[PacificCliJobId, PacificCliJob] = {}
        while True:
            for job_id in job_ids:
                if job_id in settled:
                    continue
                job = self.job(job_id)
                if job.status is not PacificCliJobStatus.RUNNING or job.stage in (
                    PacificCliIngestStage.SEARCHABLE,
                    PacificCliIngestStage.COMPLETED,
                ):
                    settled[job_id] = job
            if len(settled) == len(job_ids):
                return [settled[job_id] for job_id in job_ids]
            if time.monotonic() >= deadline:
                pending = [job_id for job_id in job_ids if job_id not in settled]
                raise PacificCliError(
                    f"{len(pending)} job(s) not searchable after "
                    f"{self._settings.job_wait_timeout}: {', '.join(pending)}. "
                    "Check one with `pacific job JOB_ID`"
                )
            time.sleep(self._settings.job_poll_interval.total_seconds())

    def document_pages(self, *, limit: int | None) -> Iterator[PacificCliDocumentsPage]:
        """Pages of the documents the caller can read, oldest first: ``limit`` in all, or every one.

        Each request asks for no more than is still wanted, so a short listing of
        a large organization reads one small page; the last page's ``has_more``
        says whether the listing stopped short of the end.
        """
        cursor: str | None = None
        remaining = limit
        while remaining is None or remaining > 0:
            size = self._settings.documents_page_size
            params: dict[str, str | int | bool] = {
                "limit": size if remaining is None else min(remaining, size)
            }
            if cursor is not None:
                params["cursor"] = cursor
            page = self._client.parsed(
                PacificCliDocumentsPage,
                method=HTTPMethod.GET,
                path=PACIFIC_CLI_DOCUMENTS_PATH,
                params=params,
            )
            yield page
            if not page.has_more:
                return
            if remaining is not None:
                remaining -= len(page.data)
            cursor = page.next_cursor
