"""Path A's walkthrough, run straight through against a stand-in ``pacific``.

The stand-in answers each command the way the CLI does (``search --json``
prints ``query``, ``as_agent``, ``files`` and ``chunks``; ``documents list
--json`` an array of documents with their labels; ``policy get`` the object
with its ``metadata.version``) and models the policy: demo-access starts by
allowing every agent-demo document, and once its general-only version is
applied in an organization that enforces document rules, a search as the
agent no longer returns a restricted document, while a search as you still
does. The table, final line and exit status are what a prod rehearsal reads.
"""

import json
import os
import re
import shutil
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
with open(os.environ["PACIFIC_FAKE_LOG"], "a", encoding="utf-8") as log:
    log.write(json.dumps(args) + "\n")
config = json.loads(Path(os.environ["PACIFIC_FAKE_CONFIG"]).read_text(encoding="utf-8"))
state_file = Path(os.environ["PACIFIC_FAKE_STATE"])
state = (
    json.loads(state_file.read_text(encoding="utf-8"))
    if state_file.exists()
    else {"version": 0, "general_only": False}
)
enforced = os.environ["PACIFIC_FAKE_ENFORCED"] == "true"

if args[:2] == ["auth", "status"]:
    print("profile: demo -> https://api.pacific.app")
    print(f"user:    {config['admin']}")
elif args[:2] == ["policy", "apply"]:
    text = Path(args[args.index("-f") + 1]).read_text(encoding="utf-8")
    if "kind: PermissionPolicy" in text:
        state = {"version": state["version"] + 1, "general_only": "value: general" in text}
        state_file.write_text(json.dumps(state), encoding="utf-8")
    print(json.dumps({"enforcement_scope": {"document_statements_enforced": enforced}}, indent=2))
elif args[:2] == ["policy", "get"]:
    when = [{"attr": "resource.metadata.labels", "op": "contains", "value": "agent-demo"}]
    if state["general_only"]:
        when.append({"attr": "resource.metadata.labels", "op": "contains", "value": "general"})
    print(json.dumps({
        "kind": "PermissionPolicy",
        "metadata": {"name": args[2], "version": state["version"]},
        "api_version": "policy.pacific.app/v1alpha1",
        "spec": {"role": "grant", "mode": "allowlist", "statements": [
            {"sid": "DemoDocuments", "effect": "allow",
             "actions": ["document:Search", "document:Read"], "when": when}
        ]},
    }, indent=2))
elif args[:2] == ["documents", "list"]:
    documents = [
        {"document_id": index + 1, "file_name": file, "metadata": {"labels": labels}}
        for index, (file, labels) in enumerate(config["listed"])
    ]
    if "--json" in args:
        print(json.dumps(documents, indent=2))
    else:
        for document in documents:
            print(document["document_id"], document["file_name"], ", ".join(document["metadata"]["labels"]))
elif args[0] == "search":
    query = args[1]
    agent = args[args.index("--as-agent") + 1] if "--as-agent" in args else None
    if agent is not None and os.environ.get("PACIFIC_FAKE_AGENT_FAILS") == "true":
        print("Error: search_content refused (not_permitted): no documents:read", file=sys.stderr)
        sys.exit(1)
    file, category = config["probes"][query]
    hidden = agent is not None and enforced and state["general_only"] and category != "general"
    # A search always finds something: other documents that match a little.
    files = ([] if hidden else [file]) + ["unrelated-notes.pdf"]
    print(json.dumps({"query": query, "as_agent": agent, "files": files, "chunks": []}))
else:
    print(f"(pacific {' '.join(args)})")
'''

FAKE_UV = """#!/usr/bin/env bash
printf '%s\\n' "uv $*" >>"$PACIFIC_FAKE_LOG.uv"
"""


def _manifest() -> dict:
    return yaml.safe_load(MANIFEST.read_text(encoding="utf-8"))


def _run(
    tmp_path: Path,
    *args: str,
    enforced: bool = True,
    agent_fails: bool = False,
    unlisted: tuple[str, ...] = (),
    with_uv: bool = True,
) -> subprocess.CompletedProcess[str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    (bin_dir / "pacific").write_text(FAKE_PACIFIC, encoding="utf-8")
    (bin_dir / "pacific").chmod(0o755)
    path = [str(bin_dir), *os.environ["PATH"].split(os.pathsep)]
    if with_uv:
        (bin_dir / "uv").write_text(FAKE_UV, encoding="utf-8")
        (bin_dir / "uv").chmod(0o755)
    else:
        real = shutil.which("uv")
        if real is not None:
            beside = Path(real).parent
            if (beside / "python3").exists() or (beside / "bash").exists():
                pytest.skip("uv shares a directory with python3 or bash here")
            path = [entry for entry in path if Path(entry) != beside]
    documents = _manifest()["documents"]
    config = {
        "admin": ADMIN,
        "probes": {d["probe"]: [d["file"], d["category"]] for d in documents},
        "listed": [
            [d["file"], d["labels"]] for d in documents if d["file"] not in unlisted
        ]
        + [["unrelated-notes.pdf", ["finance"]]],
    }
    (tmp_path / "config.json").write_text(json.dumps(config), encoding="utf-8")
    env = {
        **os.environ,
        "PATH": os.pathsep.join(path),
        "PACIFIC_FAKE_LOG": str(tmp_path / "calls.log"),
        "PACIFIC_FAKE_STATE": str(tmp_path / "state.json"),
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
    """The before/after table's rows by file: category, agent before, agent after, you after."""
    rows = stdout.split("== Before and after the edit ==", 1)[1].splitlines()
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
        [document["category"], document["file"], document["probe"]]
        for document in _manifest()["documents"]
    ]


def test_an_edit_that_holds_passes_with_the_table_a_customer_reads(
    tmp_path: Path,
) -> None:
    result = _run(tmp_path, "--no-pause")

    assert result.returncode == 0, result.stdout + result.stderr
    table = _table(result.stdout)
    assert len(table) == 8
    for document in _manifest()["documents"]:
        category = document["category"]
        after = "found" if category == "general" else "not found"
        assert table[document["file"]] == [category, "found", after, "found"]
    assert (
        "After the edit the agent finds 4 of 4 general documents and 0 of 4 "
        "restricted ones; you still find 8 of 8." in result.stdout
    )
    assert "PASS" in result.stdout
    assert "undo it with: demos/agent_access/demo.sh unrestrict" in result.stdout


def test_it_shows_the_uploads_and_the_policy_before_and_after_the_edit(
    tmp_path: Path,
) -> None:
    result = _run(tmp_path, "--no-pause")

    assert re.search(r"board-minutes\.pdf\s+agent-demo, restricted", result.stdout)
    assert re.search(r"travel-policy\.pdf\s+agent-demo, general", result.stdout)
    before = (
        "demo-access is at version 1: the agent may search and read a document "
        "when labels contains agent-demo."
    )
    after = (
        "demo-access is at version 2: the agent may search and read a document "
        "when labels contains agent-demo and labels contains general."
    )
    assert before in result.stdout and after in result.stdout
    assert result.stdout.index(before) < result.stdout.index(after)


def test_it_runs_demo_sh_s_steps_and_searches_as_you_and_as_the_agent(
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
    assert ["agents", "list"] in calls, "check proves the MCP sign-in"
    assert ["policy", "attach", "demo-access", "agent", "demo_reader"] in calls
    gets = [i for i, call in enumerate(calls) if call[:2] == ["policy", "get"]]
    edit = [
        i
        for i, call in enumerate(calls)
        if call[:2] == ["policy", "apply"] and "demo-access.general-only" in call[3]
    ]
    assert len(gets) == 2 and len(edit) == 1
    assert gets[0] < edit[0] < gets[1], "the policy is shown before and after the edit"
    generated = (tmp_path / "calls.log.uv").read_text(encoding="utf-8")
    assert "make_pdfs.py" in generated


def test_without_uv_it_skips_generating_and_says_the_pdfs_are_committed(
    tmp_path: Path,
) -> None:
    result = _run(tmp_path, "--no-pause", with_uv=False)

    assert "Skipped: uv is not installed" in result.stdout
    assert result.returncode == 0, result.stdout + result.stderr


def test_without_enforcement_the_edit_shows_nothing_and_the_run_fails(
    tmp_path: Path,
) -> None:
    result = _run(tmp_path, "--no-pause", enforced=False)

    assert result.returncode == 1
    assert "documents mode is not 'enforce'" in result.stderr, "demo.sh's warning"
    assert "agent finds 4 of 4 general documents and 4 of 4 restricted" in result.stdout
    assert "FAIL" in result.stdout
    assert "is the organization's documents mode 'enforce'?" in result.stdout


def test_an_upload_missing_from_the_list_fails_the_run(tmp_path: Path) -> None:
    result = _run(tmp_path, "--no-pause", unlisted=("workforce-plan.pdf",))

    assert result.returncode == 1
    assert re.search(r"workforce-plan\.pdf\s+missing", result.stdout)
    assert (
        "workforce-plan.pdf is not listed with the labels agent-demo and restricted"
        in result.stdout
    )


def test_a_failed_search_as_the_agent_stops_the_walkthrough(tmp_path: Path) -> None:
    result = _run(tmp_path, "--no-pause", agent_fails=True)

    assert result.returncode == 1
    assert "no documents:read" in result.stderr
    assert "the walkthrough stops here" in result.stderr
    assert "Before and after" not in result.stdout
    assert not any(
        call[:2] == ["policy", "apply"] and "general-only" in json.dumps(call)
        for call in _calls(tmp_path)
    ), "nothing was edited"


@pytest.mark.parametrize("arg", ["--help", "--bogus"])
def test_help_and_a_wrong_option_print_how_to_run_it(tmp_path: Path, arg: str) -> None:
    result = _run(tmp_path, arg)

    assert result.returncode == (0 if arg == "--help" else 2)
    assert "walkthrough.sh --no-pause" in result.stdout + result.stderr
