"""``pacific try``: copy the samples, upload them, and search them, each step by its own service."""

from __future__ import annotations

from pathlib import Path

from pacific_cli.auth.client import PacificCliApiClient
from pacific_cli.auth.types import PacificCliError
from pacific_cli.documents.config import PacificCliDocumentSettings
from pacific_cli.documents.service import PacificCliDocumentService
from pacific_cli.samples.service import PacificCliSampleService
from pacific_cli.search.config import PACIFIC_CLI_SEARCH_DEFAULT_TOP
from pacific_cli.search.service import PacificCliSearchService
from pacific_cli.tryout.config import PACIFIC_CLI_TRY_QUERY
from pacific_cli.tryout.types import PacificCliTryOutcome


class PacificCliTryService:
    """A first run end to end: samples on disk, uploaded and searchable, and one search over them.

    Safe to rerun: samples already on disk are reused, and ones already
    uploaded with no labels are skipped (``skip_existing``), so a rerun only
    searches again.
    """

    def __init__(
        self, client: PacificCliApiClient, *, settings: PacificCliDocumentSettings
    ) -> None:
        self._client = client
        self._samples = PacificCliSampleService()
        self._documents = PacificCliDocumentService(client, settings=settings)
        self._search = PacificCliSearchService(api=client, agents=None)

    def run(self, directory: Path) -> PacificCliTryOutcome:
        # A signed-out profile fails here, before anything is written to disk.
        self._client.bearer()
        samples = self._samples.copy_missing(directory)
        metadata = self._documents.metadata(labels=(), attributes=())
        plan = self._documents.skip_existing(samples.files, metadata=metadata)
        started = self._documents.upload(plan.to_upload, metadata=metadata)
        jobs = self._documents.wait_until_searchable([item.job_id for item in started])
        stopped = [
            item.file_name
            for item, job in zip(started, jobs, strict=True)
            if job.status.stopped_short
        ]
        if stopped:
            raise PacificCliError(
                f"{len(stopped)} of {len(jobs)} sample upload(s) failed or were "
                f"cancelled: {', '.join(stopped)}"
            )
        outcome = self._search.search(
            PACIFIC_CLI_TRY_QUERY, top=PACIFIC_CLI_SEARCH_DEFAULT_TOP, as_agent=None
        )
        names = {path.name for path in samples.files}
        return PacificCliTryOutcome(
            samples=samples,
            uploaded=started,
            skipped=plan.skipped,
            query=PACIFIC_CLI_TRY_QUERY,
            hits=[
                chunk
                for chunk in outcome.chunks
                if chunk.citation.metadata.file_name in names
            ],
        )
