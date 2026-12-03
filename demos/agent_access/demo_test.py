"""``demo.sh`` runs the steps every path shares, against a stand-in ``pacific``.

The stand-in records each command, keeps each file ``policy apply`` is given,
and answers ``auth status`` and ``policy apply`` as the CLI does, so the tests
see what the script really sends: each category uploaded with its label, the
agent with the admin's id in it, the policy attached to it, and the edit that
narrows it.
"""

import os
import shlex
import subprocess
from pathlib import Path

import pytest
import yaml

HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "demo.sh"
ADMIN = "0190a1b2-0000-7000-8000-0000000000aa"

FAKE_PACIFIC = """#!/usr/bin/env bash
printf '%s\\n' "$*" >>"$PACIFIC_FAKE_LOG"
case "$1 $2" in
  "auth status")
    printf 'profile: demo -> https://api.pacific.app\\nuser:    {admin}\\nauth:    oauth\\n'
    ;;
  "policy apply")
    n=$(ls "$PACIFIC_FAKE_LOG".applied.* 2>/dev/null | wc -l | tr -d ' ')
    cp "$4" "$PACIFIC_FAKE_LOG.applied.$n"
    printf '{{\\n  "enforcement_scope": {{\\n    "document_statements_enforced": %s\\n  }}\\n}}\\n' "$PACIFIC_FAKE_ENFORCED"
    ;;
esac
"""
FAKE_UV = """#!/usr/bin/env bash
printf 'uv %s\\n' "$*" >>"$PACIFIC_FAKE_LOG"
"""


def _manifest() -> dict:
    return yaml.safe_load(
        (HERE / "corpus" / "manifest.yaml").read_text(encoding="utf-8")
    )


def _run(
    tmp_path: Path, step: str, *, enforced: bool = True
) -> subprocess.CompletedProcess[str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    for name, body in (("pacific", FAKE_PACIFIC.format(admin=ADMIN)), ("uv", FAKE_UV)):
        fake = bin_dir / name
        fake.write_text(body, encoding="utf-8")
        fake.chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "PACIFIC_FAKE_LOG": str(tmp_path / "calls.log"),
        "PACIFIC_FAKE_ENFORCED": "true" if enforced else "false",
    }
    return subprocess.run(
        ["bash", str(SCRIPT), step],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _calls(tmp_path: Path) -> list[list[str]]:
    log = tmp_path / "calls.log"
    return [shlex.split(line) for line in log.read_text(encoding="utf-8").splitlines()]


def _applied(tmp_path: Path) -> list[dict]:
    return [
        yaml.safe_load(
            (tmp_path / f"calls.log.applied.{index}").read_text(encoding="utf-8")
        )
        for index in range(len(list(tmp_path.glob("calls.log.applied.*"))))
    ]


def test_the_script_is_valid_bash() -> None:
    assert subprocess.run(["bash", "-n", str(SCRIPT)], check=False).returncode == 0


def test_setup_uploads_each_category_with_its_label_then_creates_and_attaches(
    tmp_path: Path,
) -> None:
    manifest = _manifest()

    result = _run(tmp_path, "setup")

    assert result.returncode == 0, result.stderr
    calls = _calls(tmp_path)
    uploads = [call for call in calls if call[:2] == ["documents", "upload"]]
    by_labels = {}
    for call in uploads:
        labels = tuple(call[index + 1] for index, arg in enumerate(call) if arg == "-l")
        assert "--skip-existing" in call and "--wait" in call and "-a" not in call
        by_labels[labels] = {Path(arg).name for arg in call if arg.endswith(".pdf")}
    expected: dict[tuple[str, ...], set[str]] = {}
    for document in manifest["documents"]:
        expected.setdefault(tuple(document["labels"]), set()).add(document["file"])
    assert by_labels == expected
    agent, policy = _applied(tmp_path)
    assert agent["kind"] == "Agent"
    assert agent["spec"]["acts_as"] == f"prn:user:{ADMIN}"
    assert policy["metadata"]["name"] == manifest["policy_name"]
    assert len(policy["spec"]["statements"][0]["when"]) == 1, (
        "version 1: both categories"
    )
    applies = [call for call in calls if call[:2] == ["policy", "apply"]]
    assert "--accept-mcp-terms" in applies[0] and "--accept-mcp-terms" not in applies[1]
    assert all("--overwrite" in call for call in applies)
    assert calls[-1] == [
        "policy",
        "attach",
        manifest["policy_name"],
        "agent",
        manifest["agent_name"],
    ], "attached after both exist"


def test_restrict_applies_the_edit_and_warns_without_enforcement(
    tmp_path: Path,
) -> None:
    result = _run(tmp_path, "restrict", enforced=False)

    assert result.returncode == 0, result.stderr
    (policy,) = _applied(tmp_path)
    assert [
        condition["value"] for condition in policy["spec"]["statements"][0]["when"]
    ] == [
        "agent-demo",
        "general",
    ]
    assert "documents mode is not 'enforce'" in result.stderr
    assert not any(call[:2] == ["auth", "status"] for call in _calls(tmp_path)), (
        "a policy file has no {{ADMIN}} to fill"
    )


def test_unrestrict_applies_version_one_again(tmp_path: Path) -> None:
    _run(tmp_path, "unrestrict")

    (policy,) = _applied(tmp_path)
    assert len(policy["spec"]["statements"][0]["when"]) == 1


def test_an_enforcing_organization_gets_no_warning(tmp_path: Path) -> None:
    result = _run(tmp_path, "restrict", enforced=True)

    assert "WARNING" not in result.stderr


def test_list_and_generate_run_what_they_say(tmp_path: Path) -> None:
    _run(tmp_path, "list")
    _run(tmp_path, "generate")

    (listed, generated) = _calls(tmp_path)
    assert listed == ["documents", "list", "--all"]
    assert generated[:2] == ["uv", "run"] and generated[2].endswith(
        "corpus/make_pdfs.py"
    )


def test_teardown_detaches_then_deletes_the_policy_and_the_agent(
    tmp_path: Path,
) -> None:
    manifest = _manifest()

    result = _run(tmp_path, "teardown")

    assert result.returncode == 0, result.stderr
    assert _calls(tmp_path) == [
        ["policy", "detach", manifest["policy_name"], "agent", manifest["agent_name"]],
        ["policy", "delete", manifest["policy_name"], "--yes"],
        ["policy", "delete", manifest["agent_name"], "--kind", "agents", "--yes"],
    ]


@pytest.mark.parametrize("step", ["", "upload"])
def test_an_unknown_step_prints_the_steps(tmp_path: Path, step: str) -> None:
    result = _run(tmp_path, step)

    assert result.returncode == 2
    assert "demo.sh restrict" in result.stdout
    assert "demo.sh agent" in result.stdout
    assert "demo.sh teardown" in result.stdout


def test_agent_creates_and_attaches_without_uploading(tmp_path: Path) -> None:
    manifest = _manifest()

    result = _run(tmp_path, "agent")

    assert result.returncode == 0, result.stderr
    calls = _calls(tmp_path)
    assert not any(call[:2] == ["documents", "upload"] for call in calls)
    agent, policy = _applied(tmp_path)
    assert agent["kind"] == "Agent" and policy["kind"] == "PermissionPolicy"
    assert calls[-1] == [
        "policy",
        "attach",
        manifest["policy_name"],
        "agent",
        manifest["agent_name"],
    ]
