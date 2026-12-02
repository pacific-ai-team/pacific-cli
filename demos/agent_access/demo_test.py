"""``demo.sh`` runs the steps every path shares, against a stand-in ``pacific``.

The stand-in records each command and answers ``auth status`` and ``policy
apply`` as the CLI does, so the tests see what the script really sends: the
uploads the manifest lists, an agent file with the admin's id in it, and the
warning when the organization does not enforce document rules yet.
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
    cp "$4" "$PACIFIC_FAKE_LOG.applied"
    printf '{{\\n  "enforcement_scope": {{\\n    "document_statements_enforced": %s\\n  }}\\n}}\\n' "$PACIFIC_FAKE_ENFORCED"
    ;;
esac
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
    fake = bin_dir / "pacific"
    fake.write_text(FAKE_PACIFIC.format(admin=ADMIN), encoding="utf-8")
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


def test_the_script_is_valid_bash() -> None:
    assert subprocess.run(["bash", "-n", str(SCRIPT)], check=False).returncode == 0


def test_setup_uploads_each_tier_as_the_manifest_lists_and_creates_the_agent(
    tmp_path: Path,
) -> None:
    manifest = _manifest()

    result = _run(tmp_path, "setup")

    assert result.returncode == 0, result.stderr
    uploads = [call for call in _calls(tmp_path) if call[:2] == ["documents", "upload"]]
    by_tier = {}
    for call in uploads:
        attribute = call[call.index("-a") + 1]
        assert call[call.index("-l") + 1] == manifest["label"]
        assert "--skip-existing" in call and "--wait" in call
        by_tier[attribute] = {Path(arg).name for arg in call if arg.endswith(".pdf")}
    expected = {}
    for document in manifest["documents"]:
        (tier,) = document["attributes"]["tier"]
        expected.setdefault(f"tier={tier}", set()).add(document["file"])
    assert by_tier == expected
    applied = (tmp_path / "calls.log.applied").read_text(encoding="utf-8")
    assert "{{ADMIN}}" not in applied
    assert f"prn:user:{ADMIN}" in applied
    assert f"name: {manifest['agent_name']}" in applied
    (apply,) = [call for call in _calls(tmp_path) if call[:2] == ["policy", "apply"]]
    assert {"--overwrite", "--accept-mcp-terms"} <= set(apply)


def test_restrict_applies_the_restricted_version_and_warns_without_enforcement(
    tmp_path: Path,
) -> None:
    result = _run(tmp_path, "restrict", enforced=False)

    assert result.returncode == 0, result.stderr
    applied = (tmp_path / "calls.log.applied").read_text(encoding="utf-8")
    assert "GeneralOnly" in applied and "{{ADMIN}}" not in applied
    assert "documents mode is not 'enforce'" in result.stderr


def test_an_enforcing_organization_gets_no_warning(tmp_path: Path) -> None:
    result = _run(tmp_path, "restrict", enforced=True)

    assert "WARNING" not in result.stderr


def test_teardown_deletes_only_the_agent(tmp_path: Path) -> None:
    result = _run(tmp_path, "teardown")

    assert result.returncode == 0, result.stderr
    assert _calls(tmp_path) == [
        ["policy", "delete", _manifest()["agent_name"], "--kind", "agents", "--yes"]
    ]


@pytest.mark.parametrize("step", ["", "upload"])
def test_an_unknown_step_prints_the_steps(tmp_path: Path, step: str) -> None:
    result = _run(tmp_path, step)

    assert result.returncode == 2
    assert "demo.sh restrict" in result.stdout
