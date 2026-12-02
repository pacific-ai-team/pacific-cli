"""Path A's walkthrough, run straight through against a stand-in ``pacific``.

The stand-in answers each command the way the CLI does (``search --json``
prints ``query``, ``as_agent``, ``files`` and ``chunks``) and models the
restriction: once the restricted agent file is applied in an organization
that enforces document rules, a search as the agent no longer returns a
restricted document, while a search as you still does. The walkthrough's
table, final line and exit status are what a prod rehearsal reads.
"""

import json
import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml

HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "walkthrough.sh"
MANIFEST = HERE.parent / "corpus" / "manifest.yaml"
ADMIN = "0190a1b2-0000-7000-8000-0000000000aa"

FAKE_PACIFIC = r'''#!/usr/bin/env python3
"""A stand-in for the pacific CLI: records each call, answers as the CLI does."""
import json, os, sys
from pathlib import Path

args = sys.argv[1:]
state = Path(os.environ["PACIFIC_FAKE_STATE"])
with open(os.environ["PACIFIC_FAKE_LOG"], "a", encoding="utf-8") as log:
    log.write(json.dumps(args) + "\n")
config = json.loads(Path(os.environ["PACIFIC_FAKE_CONFIG"]).read_text(encoding="utf-8"))
enforced = os.environ["PACIFIC_FAKE_ENFORCED"] == "true"

if args[:2] == ["auth", "status"]:
    print("profile: demo -> https://api.pacific.app")
    print(f"user:    {config['admin']}")
elif args[:2] == ["policy", "apply"]:
    text = Path(args[args.index("-f") + 1]).read_text(encoding="utf-8")
    restricted = "GeneralOnly" in text
    state.write_text("restricted" if restricted and enforced else "open", encoding="utf-8")
    print(json.dumps({"enforcement_scope": {"document_statements_enforced": enforced}}, indent=2))
elif args[0] == "search":
    query = args[1]
    agent = args[args.index("--as-agent") + 1] if "--as-agent" in args else None
    if agent is not None and os.environ.get("PACIFIC_FAKE_AGENT_FAILS") == "true":
        print("Error: search_content refused (not_permitted): no documents:read", file=sys.stderr)
        sys.exit(1)
    file, tier = config["probes"][query]
    restricted = state.exists() and state.read_text(encoding="utf-8") == "restricted"
    hidden = agent is not None and restricted and tier != "general"
    # A search always finds something: the other documents that match a little.
    files = ([] if hidden else [file]) + [config["filler"]]
    print(json.dumps({"query": query, "as_agent": agent, "files": files, "chunks": []}))
else:
    print(f"(pacific {' '.join(args)})")
'''


def _manifest() -> dict:
    return yaml.safe_load(MANIFEST.read_text(encoding="utf-8"))


def _run(
    tmp_path: Path, *args: str, enforced: bool = True, agent_fails: bool = False
) -> subprocess.CompletedProcess[str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    fake = bin_dir / "pacific"
    fake.write_text(FAKE_PACIFIC, encoding="utf-8")
    fake.chmod(0o755)
    documents = _manifest()["documents"]
    config = {
        "admin": ADMIN,
        "probes": {
            document["probe"]: [document["file"], document["attributes"]["tier"][0]]
            for document in documents
        },
        "filler": "unrelated-notes.pdf",
    }
    (tmp_path / "config.json").write_text(json.dumps(config), encoding="utf-8")
    env = {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "PACIFIC_FAKE_LOG": str(tmp_path / "calls.log"),
        "PACIFIC_FAKE_STATE": str(tmp_path / "state"),
        "PACIFIC_FAKE_CONFIG": str(tmp_path / "config.json"),
        "PACIFIC_FAKE_ENFORCED": "true" if enforced else "false",
        "PACIFIC_FAKE_AGENT_FAILS": "true" if agent_fails else "false",
    }
    return subprocess.run(
        ["bash", str(SCRIPT), *args],
        env=env,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        check=False,
    )


def _calls(tmp_path: Path) -> list[list[str]]:
    log = (tmp_path / "calls.log").read_text(encoding="utf-8")
    return [json.loads(line) for line in log.splitlines()]


def _table(stdout: str) -> dict[str, list[str]]:
    """The before/after table's rows by file: tier, agent before, agent after, you after."""
    rows = stdout.split("== Before and after ==", 1)[1].splitlines()
    parsed: dict[str, list[str]] = {}
    for row in rows:
        cells = re.split(r"\s{2,}", row.strip())
        if len(cells) == 5 and cells[1].endswith(".pdf"):
            parsed[cells[1]] = [cells[0], cells[2], cells[3], cells[4]]
    return parsed


def test_the_script_is_valid_bash() -> None:
    assert subprocess.run(["bash", "-n", str(SCRIPT)], check=False).returncode == 0


def test_the_documents_it_probes_are_the_manifest_s() -> None:
    lines = re.findall(
        r"^(general|restricted)\|([^|\n]+)\|([^\n]+)$",
        SCRIPT.read_text(encoding="utf-8"),
        flags=re.MULTILINE,
    )
    assert [list(line) for line in lines] == [
        [document["attributes"]["tier"][0], document["file"], document["probe"]]
        for document in _manifest()["documents"]
    ]


def test_a_restriction_that_holds_passes_with_the_table_a_customer_reads(
    tmp_path: Path,
) -> None:
    result = _run(tmp_path, "--no-pause")

    assert result.returncode == 0, result.stdout + result.stderr
    table = _table(result.stdout)
    assert len(table) == 8
    for document in _manifest()["documents"]:
        tier = document["attributes"]["tier"][0]
        after = "found" if tier == "general" else "not found"
        assert table[document["file"]] == [tier, "found", after, "found"]
    assert (
        "After the restriction the agent finds 4 of 4 general documents and 0 of 4 "
        "restricted ones; you still find 8 of 8." in result.stdout
    )
    assert "PASS" in result.stdout
    assert "undo it with: demos/agent_access/demo.sh unrestrict" in result.stdout


def test_it_searches_as_you_and_as_the_agent_through_demo_sh_s_steps(
    tmp_path: Path,
) -> None:
    _run(tmp_path, "--no-pause")

    calls = _calls(tmp_path)
    searches = [call for call in calls if call[0] == "search"]
    as_agent = [call for call in searches if "--as-agent" in call]
    assert len(searches) == 32, "8 probes as you and as the agent, before and after"
    assert len(as_agent) == 16
    assert all(call[call.index("--as-agent") + 1] == "demo_reader" for call in as_agent)
    assert all("--json" in call for call in searches)
    applied = [call for call in calls if call[:2] == ["policy", "apply"]]
    assert len(applied) == 2, (
        "setup creates the agent, restrict writes its next version"
    )
    assert ["agents", "list"] in calls, "check proves the MCP sign-in"


def test_without_enforcement_the_restriction_shows_nothing_and_the_run_fails(
    tmp_path: Path,
) -> None:
    result = _run(tmp_path, "--no-pause", enforced=False)

    assert result.returncode == 1
    assert "documents mode is not 'enforce'" in result.stderr, "demo.sh's warning"
    assert "agent finds 4 of 4 general documents and 4 of 4 restricted" in result.stdout
    assert "FAIL" in result.stdout
    assert "is the organization's documents mode 'enforce'?" in result.stdout


def test_a_failed_search_as_the_agent_stops_the_walkthrough(tmp_path: Path) -> None:
    result = _run(tmp_path, "--no-pause", agent_fails=True)

    assert result.returncode == 1
    assert "no documents:read" in result.stderr
    assert "the walkthrough stops here" in result.stderr
    assert "Before and after" not in result.stdout
    assert not any(
        call[:2] == ["policy", "apply"] and "GeneralOnly" in json.dumps(call)
        for call in _calls(tmp_path)
    )


@pytest.mark.parametrize("arg", ["--help", "--bogus"])
def test_help_and_a_wrong_option_print_how_to_run_it(tmp_path: Path, arg: str) -> None:
    result = _run(tmp_path, arg)

    assert result.returncode == (0 if arg == "--help" else 2)
    assert "walkthrough.sh --no-pause" in result.stdout + result.stderr
