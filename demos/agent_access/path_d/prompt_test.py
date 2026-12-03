"""The Path D prompt asks the manifest's questions, word for word, and keeps the two-argument rule.

A person pastes the prompt into a client this repository cannot run, so the
only check is here: a question edited in the manifest and not in the prompt
would be asked differently on Path D than on every other path.
"""

import re
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
PROMPT = (HERE / "prompt.md").read_text(encoding="utf-8")
MANIFEST = yaml.safe_load(
    (HERE.parent / "corpus" / "manifest.yaml").read_text(encoding="utf-8")
)


def _prompt_questions() -> list[str]:
    block = PROMPT.split("<!-- questions -->", 1)[1].split("<!-- /questions -->", 1)[0]
    return [
        match.group(1)
        for match in re.finditer(r"^\d+\. (.+)$", block, flags=re.MULTILINE)
    ]


def test_the_prompt_asks_the_manifests_questions_in_order() -> None:
    assert _prompt_questions() == [
        document["question"] for document in MANIFEST["documents"]
    ]


def test_the_prompt_names_the_policy_the_restriction_edits() -> None:
    assert f"`{MANIFEST['policy_name']}` policy" in PROMPT
    assert "labelled `general`" in PROMPT


def test_the_prompt_requires_both_arguments_on_every_search() -> None:
    assert f'`pacific__acting_as`: `"{MANIFEST["agent_name"]}"`' in PROMPT
    assert "`pacific__original_user_query`: the question, word for word" in PROMPT
