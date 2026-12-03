"""The Path C skill (``.claude/skills/agent-demo``) asks what the manifest asks, as the agent it names.

Claude Code reads the skill; nothing here can run it. These checks keep it in
step with the files it points at: the agent, the policy it edits, the two
arguments every search must carry, and the demo.sh steps it runs.
"""

import re
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
SKILL = (HERE.parents[1] / ".claude" / "skills" / "agent-demo" / "SKILL.md").read_text(
    encoding="utf-8"
)
DEMO = (HERE / "demo.sh").read_text(encoding="utf-8")
MANIFEST = yaml.safe_load(
    (HERE / "corpus" / "manifest.yaml").read_text(encoding="utf-8")
)


def _frontmatter() -> dict:
    return yaml.safe_load(SKILL.split("---", 2)[1])


def test_the_skill_is_invoked_by_name_only() -> None:
    frontmatter = _frontmatter()

    assert frontmatter["name"] == "agent-demo"
    assert frontmatter["disable-model-invocation"] is True, (
        "it uploads documents and changes an agent's policy"
    )


def test_every_search_carries_the_agent_and_the_question() -> None:
    agent = MANIFEST["agent_name"]
    assert f'`pacific__acting_as: "{agent}"`' in SKILL
    assert (
        f'{{"query": <question>, "pacific__acting_as": "{agent}", '
        '"pacific__original_user_query": <question>}' in SKILL
    )


def test_each_demo_step_the_skill_runs_exists() -> None:
    steps = set(re.findall(r"demos/agent_access/demo\.sh (\w+)", SKILL))
    offered = set(
        re.search(r"^  (.+)\) \"\$1\" ;;$", DEMO, re.MULTILINE).group(1).split(" | ")
    )

    assert steps == {"check", "setup", "list", "restrict", "unrestrict"}
    assert steps <= offered


def test_the_skill_shows_the_policy_it_edits_and_the_category_of_each_row() -> None:
    policy = MANIFEST["policy_name"]
    assert SKILL.count(f"`pacific policy get {policy}`") == 2, (
        "before and after the edit"
    )
    assert "| # | category | question |" in SKILL
    assert {document["category"] for document in MANIFEST["documents"]} == {
        "general",
        "restricted",
    }
