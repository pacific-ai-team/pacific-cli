"""The demo corpus keeps the promises every demo path relies on.

Each path uploads what ``manifest.yaml`` lists, asks its questions, and scores
an answer by its keywords. That only works if each keyword is in its own PDF
and in no other, so a correct answer can only have come from the document the
agent was allowed to read. A document's category is a label, so
``pacific documents list`` shows it and the demo-access policy can match it;
the policy's edit must narrow it to the ``general`` category and nothing else.
"""

from collections import Counter
from pathlib import Path

import pytest
import yaml
from pypdf import PdfReader

CORPUS = Path(__file__).resolve().parent
AGENTS = CORPUS.parent / "agents"
POLICIES = CORPUS.parent / "policies"
ADMIN_PLACEHOLDER = "{{ADMIN}}"
SAMPLE_ADMIN = "0190a1b2-0000-7000-8000-000000000001"
CATEGORIES = ["general", "restricted"]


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
    categories = Counter(document["category"] for document in _documents())

    assert _manifest()["categories"] == CATEGORIES
    assert categories == {"general": 4, "restricted": 4}


def test_each_document_is_labelled_with_the_demo_label_and_its_category() -> None:
    manifest = _manifest()

    for document in _documents():
        assert document["labels"] == [manifest["label"], document["category"]]
        assert "attributes" not in document, "documents list shows labels only"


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


def _policy(name: str) -> dict:
    return yaml.safe_load((POLICIES / name).read_text(encoding="utf-8"))


def test_the_agent_file_is_the_manifests_agent_and_holds_no_access_of_its_own() -> None:
    agent = _agent("agent.yaml")

    assert agent["kind"] == "Agent"
    assert agent["metadata"]["name"] == _manifest()["agent_name"]
    assert agent["spec"]["acts_as"] == f"prn:user:{SAMPLE_ADMIN}"
    assert agent["spec"]["trust"]["statements"][0]["principals"] == [
        f"prn:user:{SAMPLE_ADMIN}"
    ]
    assert "inline_policies" not in agent["spec"], "the policy is its access"
    assert "version" not in agent["metadata"]


@pytest.mark.parametrize("name", ["demo-access.yaml", "demo-access.general-only.yaml"])
def test_both_policy_files_are_one_policy_an_allowlist(name: str) -> None:
    policy = _policy(name)

    assert policy["kind"] == "PermissionPolicy"
    assert policy["metadata"]["name"] == _manifest()["policy_name"]
    assert "version" not in policy["metadata"], "applied with --overwrite"
    assert policy["spec"]["role"] == "grant"
    assert policy["spec"]["mode"] == "allowlist"


def _statements(name: str) -> dict[str, dict]:
    return {
        statement["sid"]: statement for statement in _policy(name)["spec"]["statements"]
    }


def test_the_edit_adds_only_the_general_condition() -> None:
    label = {"attr": "resource.metadata.labels", "op": "contains"}
    before = _statements("demo-access.yaml")
    after = _statements("demo-access.general-only.yaml")

    assert before["DemoDocuments"]["when"] == [{**label, "value": _manifest()["label"]}]
    assert after["DemoDocuments"]["when"] == [
        *before["DemoDocuments"]["when"],
        {**label, "value": CATEGORIES[0]},
    ]
    unchanged = ("when", "description")
    assert {k: v for k, v in after["DemoDocuments"].items() if k not in unchanged} == {
        k: v for k, v in before["DemoDocuments"].items() if k not in unchanged
    }
    assert after["DemoSearchTool"] == before["DemoSearchTool"]


@pytest.mark.parametrize("name", ["demo-access.yaml", "demo-access.general-only.yaml"])
def test_both_versions_grant_the_search_tool_and_nothing_else_of_tools(
    name: str,
) -> None:
    """An agent reaches only what an allowlist grants, tool calls included."""
    tools = [
        statement
        for statement in _policy(name)["spec"]["statements"]
        if any(action.startswith("tool:") for action in statement["actions"])
    ]

    assert tools == [_statements(name)["DemoSearchTool"]]
    assert tools[0]["effect"] == "allow"
    assert tools[0]["actions"] == ["tool:Read"]
    assert tools[0]["resources"] == ["prn:tool:pacific/search_content"]
