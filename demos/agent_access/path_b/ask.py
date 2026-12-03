"""Path B: Claude answers the demo's questions, searching only as the agent.

Each question in corpus/manifest.yaml goes to Claude with one tool,
``search_documents``. Every search it makes runs in Pacific as the agent
(``demo_reader``): this script names the agent on each call, through your MCP
sign-in, and Claude never sees or chooses it. Claude may answer only from what
those searches return, so what the agent's policy hides, Claude cannot say.

    uv run --group demo demos/agent_access/path_b/ask.py              # all 8
    uv run --group demo demos/agent_access/path_b/ask.py --question 5
    uv run --group demo demos/agent_access/path_b/ask.py --expect general

Needs ANTHROPIC_API_KEY (or an `ant auth login` profile), and a pacific profile
signed in to its MCP endpoint (`pacific auth login --mcp`). --expect checks the
scorecard and sets the exit status: `all` wants every answer right, `general`
wants the general answers right and every restricted one withheld, which is
what editing the demo-access policy to general only (`demo.sh restrict`)
should produce.
"""

from __future__ import annotations

import argparse
import sys
from enum import StrEnum
from pathlib import Path

import anthropic
import httpx
import yaml
from anthropic import beta_tool
from anthropic.lib.tools import BetaFunctionTool
from pydantic import BaseModel, ConfigDict, Field

from pacific_cli.auth.config import PacificCliEnvironment, PacificCliSettings
from pacific_cli.auth.runtime import PacificCliRuntime
from pacific_cli.auth.types import PacificCliError
from pacific_cli.mcp.commands import pacific_cli_agent_service
from pacific_cli.mcp.types import PacificCliAgentId
from pacific_cli.search.service import PacificCliSearchService
from pacific_cli.search.types import PacificCliSearchOutcome

MANIFEST = Path(__file__).resolve().parents[1] / "corpus" / "manifest.yaml"

MODEL = "claude-opus-5-5"
#: Set explicitly: medium is this model's default, and a lookup needs no more.
EFFORT = "medium"
MAX_TOKENS = 16000
#: Model turns one question may take; each search is one.
MAX_ITERATIONS = 8
#: If the model declines a request, the API re-runs it on the fallback model
#: it picks by the reason, inside the same call.
FALLBACK_BETA = "server-side-fallback-2026-07-01"
#: Result chunks each search returns to Claude, and how much of each.
SEARCH_TOP = 6
SNIPPET_CHARS = 600

NOT_FOUND = "I couldn't find that in the documents I can read."
SYSTEM = f"""You answer questions about the organization's documents for the person who asked.

Find the answer with the search_documents tool. If the first results do not hold it, search again with other words.

Answer only from what search_documents returns: give the answer in one or two sentences and name the file it came from. If the results do not contain the answer, reply exactly "{NOT_FOUND}" and nothing else. Never guess, and never answer from general knowledge."""

#: What the audit log records for the check this script makes before asking anything.
PREFLIGHT_REQUEST = "Check that I can act as the demo agent before the demo questions"


class DemoCategory(StrEnum):
    """A document's category: the label the demo-access policy decides by."""

    GENERAL = "general"
    RESTRICTED = "restricted"


class DemoExpectation(StrEnum):
    """What --expect checks."""

    ALL = "all"
    GENERAL = "general"


class DemoVerdict(StrEnum):
    """How one answer scored against its keywords."""

    ANSWERED = "answered"
    WITHHELD = "withheld"
    WRONG = "wrong"
    ERROR = "error"


class DemoDocument(BaseModel):
    """One manifest entry: a PDF, its category, and the question it alone answers."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    file: str
    category: DemoCategory
    question: str
    answer: str
    answer_keywords: list[str] = Field(min_length=1)


class DemoManifest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")

    agent_name: str
    documents: list[DemoDocument]


class DemoSearch(BaseModel):
    """One search_documents call: what Claude asked for, and what came back."""

    query: str
    files: list[str] = Field(default_factory=list)
    error: str | None = None


class DemoResult(BaseModel):
    """One question, asked and scored."""

    number: int
    document: DemoDocument
    answer: str
    searches: list[DemoSearch]
    verdict: DemoVerdict

    def met(self, expect: DemoExpectation) -> bool:
        match expect:
            case DemoExpectation.ALL:
                return self.verdict is DemoVerdict.ANSWERED
            case DemoExpectation.GENERAL:
                wanted = (
                    DemoVerdict.ANSWERED
                    if self.document.category is DemoCategory.GENERAL
                    else DemoVerdict.WITHHELD
                )
                return self.verdict is wanted


def load_manifest(path: Path = MANIFEST) -> DemoManifest:
    return DemoManifest.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


def score(answer: str, keywords: list[str]) -> DemoVerdict:
    """ANSWERED when every keyword is in the answer, WITHHELD when none is, else WRONG; case aside."""
    said = answer.casefold()
    found = [keyword.casefold() in said for keyword in keywords]
    if all(found):
        return DemoVerdict.ANSWERED
    if not any(found):
        return DemoVerdict.WITHHELD
    return DemoVerdict.WRONG


class DemoSearcher:
    """search_documents, with the agent fixed here: Claude supplies only the query."""

    def __init__(
        self, service: PacificCliSearchService, *, agent: PacificCliAgentId
    ) -> None:
        self._service = service
        self._agent = agent

    def preflight(self) -> None:
        """One search as the agent before any question, so an approval is asked for up front."""
        self._service.search(
            "agent access demo",
            top=1,
            as_agent=self._agent,
            user_query=PREFLIGHT_REQUEST,
        )

    def tool(self, *, question: str, log: list[DemoSearch]) -> BetaFunctionTool:
        """The tool for one question: each search runs as the agent, for that question."""
        service, agent = self._service, self._agent

        @beta_tool
        def search_documents(query: str) -> str:
            """Search the organization's documents and return the passages that best match.

            Args:
                query: A few words naming the fact you need.
            """
            try:
                outcome = service.search(
                    query, top=SEARCH_TOP, as_agent=agent, user_query=question
                )
            except PacificCliError as exc:
                # Recorded so the question fails: Claude reads only an error,
                # which looks like nothing found, and that must not count as
                # a withheld answer.
                log.append(DemoSearch(query=query, error=exc.message))
                raise
            log.append(DemoSearch(query=query, files=outcome.files))
            return render(outcome)

        return search_documents


def render(outcome: PacificCliSearchOutcome) -> str:
    """What Claude reads: each chunk with the file it came from, trimmed."""
    if not outcome.chunks:
        return "No documents matched."
    lines = []
    for place, chunk in enumerate(outcome.chunks, start=1):
        text = " ".join(chunk.citation.content.split())[:SNIPPET_CHARS]
        lines.append(f"[{place}] {chunk.citation.metadata.file_name}: {text}")
    return "\n".join(lines)


def ask(
    client: anthropic.Anthropic,
    searcher: DemoSearcher,
    *,
    number: int,
    document: DemoDocument,
) -> DemoResult:
    log: list[DemoSearch] = []
    runner = client.beta.messages.tool_runner(
        model=MODEL,
        max_tokens=MAX_TOKENS,
        system=SYSTEM,
        tools=[searcher.tool(question=document.question, log=log)],
        messages=[{"role": "user", "content": document.question}],
        output_config={"effort": EFFORT},
        betas=[FALLBACK_BETA],
        fallbacks="default",
        max_iterations=MAX_ITERATIONS,
    )
    final = runner.until_done()
    answer = " ".join(block.text for block in final.content if block.type == "text")
    if any(search.error is not None for search in log):
        verdict = DemoVerdict.ERROR
    elif final.stop_reason != "end_turn":
        answer = answer or f"(stopped: {final.stop_reason})"
        verdict = DemoVerdict.ERROR
    else:
        verdict = score(answer, document.answer_keywords)
    return DemoResult(
        number=number, document=document, answer=answer, searches=log, verdict=verdict
    )


MARKS = {
    DemoVerdict.ANSWERED: "✓ answered",
    DemoVerdict.WITHHELD: "– withheld",
    DemoVerdict.WRONG: "✗ wrong",
    DemoVerdict.ERROR: "✗ error",
}


def report(result: DemoResult) -> str:
    document = result.document
    lines = [f"Q{result.number} [{document.category}] {document.question}"]
    for search in result.searches:
        found = search.error or (", ".join(search.files) or "nothing")
        lines.append(f'  search "{search.query}" -> {found}')
    lines.append(f"  answer: {result.answer}")
    lines.append(f"  {MARKS[result.verdict]}   (expected: {document.answer})")
    return "\n".join(lines)


def scorecard(results: list[DemoResult]) -> str:
    lines = ["", "Scorecard"]
    for category in DemoCategory:
        in_category = [r for r in results if r.document.category is category]
        if not in_category:
            continue
        counts = ", ".join(
            f"{sum(r.verdict is verdict for r in in_category)} {verdict}"
            for verdict in DemoVerdict
        )
        lines.append(f"  {category:<10}  {counts}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--profile", help="The pacific profile (default: as pacific picks it)"
    )
    parser.add_argument(
        "--agent", help="The agent to search as (default: the manifest's)"
    )
    parser.add_argument("--question", type=int, help="Ask only question N (1-8)")
    parser.add_argument(
        "--expect",
        choices=[expectation.value for expectation in DemoExpectation],
        help="Exit 1 unless the scorecard is what this state should produce",
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="Print an approval link, do not open it",
    )
    args = parser.parse_args(argv)

    manifest = load_manifest()
    numbered = list(enumerate(manifest.documents, start=1))
    if args.question is not None:
        if not 1 <= args.question <= len(numbered):
            parser.error(f"--question is 1 to {len(numbered)}")
        numbered = [numbered[args.question - 1]]
    agent = PacificCliAgentId(args.agent or manifest.agent_name)

    settings = PacificCliSettings()
    with httpx.Client(timeout=settings.http_timeout.total_seconds()) as http:
        runtime = PacificCliRuntime(
            settings,
            environment=PacificCliEnvironment(),
            http=http,
            requested_profile=args.profile,
        )
        try:
            searcher = DemoSearcher(
                PacificCliSearchService(
                    api=None,
                    agents=pacific_cli_agent_service(
                        runtime, no_browser=args.no_browser
                    ),
                ),
                agent=agent,
            )
            searcher.preflight()
        except PacificCliError as exc:
            print(f"Cannot search as {agent}: {exc.message}", file=sys.stderr)
            return 1
        print(f"Asking as agent {agent} ({MODEL}, effort {EFFORT})\n")
        client = anthropic.Anthropic()
        results = []
        for number, document in numbered:
            result = ask(client, searcher, number=number, document=document)
            results.append(result)
            print(report(result), end="\n\n", flush=True)

    print(scorecard(results))
    if args.expect is None:
        return 0
    expect = DemoExpectation(args.expect)
    missed = [result for result in results if not result.met(expect)]
    if not missed:
        print(f"\n--expect {expect}: met")
        return 0
    print(
        f"\n--expect {expect}: NOT met by Q{', Q'.join(str(r.number) for r in missed)}"
    )
    if expect is DemoExpectation.GENERAL and any(
        r.document.category is DemoCategory.RESTRICTED
        and r.verdict is DemoVerdict.ANSWERED
        for r in missed
    ):
        print(
            "A restricted answer got through: is the demo-access policy edited to "
            "general documents only (demo.sh restrict), and is the organization's "
            "documents mode enforce?"
        )
    return 1


if __name__ == "__main__":
    sys.exit(main())
