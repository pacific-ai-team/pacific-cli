"""Searching the organization's documents, as you or as an agent you act as.

As you, the search is the public API's ``/search/content``, with whatever this
profile signs in with (an API key or a browser session). As an agent, it is the
same route as the MCP tool ``search_content``, called with ``pacific__acting_as``
through the profile's MCP sign-in: the only way a person's session acts as an
agent. Either way the answer is read the same way.
"""

from __future__ import annotations

from http import HTTPMethod

from pydantic import ValidationError

from pacific_cli.auth.client import PacificCliApiClient
from pacific_cli.auth.types import PacificCliError
from pacific_cli.mcp.config import PACIFIC_CLI_MCP_SEARCH_TOOL
from pacific_cli.mcp.service import PacificCliAgentService
from pacific_cli.mcp.types import PacificCliAgentId
from pacific_cli.search.config import PACIFIC_CLI_SEARCH_PATH
from pacific_cli.search.types import (
    PacificCliSearchOutcome,
    PacificCliSearchRequest,
    PacificCliSearchResponse,
)


class PacificCliSearchService:
    """One search, over the public API as you or over MCP as an agent."""

    def __init__(
        self,
        *,
        api: PacificCliApiClient | None,
        agents: PacificCliAgentService | None,
    ) -> None:
        self._api = api
        self._agents = agents

    def search(
        self,
        query: str,
        *,
        top: int,
        as_agent: PacificCliAgentId | None,
        user_query: str | None = None,
    ) -> PacificCliSearchOutcome:
        """Search for ``query``.

        ``user_query`` is the person's request, which an agent's search records
        in the audit log; a script asking on someone's behalf passes their
        question. Typed at the command line, the query is the request.
        """
        request = PacificCliSearchRequest(query=query, top_n_results=top)
        body = request.model_dump(mode="json", exclude_none=True)
        if as_agent is None:
            if self._api is None:
                raise ValueError("searching as yourself needs the API client")
            response = self._api.parsed(
                PacificCliSearchResponse,
                method=HTTPMethod.POST,
                path=PACIFIC_CLI_SEARCH_PATH,
                json_body=body,
            )
        else:
            if self._agents is None:
                raise ValueError("searching as an agent needs the MCP agent service")
            result = self._agents.call(
                PACIFIC_CLI_MCP_SEARCH_TOOL,
                arguments=body,
                as_agent=as_agent,
                user_query=user_query or query,
            )
            try:
                response = PacificCliSearchResponse.model_validate(result.body())
            except ValidationError as exc:
                raise PacificCliError(
                    f"{PACIFIC_CLI_MCP_SEARCH_TOOL} answered something that is not "
                    f"a search result: {exc}"
                ) from exc
        return PacificCliSearchOutcome(
            query=query,
            as_agent=as_agent,
            files=list(
                dict.fromkeys(
                    chunk.citation.metadata.file_name for chunk in response.chunks
                )
            ),
            chunks=response.chunks,
        )
