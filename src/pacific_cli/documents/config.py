"""Constants and settings for the Pacific CLI's document commands."""

from __future__ import annotations

from datetime import timedelta

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from pacific_cli.config import PACIFIC_CLI_PUBLIC_API_PREFIX

PACIFIC_CLI_INGEST_PATH = f"{PACIFIC_CLI_PUBLIC_API_PREFIX}/ingest"
PACIFIC_CLI_BULK_INGEST_PATH = f"{PACIFIC_CLI_PUBLIC_API_PREFIX}/ingest/bulk"
PACIFIC_CLI_DOCUMENTS_PATH = f"{PACIFIC_CLI_PUBLIC_API_PREFIX}/documents"
PACIFIC_CLI_JOBS_PATH = f"{PACIFIC_CLI_PUBLIC_API_PREFIX}/jobs"

#: The multipart fields the ingest routes read (`public_ingest`, `public_bulk_ingest`).
PACIFIC_CLI_INGEST_FILE_FIELD = "file"
PACIFIC_CLI_BULK_INGEST_FILES_FIELD = "files"
PACIFIC_CLI_INGEST_METADATA_FIELD = "metadata"

#: ``--attr`` is ``KEY=VALUE``; a key repeated takes every value given.
PACIFIC_CLI_ATTRIBUTE_SEPARATOR = "="

#: What ``pacific ls`` prints when the caller can read no documents.
PACIFIC_CLI_NO_DOCUMENTS = "No documents yet. Try `pacific try`."


#: What a proxy in front of the server answers when the server is too slow:
#: 504 Gateway Timeout, and Cloudflare's 524.
PACIFIC_CLI_GATEWAY_TIMEOUTS = frozenset({504, 524})


class PacificCliDocumentSettings(BaseSettings):
    """Tunables of uploading and waiting, as ``PACIFIC_CLI_*`` variables."""

    model_config = SettingsConfigDict(
        env_prefix="PACIFIC_CLI_", extra="ignore", env_ignore_empty=True
    )

    upload_batch_size: int = Field(
        100,
        ge=1,
        description="Files per bulk ingest call; the server's own cap "
        "(PUBLIC_INGEST_BULK_MAX_FILES) is 100 unless its operator changed it",
    )
    documents_page_size: int = Field(
        200, ge=1, le=200, description="Documents per page when listing"
    )
    documents_list_limit: int = Field(
        50,
        ge=1,
        description="How many `pacific ls` shows without --limit or --all: "
        "an organization can hold more than anyone wants to wait for",
    )
    job_poll_interval: timedelta = Field(
        timedelta(seconds=2), description="Between polls of an ingest job"
    )
    job_wait_timeout: timedelta = Field(
        timedelta(minutes=15), description="How long --wait waits for ingest jobs"
    )
