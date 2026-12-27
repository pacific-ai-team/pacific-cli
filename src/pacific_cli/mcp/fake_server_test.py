"""A Pacific MCP endpoint as the CLI meets it, for the MCP, agent and search tests.

It speaks streamable HTTP as the server does: each answer is a short event
stream (a progress notification ahead of the response, which the client must
skip), ``notifications/initialized`` is a 202, and a bearer it does not know is
a 401. Its tools answer in Pacific's shapes: ``search_content`` returns
``PublicSearchResponse`` as structured content, a call as an agent nobody has
approved fails ``needs_approval`` with the links, and ``wait_for_agent_approval``
answers its status block first. An agent sees only the files its rule allows,
and a call that names no agent runs as the person, who sees every file.
"""

import json
import secrets
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs

import httpx
from pydantic import JsonValue, SecretStr

from pacific_cli.auth.config import PacificCliEnvironment, PacificCliSettings
from pacific_cli.auth.runtime import PacificCliRuntime
from pacific_cli.auth.types import (
    PacificCliApiKeyCredential,
    PacificCliOAuthClientId,
    PacificCliOAuthCredential,
    PacificCliSessionSlot,
)

BASE = "http://pacific.test"
MCP = "http://mcp.pacific.test"
FILES = ["memo.pdf", "minutes.pdf", "plan.pdf", "faq.pdf"]


class FakeMcpServer:
    """One MCP endpoint (and the broker's token endpoint, for renewals)."""

    def __init__(self) -> None:
        self.protocol_version = "2025-11-25"
        self.json_answers = False
        self.live_tokens: set[str] = set()
        self.refresh_tokens: set[str] = set()
        #: Agents the person has approved acting as, and what each may read.
        self.approved: set[str] = set()
        self.agent_files: dict[str, list[str]] = {"demo_reader": list(FILES)}
        #: What each wait answers, in turn; the last repeats.
        self.wait_answers: list[str] = ["approved"]
        self.calls: list[tuple[str, dict[str, JsonValue]]] = []
        self.methods: list[str] = []
        self.api_searches: list[dict[str, JsonValue]] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == "pacific.test":
            return self._api(request)
        bearer = request.headers.get("Authorization", "").removeprefix("Bearer ")
        if bearer not in self.live_tokens:
            return httpx.Response(401, json={"error": "invalid_token"})
        message = json.loads(request.content)
        method = message["method"]
        self.methods.append(method)
        if "id" not in message:
            return httpx.Response(202)
        if method == "initialize":
            return self._answer(
                message["id"],
                {
                    "protocolVersion": self.protocol_version,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "Pacific MCP", "version": "1"},
                },
            )
        if method != "tools/call":
            return self._error(message["id"], -32601, f"no method {method}")
        assert request.headers["MCP-Protocol-Version"] == self.protocol_version
        name = message["params"]["name"]
        arguments = message["params"]["arguments"]
        self.calls.append((name, arguments))
        return self._answer(message["id"], self._tool(name, arguments))

    def session(self) -> PacificCliOAuthCredential:
        """A live MCP sign-in, as `pacific login --mcp` would store it."""
        access = f"pacific_oat_{secrets.token_hex(4)}"
        refresh = secrets.token_hex(8)
        self.live_tokens.add(access)
        self.refresh_tokens.add(refresh)
        return PacificCliOAuthCredential(
            access_token=SecretStr(access),
            refresh_token=SecretStr(refresh),
            expires_at=datetime.now(UTC) + timedelta(hours=1),
            client_id=PacificCliOAuthClientId("mcp-client"),
            issuer=BASE,
            token_endpoint=f"{BASE}/v1/mcp/oauth/token",
            revocation_endpoint=f"{BASE}/v1/mcp/oauth/revoke",
            resource=f"{MCP}/",
        )

    def _tool(self, name: str, arguments: dict[str, JsonValue]) -> dict[str, JsonValue]:
        agent = arguments.get("pacific__acting_as")
        if name == "list_agent_identities":
            agents = [
                {
                    "agent_id": "self",
                    "name": "You",
                    "is_self_agent": True,
                    "tool_classes": None,
                },
                {
                    "agent_id": "demo_reader",
                    "name": "Demo reader",
                    "acts_as": "admin@brindlecove.example",
                    "description": "Reads the demo documents",
                    "tool_classes": ["READ"],
                },
                {
                    "agent_id": "no_tools",
                    "name": "No tools",
                    "acts_as": "admin@brindlecove.example",
                    "tool_classes": [],
                },
            ]
            return {
                "content": [{"type": "text", "text": json.dumps(agents)}],
                "structuredContent": {"result": agents},
                "isError": False,
            }
        if name == "wait_for_agent_approval":
            status = (
                self.wait_answers.pop(0)
                if len(self.wait_answers) > 1
                else self.wait_answers[0]
            )
            if status == "approved":
                self.approved.add("demo_reader")
            block = {
                "status": status,
                "waited_seconds": 3,
                "message": f"The approval is {status}.",
                "call": "ran" if status == "approved" else "none",
            }
            # The wait runs the interrupted call itself once approved; its
            # output follows the status block.
            return {
                "content": [
                    {"type": "text", "text": json.dumps(block)},
                    {"type": "text", "text": json.dumps(self._search(FILES))},
                ],
                "isError": False,
            }
        if name != "search_content":
            raise AssertionError(f"unexpected tool {name}")
        stated = arguments.get("pacific__original_user_query")
        if not isinstance(stated, str) or not stated:
            # As prod answers a Pacific API tool called without it.
            return self._failure(
                "invalid_input",
                "search_content was called with input it cannot use. "
                "/pacific__original_user_query: String should have at least 1 character",
            )
        if isinstance(agent, str):
            if agent not in self.agent_files:
                return self._failure(
                    "not_permitted", f"There is no agent {agent} you can act as"
                )
            if agent not in self.approved:
                return self._failure(
                    "needs_approval",
                    # As the server words it: instructions to a model.
                    f"Approval needed before acting as {agent}. Next: show me "
                    "the link, then call wait_for_agent_approval.",
                    links={
                        "approval_id": "0190a1b2-0000-7000-8000-00000000a001",
                        "approval_url": f"{BASE}/agent-assumptions/requests/tok",
                        "status_url": f"{BASE}/approvals/status/tok",
                    },
                )
            visible = self.agent_files[agent]
        else:
            visible = FILES
        return {
            "content": [{"type": "text", "text": json.dumps(self._search(visible))}],
            "structuredContent": self._search(visible),
            "isError": False,
        }

    @staticmethod
    def _search(files: list[str]) -> dict[str, JsonValue]:
        return {
            "session_id": "0190a1b2-0000-7000-8000-00000000b001",
            "citation_viewer_url_template": f"{BASE}/c/{{citation_id}}",
            "answer_instructions": "Cite each chunk.",
            "sources_not_connected": [],
            "sources_held_for_approval": [],
            "entity_matches": [],
            "entity_metrics": [],
            "chunks": [
                {
                    "source_name": "Uploads",
                    "citation_viewer_url": f"{BASE}/c/{index}",
                    "final_rank": rank,
                    "citation": {
                        "citation_id": f"c{index}-{rank}",
                        "content": f"Text from {name}, part {rank}",
                        "mime_type": "application/pdf",
                        "url": f"{BASE}/c/{index}",
                        "metadata": {
                            "file_name": name,
                            "source_type": "Uploads",
                            "is_ocr": False,
                        },
                    },
                }
                for index, name in enumerate(files)
                # Two chunks of each file, so the file list must de-duplicate.
                for rank in (2 * index + 1, 2 * index + 2)
            ],
        }

    @staticmethod
    def _failure(
        category: str, message: str, *, links: dict[str, str] | None = None
    ) -> dict[str, JsonValue]:
        failure: dict[str, JsonValue] = {
            "tool": "search_content",
            "category": category,
            "next_action": "enable_it_yourself",
            "caller_can_change": True,
            "retry": "after_approval",
            "message": message,
            "links": links or {},
        }
        return {
            "content": [{"type": "text", "text": message}],
            "structuredContent": failure,
            "isError": True,
        }

    def _answer(self, request_id: int, result: dict[str, JsonValue]) -> httpx.Response:
        response = {"jsonrpc": "2.0", "id": request_id, "result": result}
        if self.json_answers:
            return httpx.Response(200, json=response)
        progress = {
            "jsonrpc": "2.0",
            "method": "notifications/progress",
            "params": {"progressToken": 1, "progress": 1},
        }
        # The response's data spans several lines, as SSE allows and an
        # indenting serializer produces; the client joins them with newlines.
        data = "".join(
            f"data: {line}\n" for line in json.dumps(response, indent=1).splitlines()
        )
        stream = (
            f"event: message\ndata: {json.dumps(progress)}\n\nevent: message\n{data}\n"
        )
        return httpx.Response(
            200, text=stream, headers={"content-type": "text/event-stream"}
        )

    @staticmethod
    def _error(request_id: int, code: int, message: str) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": request_id,
                "error": {"code": code, "message": message},
            },
        )

    def _api(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/mcp/oauth/token":
            form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
            if form["refresh_token"] not in self.refresh_tokens:
                return httpx.Response(400, json={"error": "invalid_grant"})
            self.refresh_tokens.discard(form["refresh_token"])
            access = f"pacific_oat_{secrets.token_hex(4)}"
            refresh = secrets.token_hex(8)
            self.live_tokens.add(access)
            self.refresh_tokens.add(refresh)
            return httpx.Response(
                200,
                json={
                    "access_token": access,
                    "token_type": "bearer",
                    "expires_in": 3600,
                    "refresh_token": refresh,
                },
            )
        if request.url.path == "/public/v1/search/content":
            assert request.headers["Authorization"] == "Bearer sk_live_admin"
            self.api_searches.append(json.loads(request.content))
            return httpx.Response(200, json=self._search(FILES))
        return httpx.Response(404)


def fake_runtime(
    tmp_path: Path, server: FakeMcpServer, *, signed_in_to_mcp: bool = True
) -> PacificCliRuntime:
    """A runtime on profile ``prod``: an API key, an MCP endpoint, and (by default) an MCP sign-in."""
    settings = PacificCliSettings(
        config_dir=tmp_path, agent_approval_timeout=timedelta(seconds=30)
    )
    http = httpx.Client(transport=httpx.MockTransport(server.handle))
    runtime = PacificCliRuntime(
        settings,
        environment=PacificCliEnvironment(
            profile=None, api_key=None, base_url=None, mcp_url=None
        ),
        http=http,
        requested_profile=None,
    )
    runtime.profiles.add("prod", base_url=BASE, mcp_url=MCP, make_current=True)
    runtime.profiles.save_credential(
        "prod",
        credential=PacificCliApiKeyCredential(api_key=SecretStr("sk_live_admin")),
    )
    if signed_in_to_mcp:
        runtime.profiles.save_session(
            "prod", slot=PacificCliSessionSlot.MCP, session=server.session()
        )
    return runtime
