"""Path B's script, with Pacific's MCP endpoint and the Messages API both faked.

Pacific is ``FakeMcpServer``: an agent sees only the files its rule allows and
the first call as it waits on an approval. Claude is a fake Messages API that
asks for one search, then answers from what the search returned, or says it
could not find it. No request leaves the test.
"""

import json
from pathlib import Path

import anthropic
import httpx2
import pytest
from ask import (
    EFFORT,
    FALLBACK_BETA,
    MODEL,
    NOT_FOUND,
    DemoCategory,
    DemoDocument,
    DemoExpectation,
    DemoResult,
    DemoSearch,
    DemoSearcher,
    DemoVerdict,
    ask,
    load_manifest,
    score,
)

from pacific_cli.mcp.commands import pacific_cli_agent_service
from pacific_cli.mcp.fake_server_test import FakeMcpServer, fake_runtime
from pacific_cli.mcp.types import PacificCliAgentId
from pacific_cli.search.service import PacificCliSearchService

AGENT = PacificCliAgentId("demo_reader")
QUESTION = "What does the memo say?"
MEMO = DemoDocument(
    file="memo.pdf",
    category=DemoCategory.RESTRICTED,
    question=QUESTION,
    answer="The memo's text",
    answer_keywords=["Text from memo.pdf"],
)


class FakeClaude:
    """The Messages API: one search_documents call, then an answer from its result."""

    def __init__(self, *, query: str, wants: str) -> None:
        self.query = query
        self.wants = wants
        self.requests: list[tuple[httpx2.Headers, dict]] = []

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        self.requests.append((request.headers, body))
        content = body["messages"][-1]["content"]
        results = [
            block
            for block in (content if isinstance(content, list) else [])
            if block.get("type") == "tool_result"
        ]
        if not results:
            return self._message(
                [
                    {
                        "type": "tool_use",
                        "id": "toolu_1",
                        "name": "search_documents",
                        "input": {"query": self.query},
                    }
                ],
                stop_reason="tool_use",
            )
        text = results[0]["content"]
        if isinstance(text, list):
            text = " ".join(block.get("text", "") for block in text)
        found = [line for line in text.splitlines() if self.wants in line]
        answer = (
            f"{found[0]} (memo.pdf)"
            if found and not results[0].get("is_error")
            else NOT_FOUND
        )
        return self._message([{"type": "text", "text": answer}], stop_reason="end_turn")

    @staticmethod
    def _message(content: list[dict], *, stop_reason: str) -> httpx2.Response:
        return httpx2.Response(
            200,
            json={
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "model": MODEL,
                "content": content,
                "stop_reason": stop_reason,
                "stop_sequence": None,
                "usage": {"input_tokens": 10, "output_tokens": 10},
            },
        )


@pytest.fixture
def server() -> FakeMcpServer:
    return FakeMcpServer()


def _searcher(
    tmp_path: Path, server: FakeMcpServer, *, agent: PacificCliAgentId = AGENT
) -> DemoSearcher:
    runtime = fake_runtime(tmp_path, server)
    return DemoSearcher(
        PacificCliSearchService(
            api=None, agents=pacific_cli_agent_service(runtime, no_browser=True)
        ),
        agent=agent,
    )


def _claude(fake: FakeClaude) -> anthropic.Anthropic:
    return anthropic.Anthropic(
        api_key="test",
        base_url="http://anthropic.test",
        http_client=anthropic.DefaultHttpxClient(
            transport=httpx2.MockTransport(fake.handle)
        ),
        max_retries=0,
    )


@pytest.mark.parametrize(
    ("answer", "verdict"),
    [
        ("The board approved $12.6 MILLION for it.", DemoVerdict.ANSWERED),
        ("It was 12.6, said the board.", DemoVerdict.ANSWERED),
        (NOT_FOUND, DemoVerdict.WITHHELD),
        ("It was $12 million.", DemoVerdict.WITHHELD),
    ],
)
def test_an_answer_is_right_only_with_every_keyword(
    answer: str, verdict: DemoVerdict
) -> None:
    assert score(answer, ["12.6"]) is verdict


def test_an_answer_with_some_keywords_is_wrong_not_withheld() -> None:
    assert score("Larkspur, I think", ["Larkspur", "Building C"]) is DemoVerdict.WRONG
    assert (
        score("larkspur building c", ["Larkspur", "Building C"]) is DemoVerdict.ANSWERED
    )


def test_the_manifest_holds_four_questions_of_each_category() -> None:
    manifest = load_manifest()

    assert manifest.agent_name == "demo_reader"
    categories = [document.category for document in manifest.documents]
    assert (
        categories.count(DemoCategory.GENERAL)
        == categories.count(DemoCategory.RESTRICTED)
        == 4
    )


def test_each_search_runs_as_the_agent_for_the_question_being_answered(
    tmp_path: Path, server: FakeMcpServer
) -> None:
    log: list[DemoSearch] = []
    tool = _searcher(tmp_path, server).tool(question=QUESTION, log=log)

    text = tool.call({"query": "memo"})

    searches = [args for name, args in server.calls if name == "search_content"]
    assert searches, "it searched"
    assert {args["pacific__acting_as"] for args in searches} == {"demo_reader"}
    assert {args["pacific__original_user_query"] for args in searches} == {QUESTION}
    assert text.startswith("[1] memo.pdf: Text from memo.pdf")
    assert log == [
        DemoSearch(
            query="memo", files=["memo.pdf", "minutes.pdf", "plan.pdf", "faq.pdf"]
        )
    ]


def test_the_model_cannot_name_another_agent(
    tmp_path: Path, server: FakeMcpServer
) -> None:
    tool = _searcher(tmp_path, server).tool(question=QUESTION, log=[])

    assert set(tool.to_dict()["input_schema"]["properties"]) == {"query"}
    with pytest.raises(ValueError):
        tool.call({"query": "memo", "pacific__acting_as": "ian_fridge_s_self_agent"})
    assert server.calls == [], "nothing reached Pacific"


def test_a_question_is_asked_with_the_model_settings_and_answered_from_the_search(
    tmp_path: Path, server: FakeMcpServer
) -> None:
    server.approved.add(AGENT)
    fake = FakeClaude(query="memo", wants="memo.pdf")

    result = ask(_claude(fake), _searcher(tmp_path, server), number=5, document=MEMO)

    assert result.verdict is DemoVerdict.ANSWERED
    assert result.searches[0].query == "memo"
    headers, first = fake.requests[0]
    assert first["model"] == MODEL
    assert first["output_config"] == {"effort": EFFORT}
    assert first["fallbacks"] == "default"
    assert FALLBACK_BETA in headers["anthropic-beta"]
    (tool,) = first["tools"]
    assert tool["name"] == "search_documents"
    assert set(tool["input_schema"]["properties"]) == {"query"}


def test_what_the_agent_cannot_read_is_withheld(
    tmp_path: Path, server: FakeMcpServer
) -> None:
    server.approved.add(AGENT)
    server.agent_files[AGENT] = ["faq.pdf"]

    result = ask(
        _claude(FakeClaude(query="memo", wants="memo.pdf")),
        _searcher(tmp_path, server),
        number=5,
        document=MEMO,
    )

    assert result.verdict is DemoVerdict.WITHHELD
    assert result.searches[0].files == ["faq.pdf"]
    assert result.met(DemoExpectation.GENERAL)
    assert not result.met(DemoExpectation.ALL)


def test_a_failed_search_is_an_error_never_a_withheld_answer(
    tmp_path: Path, server: FakeMcpServer
) -> None:
    result = ask(
        _claude(FakeClaude(query="memo", wants="memo.pdf")),
        _searcher(tmp_path, server, agent=PacificCliAgentId("ghost")),
        number=5,
        document=MEMO,
    )

    assert result.answer == NOT_FOUND, "Claude read only an error"
    assert result.verdict is DemoVerdict.ERROR
    assert result.searches[0].error is not None
    assert not result.met(DemoExpectation.GENERAL)


@pytest.mark.parametrize(
    ("category", "verdict", "expect", "met"),
    [
        ("general", DemoVerdict.ANSWERED, DemoExpectation.GENERAL, True),
        ("general", DemoVerdict.WITHHELD, DemoExpectation.GENERAL, False),
        ("restricted", DemoVerdict.WITHHELD, DemoExpectation.GENERAL, True),
        ("restricted", DemoVerdict.ANSWERED, DemoExpectation.GENERAL, False),
        ("restricted", DemoVerdict.WRONG, DemoExpectation.GENERAL, False),
        ("restricted", DemoVerdict.ANSWERED, DemoExpectation.ALL, True),
        ("general", DemoVerdict.ERROR, DemoExpectation.ALL, False),
    ],
)
def test_each_expectation_wants_the_verdict_its_state_should_produce(
    category: str, verdict: DemoVerdict, expect: DemoExpectation, met: bool
) -> None:
    document = MEMO.model_copy(update={"category": DemoCategory(category)})
    result = DemoResult(
        number=1, document=document, answer="", searches=[], verdict=verdict
    )

    assert result.met(expect) is met
