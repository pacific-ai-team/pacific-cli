"""The demo corpus keeps the promises every demo path relies on.

Each path uploads what ``manifest.yaml`` lists, asks its questions, and scores
an answer by its keywords. That only works if each keyword is in its own PDF
and in no other, so a correct answer can only have come from the document the
agent was allowed to read. The agent files must name the manifest's agent and
carry the ``{{ADMIN}}`` placeholder a path script fills in.
"""

from collections import Counter
from pathlib import Path

import pytest
import yaml
from pypdf import PdfReader

CORPUS = Path(__file__).resolve().parent
AGENTS = CORPUS.parent / "agents"
ADMIN_PLACEHOLDER = "{{ADMIN}}"
SAMPLE_ADMIN = "0190a1b2-0000-7000-8000-000000000001"
TIERS = ("general", "restricted")


def _manifest() -> dict:
    return yaml.safe_load((CORPUS / "manifest.yaml").read_text(encoding="utf-8"))


def _documents() -> list[dict]:
    return _manifest()["documents"]


def _text(file: str) -> str:
    """A PDF's text, lower-cased, with line wraps joined back into single spaces."""
    pages = PdfReader(CORPUS / file).pages
    return " ".join(" ".join(page.extract_text() for page in pages).split()).lower()


def _agent(name: str) -> dict:
    text = (AGENTS / name).read_text(encoding="utf-8")
    assert ADMIN_PLACEHOLDER in text
    return yaml.safe_load(text.replace(ADMIN_PLACEHOLDER, SAMPLE_ADMIN))


def test_every_listed_pdf_exists_and_no_other_does() -> None:
    listed = {document["file"] for document in _documents()}

    assert listed == {path.name for path in CORPUS.glob("*.pdf")}


def test_half_the_corpus_is_general_and_half_restricted() -> None:
    tiers = Counter(tuple(document["attributes"]["tier"]) for document in _documents())

    assert tiers == {("general",): 4, ("restricted",): 4}


def test_every_document_carries_the_demo_label() -> None:
    manifest = _manifest()

    assert all(manifest["label"] in document["labels"] for document in _documents())


@pytest.mark.parametrize("field", ["question", "probe", "answer"])
def test_questions_probes_and_answers_are_unique(field: str) -> None:
    values = [document[field] for document in _documents()]

    assert len(values) == len(set(values))


def test_each_keyword_is_in_its_own_pdf_and_no_other() -> None:
    texts = {document["file"]: _text(document["file"]) for document in _documents()}
    problems = []
    for document in _documents():
        keywords = document["answer_keywords"]
        assert 1 <= len(keywords) <= 3, document["file"]
        for keyword in keywords:
            needle = keyword.lower()
            if needle not in texts[document["file"]]:
                problems.append(f"{keyword!r} is not in {document['file']}")
            problems.extend(
                f"{keyword!r} is also in {other}"
                for other, text in texts.items()
                if other != document["file"] and needle in text
            )

    assert problems == []


def test_each_answer_holds_its_own_keywords() -> None:
    for document in _documents():
        for keyword in document["answer_keywords"]:
            assert keyword.lower() in document["answer"].lower(), document["file"]


@pytest.mark.parametrize("name", ["agent.yaml", "agent.restricted.yaml"])
def test_both_agent_files_are_the_manifests_agent(name: str) -> None:
    agent = _agent(name)

    assert agent["kind"] == "Agent"
    assert agent["metadata"]["name"] == _manifest()["agent_name"]
    assert agent["spec"]["acts_as"] == f"prn:user:{SAMPLE_ADMIN}"
    assert agent["spec"]["trust"]["statements"][0]["principals"] == [
        f"prn:user:{SAMPLE_ADMIN}"
    ]
    assert "version" not in agent["metadata"]


def test_the_restricted_agent_keeps_v1_and_denies_all_but_general() -> None:
    before = _agent("agent.yaml")["spec"]["inline_policies"][0]["statements"]
    after = _agent("agent.restricted.yaml")["spec"]["inline_policies"][0]["statements"]

    assert after[: len(before)] == before
    (deny,) = after[len(before) :]
    assert deny["effect"] == "deny"
    assert deny["unless"] == [
        {"attr": "resource.metadata.tier", "op": "contains", "value": TIERS[0]}
    ]
