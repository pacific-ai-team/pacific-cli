"""``demo.sh`` against a stand-in ``pacific`` and a stand-in ``claude``.

The stand-ins record each command, what it was handed on stdin, and for
``claude`` where it ran and with what in its environment. So the tests see
what the script really does: the minted key's value goes from ``keys create``
to ``agent-secrets put`` and nowhere else, Claude Code is boxed in to
``pacific agent-run`` on the agent's own profile and keeps one conversation,
and teardown removes what setup made.
"""

from __future__ import annotations

import io
import json
import os
import re
import shlex
import subprocess
from pathlib import Path

import pytest
import yaml
from claude_stream import (
    BOLD,
    CYAN,
    RESET,
    SHOWN_OUTPUT_LINES,
    ClaudeStreamPrinter,
)

HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "demo.sh"
ADMIN = "0190a1b2-0000-7000-8000-0000000000aa"
MINTED_KEY = "pk_demo_" + "Zq9" * 12
MINTED_KEY_ID = "key_01JDEMO"
AGENT_KEY = "ak_demo_" + "Xw4" * 12
SESSION = "6f1c-demo-session"
LINK = "https://app.pacific.app/approvals/requests/tok_123-abc"

FAKE_PACIFIC = r"""#!/usr/bin/env bash
log="$PACIFIC_FAKE_DIR/pacific.log"
printf '%s\n' "$(printf '%q ' "$@")" >>"$log"
profile=""
if [ "$1" = "-p" ]; then profile="$2"; shift 2; fi
case "$1 ${2:-}" in
  "profile show")
    if [ -n "$profile" ]; then
      printf 'profile:    %s  [chosen by flag]\nserver:     https://api.pacific.app\ncredential: %s\n' \
        "$profile" "${PACIFIC_FAKE_AGENT_CREDENTIAL:-signed out}"
    else
      printf 'profile:    admin  [chosen by current]\nserver:     https://api.pacific.app\ncredential: browser session\negress:     https://agent-egress.pacific.app\n'
    fi
    ;;
  "whoami "*) printf 'profile: admin -> https://api.pacific.app\nuser:    %s\nauth:    oauth\n' "$PACIFIC_FAKE_ADMIN" ;;
  "policy enforcement") printf 'tool calls: %s\ndocuments: enforced\n' "${PACIFIC_FAKE_TOOL_CALLS:-enforced}" ;;
  "policy apply")
    n=$(ls "$PACIFIC_FAKE_DIR"/applied.* 2>/dev/null | wc -l | tr -d ' ')
    cp "$4" "$PACIFIC_FAKE_DIR/applied.$n"
    ;;
  "agent-run --help") printf 'Commands:\n  curl     Make a request\n  secrets  What this run may use\n' ;;
  "keys create")
    printf '{"key_id": "%s", "token_prefix": "pk_demo", "name": "x", "scopes": [], "created_at": "2026-12-15T00:00:00Z", "expires_at": null, "token": "%s"}\n' \
      "$PACIFIC_FAKE_MINTED_KEY_ID" "$PACIFIC_FAKE_MINTED_KEY"
    ;;
  "admin agent-secrets")
    if [ "$3" = "put" ]; then cat >"$PACIFIC_FAKE_DIR/stored-value.$4"; fi
    ;;
  "auth set-key") cat >"$PACIFIC_FAKE_DIR/agent-key" ;;
  "agent-run start")
    printf '%s\n' "${PACIFIC_PROFILE:-$profile}" >>"$PACIFIC_FAKE_DIR/started"
    printf 'Started an agent run.\n'
    ;;
  "agent-run skill")
    mkdir -p "$4/.claude/skills/pacific-agent-run"
    printf -- '---\nname: pacific-agent-run\n---\n' >"$4/.claude/skills/pacific-agent-run/SKILL.md"
    ;;
  "agent-run curl")
    case "$*" in
      *httpbin.org*)
        printf 'reply_withheld: The outside system answered and the reply is withheld: it carried the secret, or could not be checked for it.\n' >&2
        exit 1
        ;;
      *) printf '{"data": {"ok": true, "auth_type": "pat"}}\n' ;;
    esac
    ;;
esac
"""

FAKE_CLAUDE = r"""#!/usr/bin/env bash
dir="$PACIFIC_FAKE_DIR"
turn=$(ls "$dir"/claude.* 2>/dev/null | wc -l | tr -d ' ')
{
  printf '%s\n' "$(printf '%q ' "$@")"
  printf 'cwd=%s\n' "$PWD"
  printf 'PACIFIC_PROFILE=%s\n' "${PACIFIC_PROFILE:-}"
  printf 'PACIFIC_API_KEY=%s\n' "${PACIFIC_API_KEY-<unset>}"
  printf 'BASH_DEFAULT_TIMEOUT_MS=%s\n' "${BASH_DEFAULT_TIMEOUT_MS-<unset>}"
  printf 'started=%s\n' "$(tail -n 1 "$dir/started" 2>/dev/null)"
} >"$dir/claude.$turn"
printf '{"type":"system","subtype":"init","session_id":"%s"}\n' "$PACIFIC_FAKE_SESSION"
printf '{"type":"assistant","message":{"content":[{"type":"tool_use","id":"t1","name":"Bash","input":{"command":"pacific agent-run secrets"}}]}}\n'
printf '{"type":"user","message":{"content":[{"type":"tool_result","tool_use_id":"t1","content":"pacific_api: Pacific'"'"'s public API"}]}}\n'
printf '{"type":"assistant","message":{"content":[{"type":"tool_use","id":"t2","name":"Bash","input":{"command":"pacific agent-run curl --secret pacific_api -X POST"}}]}}\n'
result="needs_approval: A policy holds this use.\nThe person who answers for this run decides at:\n\n  $PACIFIC_FAKE_LINK\n"
printf '{"type":"user","message":{"content":[{"type":"tool_result","tool_use_id":"t2","is_error":true,"content":"%s"}]}}\n' "$result"
printf '{"type":"assistant","message":{"content":[{"type":"text","text":"Run %s done."}]}}\n' "$turn"
printf '{"type":"result","subtype":"success","session_id":"%s","result":"ok"}\n' "$PACIFIC_FAKE_SESSION"
"""


def _run(
    tmp_path: Path,
    step: str,
    *arguments: str,
    stdin: str = "",
    **environment: str,
) -> subprocess.CompletedProcess[str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    for name, body in (("pacific", FAKE_PACIFIC), ("claude", FAKE_CLAUDE)):
        fake = bin_dir / name
        fake.write_text(body, encoding="utf-8")
        fake.chmod(0o755)
    fakes = tmp_path / "fakes"
    fakes.mkdir(exist_ok=True)
    env = {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "PACIFIC_FAKE_DIR": str(fakes),
        "PACIFIC_FAKE_ADMIN": ADMIN,
        "PACIFIC_FAKE_MINTED_KEY": MINTED_KEY,
        "PACIFIC_FAKE_MINTED_KEY_ID": MINTED_KEY_ID,
        "PACIFIC_FAKE_SESSION": SESSION,
        "PACIFIC_FAKE_LINK": LINK,
        "PACIFIC_DEMO_HOME": str(tmp_path / "home"),
        "PACIFIC_DEMO_PAUSE": "0",
        "PACIFIC_DEMO_TYPE_DELAY": "0",
        "PACIFIC_DEMO_OPEN_LINKS": "0",
        "PACIFIC_API_KEY": "the-presenters-own-key",
        **environment,
    }
    env.pop("PACIFIC_PROFILE", None)
    return subprocess.run(
        ["bash", str(SCRIPT), step, *arguments],
        env=env,
        input=stdin,
        capture_output=True,
        text=True,
        check=False,
    )


def _pacific_calls(tmp_path: Path) -> list[list[str]]:
    log = tmp_path / "fakes" / "pacific.log"
    return [shlex.split(line) for line in log.read_text(encoding="utf-8").splitlines()]


def _claude_turns(tmp_path: Path) -> list[list[str]]:
    turns = sorted(
        (tmp_path / "fakes").glob("claude.*"), key=lambda path: int(path.suffix[1:])
    )
    return [path.read_text(encoding="utf-8").splitlines() for path in turns]


def _yaml(name: str) -> dict:
    return yaml.safe_load((HERE / name).read_text(encoding="utf-8"))


def test_the_script_is_valid_bash() -> None:
    assert subprocess.run(["bash", "-n", str(SCRIPT)], check=False).returncode == 0


def test_setup_hands_the_minted_key_to_the_egress_and_shows_it_nowhere(
    tmp_path: Path,
) -> None:
    result = _run(tmp_path, "setup", stdin=AGENT_KEY)

    assert result.returncode == 0, result.stderr
    fakes = tmp_path / "fakes"
    assert (fakes / "stored-value.pacific_api").read_text(
        encoding="utf-8"
    ) == MINTED_KEY
    # httpbin's is a made-up token, new each setup, shown nowhere either.
    token = (fakes / "stored-value.httpbin_demo").read_text(encoding="utf-8")
    assert token.startswith("demo_")
    assert len(token) > 30
    for value in (MINTED_KEY, AGENT_KEY, token):
        assert value not in result.stdout + result.stderr
    # Only the key's id is kept, for teardown to revoke it.
    kept = "".join(
        path.read_text(encoding="utf-8")
        for path in (tmp_path / "home").rglob("*")
        if path.is_file()
    )
    assert MINTED_KEY not in kept
    assert token not in kept
    assert (tmp_path / "home" / "minted-key-id").read_text(
        encoding="utf-8"
    ).strip() == MINTED_KEY_ID
    calls = _pacific_calls(tmp_path)
    [create] = [call for call in calls if call[:2] == ["keys", "create"]]
    assert create[create.index("--expires") + 1] == "7d"
    assert {create[index + 1] for index, arg in enumerate(create) if arg == "-s"} == {
        "documents:read",
        "documents:write",
    }
    put, echo = [
        call for call in calls if call[:3] == ["admin", "agent-secrets", "put"]
    ]
    assert put[3] == "pacific_api"
    assert put[put.index("--destination") + 1] == "api.pacific.app"
    assert "--value-stdin" in put
    assert echo[3] == "httpbin_demo"
    assert echo[echo.index("--destination") + 1] == "httpbin.org"
    assert "--value-stdin" in echo
    assert "https://httpbin.org/anything" in echo[echo.index("--description") + 1]
    # The stored description is what tells an agent the API's address and what
    # each probe does: `agent-run secrets` returns it, and Claude Code is told
    # nothing else about the API.
    described = put[put.index("--description") + 1]
    assert "https://api.pacific.app/public/v1/test-read" in described
    assert "https://api.pacific.app/public/v1/test-write" in described


def test_setup_makes_the_agent_its_policy_its_profile_and_claudes_workspace(
    tmp_path: Path,
) -> None:
    result = _run(tmp_path, "setup", stdin=AGENT_KEY)

    assert result.returncode == 0, result.stderr
    fakes = tmp_path / "fakes"
    agent = yaml.safe_load((fakes / "applied.0").read_text(encoding="utf-8"))
    assert agent["metadata"]["name"] == "support_bot"
    assert agent["spec"]["acts_as"] == f"prn:user:{ADMIN}"
    policy = yaml.safe_load((fakes / "applied.1").read_text(encoding="utf-8"))
    assert policy == _yaml("policies/support-bot-pacific-api.yaml")
    echo_policy = yaml.safe_load((fakes / "applied.2").read_text(encoding="utf-8"))
    assert echo_policy == _yaml("policies/support-bot-httpbin.yaml")
    calls = _pacific_calls(tmp_path)
    for name in ("support-bot-pacific-api", "support-bot-httpbin"):
        assert ["policy", "attach", name, "agent", "support_bot"] in calls
    assert [
        "profile",
        "add",
        "support-bot",
        "--base-url",
        "https://api.pacific.app",
        "--egress-url",
        "https://agent-egress.pacific.app",
    ] in calls
    assert (fakes / "agent-key").read_text(encoding="utf-8") == AGENT_KEY
    workspace = tmp_path / "home" / "workspace"
    instructions = (workspace / "CLAUDE.md").read_text(encoding="utf-8")
    # Who the agent is and how the demo runs; what it may call comes from Pacific.
    assert instructions == (HERE / "workspace" / "CLAUDE.md").read_text(
        encoding="utf-8"
    )
    assert "pacific-agent-run" in instructions
    for learned_from_pacific in ("api.pacific.app", "/public/v1/", "{{"):
        assert learned_from_pacific not in instructions
    assert (workspace / ".claude/skills/pacific-agent-run/SKILL.md").is_file()
    # Both paths are tried once, as the agent, before anyone records them:
    # httpbin's echo comes back withheld.
    rehearsed = [
        call[3:] for call in calls if call[:3] == ["-p", "support-bot", "agent-run"]
    ]
    assert rehearsed == [
        ["start"],
        ["secrets"],
        [
            "curl",
            "--secret",
            "pacific_api",
            "https://api.pacific.app/public/v1/test-read",
        ],
        ["curl", "--secret", "httpbin_demo", "https://httpbin.org/anything"],
        ["end"],
    ]
    assert "reply_withheld" in result.stderr


def test_setup_keeps_an_agent_key_the_profile_already_holds(tmp_path: Path) -> None:
    result = _run(tmp_path, "setup", PACIFIC_FAKE_AGENT_CREDENTIAL="API key")

    assert result.returncode == 0, result.stderr
    assert not (tmp_path / "fakes" / "agent-key").exists()


def test_an_organization_that_does_not_enforce_stops_setup_before_anything_is_made(
    tmp_path: Path,
) -> None:
    result = _run(tmp_path, "setup", PACIFIC_FAKE_TOOL_CALLS="not enforced")

    assert result.returncode == 1
    assert "not_enforcing" in result.stderr
    made = [
        call for call in _pacific_calls(tmp_path) if call[:2] != ["profile", "show"]
    ]
    assert all(call[:2] in (["whoami"], ["policy", "enforcement"]) for call in made)


@pytest.mark.parametrize(
    ("path", "asked"), [("pacific", "write probe"), ("httpbin", "httpbin")]
)
def test_play_runs_claude_once_boxed_in_to_agent_run_on_the_agents_profile(
    tmp_path: Path, path: str, asked: str
) -> None:
    assert _run(tmp_path, "setup", stdin=AGENT_KEY).returncode == 0

    result = _run(tmp_path, "play", path)

    assert result.returncode == 0, result.stderr
    [(arguments, cwd, profile, key, timeout, started)] = _claude_turns(tmp_path)
    words = shlex.split(arguments)
    assert words[0] == "-p"
    assert asked in words[1]
    assert words[words.index("--permission-mode") + 1] == "dontAsk"
    assert "--strict-mcp-config" in words
    assert "--resume" not in words
    assert words[words.index("--allowedTools") + 1 :] == [
        "Bash(pacific agent-run:*)",
        "Skill",
    ]
    assert cwd == f"cwd={tmp_path / 'home' / 'workspace'}"
    assert profile == "PACIFIC_PROFILE=support-bot"
    assert key == "PACIFIC_API_KEY=<unset>"
    # A command waiting on an approval is not cut off before it is approved.
    assert timeout == "BASH_DEFAULT_TIMEOUT_MS=600000"
    # Its run was started on screen, on the agent's profile, before it began.
    assert started == "started=support-bot"
    assert "pacific agent-run start" in result.stdout
    assert "Bash(pacific agent-run secrets)" in result.stdout
    assert "Run 0 done." in result.stdout
    assert (tmp_path / "home" / "approval-link").read_text(encoding="utf-8") == LINK


@pytest.mark.parametrize(
    ("wait", "asked", "not_asked"),
    [("0", "leave it held", "wait for me"), ("1", "wait for me", "leave it held")],
)
def test_the_write_waits_for_approval_only_when_asked_to(
    tmp_path: Path, wait: str, asked: str, not_asked: str
) -> None:
    assert _run(tmp_path, "setup", stdin=AGENT_KEY).returncode == 0

    result = _run(tmp_path, "play", "pacific", PACIFIC_DEMO_WAIT_FOR_APPROVAL=wait)

    assert result.returncode == 0, result.stderr
    [(arguments, *_)] = _claude_turns(tmp_path)
    prompt = shlex.split(arguments)[1]
    assert asked in prompt
    assert not_asked not in prompt


def test_play_with_no_path_plays_pacific(tmp_path: Path) -> None:
    assert _run(tmp_path, "setup", stdin=AGENT_KEY).returncode == 0

    assert _run(tmp_path, "play").returncode == 0

    [(arguments, *_)] = _claude_turns(tmp_path)
    assert "write probe" in shlex.split(arguments)[1]


@pytest.mark.parametrize("step", ["play", "record"])
def test_a_path_that_is_not_one_is_refused_before_anything_runs(
    tmp_path: Path, step: str
) -> None:
    result = _run(tmp_path, step, "nowhere")

    assert result.returncode == 1
    assert "there is no 'nowhere' path" in result.stderr
    assert not list((tmp_path / "fakes").glob("claude.*"))


def test_teardown_removes_what_setup_made_and_revokes_the_minted_key(
    tmp_path: Path,
) -> None:
    assert _run(tmp_path, "setup", stdin=AGENT_KEY).returncode == 0
    log = tmp_path / "fakes" / "pacific.log"
    log.write_text("", encoding="utf-8")

    result = _run(tmp_path, "teardown")

    assert result.returncode == 0, result.stderr
    calls = _pacific_calls(tmp_path)
    # The agent's run ends first, as the agent, so no run outlives the demo.
    assert calls[0] == ["agent-run", "end"]
    made_by_admin = [
        call[:4]
        for call in calls[1:]
        if call[:1] != ["-p"] and call[:2] != ["profile", "show"]
    ]
    assert made_by_admin == [
        ["policy", "detach", "support-bot-pacific-api", "agent"],
        ["policy", "rm", "support-bot-pacific-api", "--yes"],
        ["admin", "agent-secrets", "remove", "pacific_api"],
        ["policy", "detach", "support-bot-httpbin", "agent"],
        ["policy", "rm", "support-bot-httpbin", "--yes"],
        ["admin", "agent-secrets", "remove", "httpbin_demo"],
        ["keys", "revoke", MINTED_KEY_ID],
        ["policy", "rm", "support_bot", "--kind"],
        ["profile", "rm", "support-bot"],
    ]
    assert not (tmp_path / "home").exists()


@pytest.mark.parametrize("step", ["", "unknown"])
def test_an_unknown_step_prints_the_steps(tmp_path: Path, step: str) -> None:
    result = _run(tmp_path, step)

    assert result.returncode == 2
    assert "demo.sh setup" in result.stdout


# --- The stream printer ------------------------------------------------------


def _printed(*events: object, tmp_path: Path) -> str:
    out = io.StringIO()
    printer = ClaudeStreamPrinter(
        out,
        session_file=tmp_path / "session",
        link_file=tmp_path / "link",
        width=100,
    )
    for event in events:
        printer.event(event if isinstance(event, str) else json.dumps(event))
    return out.getvalue()


def test_the_printer_shows_each_command_and_the_start_of_its_output(
    tmp_path: Path,
) -> None:
    output = "\n".join(f"line {index}" for index in range(SHOWN_OUTPUT_LINES + 5))

    printed = _printed(
        {"type": "system", "subtype": "init", "session_id": "s-1"},
        {
            "type": "assistant",
            "message": {
                "content": [
                    {"type": "text", "text": "Let me look."},
                    {
                        "type": "tool_use",
                        "name": "Bash",
                        "input": {"command": "pacific agent-run secrets --json"},
                    },
                ]
            },
        },
        {
            "type": "user",
            "message": {
                "content": [
                    {
                        "type": "tool_result",
                        "content": [{"type": "text", "text": output}],
                    }
                ]
            },
        },
        tmp_path=tmp_path,
    )

    assert "Let me look." in printed
    assert "Bash(pacific agent-run secrets --json)" in printed
    assert f"line {SHOWN_OUTPUT_LINES - 1}" in printed
    assert f"line {SHOWN_OUTPUT_LINES}\n" not in printed
    assert "5 more lines" in printed
    assert (tmp_path / "session").read_text(encoding="utf-8") == "s-1"


def _call(call_id: str, command: str) -> dict:
    return {
        "type": "tool_use",
        "id": call_id,
        "name": "Bash",
        "input": {"command": command},
    }


def _result(call_id: str, text: str) -> dict:
    return {
        "type": "user",
        "message": {
            "content": [
                {"type": "tool_result", "tool_use_id": call_id, "content": text}
            ]
        },
    }


def test_the_printer_shows_each_output_under_its_own_command_when_run_at_once(
    tmp_path: Path,
) -> None:
    printed = _printed(
        {
            "type": "assistant",
            "message": {
                "content": [
                    _call("read", "pacific agent-run curl GET /v1/organizations/me"),
                    _call("write", "pacific agent-run curl POST /v1/demo/test-write"),
                    _call("stray", "pacific agent-run curl GET https://example.com"),
                ]
            },
        },
        _result("write", "needs_approval: held"),
        _result("read", "HTTP 200 OK"),
        {"type": "result", "subtype": "success", "is_error": False},
        tmp_path=tmp_path,
    )

    write = printed.index("test-write")
    held = printed.index("needs_approval: held")
    read = printed.index("organizations/me")
    ok = printed.index("HTTP 200 OK")
    assert write < held < read < ok
    # A command whose output never came is still shown, once the run ends.
    assert printed.count("example.com") == 1
    assert printed.index("example.com") > ok


def test_the_printer_draws_the_markdown_claude_code_writes(tmp_path: Path) -> None:
    text = (
        "## What happened\n"
        "**Did I see the key?** No: I named `httpbin_demo` only.\n"
        "```\nreply_withheld: withheld\n```\n"
        "- `pacific_api`: a list item long enough that it has to wrap onto a "
        "second line under its own text, and then some more words to be sure"
    )

    printed = _printed(
        {"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}},
        tmp_path=tmp_path,
    )

    assert "**" not in printed
    assert "`" not in printed
    assert "#" not in printed
    assert f"{BOLD}What{RESET} {BOLD}happened{RESET}" in printed
    assert f"{BOLD}Did{RESET}" in printed
    assert f"{CYAN}httpbin_demo{RESET}" in printed
    assert f"{CYAN}reply_withheld:{RESET}" in printed
    lines = printed.splitlines()
    item = next(index for index, line in enumerate(lines) if "pacific_api" in line)
    assert lines[item].startswith("  - ")
    # The item's second line hangs under its text, not under its dash.
    assert lines[item + 1].startswith("    ") and lines[item + 1][4] != " "
    assert all(len(_visible(line)) <= 100 for line in lines)


def _visible(line: str) -> str:
    return re.sub(r"\033\[[0-9;]*m", "", line)


def test_the_printer_keeps_the_last_approval_link_a_command_printed(
    tmp_path: Path,
) -> None:
    _printed(
        {
            "type": "user",
            "message": {
                "content": [
                    {
                        "type": "tool_result",
                        "is_error": True,
                        "content": f"needs_approval: held.\n\n  {LINK}\n",
                    }
                ]
            },
        },
        tmp_path=tmp_path,
    )

    assert (tmp_path / "link").read_text(encoding="utf-8") == LINK


def test_the_printer_opens_each_new_approval_link_once(tmp_path: Path) -> None:
    opened: list[str] = []
    printer = ClaudeStreamPrinter(
        io.StringIO(),
        session_file=None,
        link_file=tmp_path / "link",
        width=100,
        open_link=opened.append,
    )
    other = LINK.replace("tok_123", "tok_456")
    for link in (LINK, LINK, other):
        printer.event(
            json.dumps(
                {
                    "type": "user",
                    "message": {
                        "content": [
                            {"type": "tool_result", "content": f"held:\n  {link}\n"}
                        ]
                    },
                }
            )
        )

    assert opened == [LINK, other]
    assert (tmp_path / "link").read_text(encoding="utf-8") == other


def test_the_printer_shows_a_line_that_is_not_an_event_and_an_early_end(
    tmp_path: Path,
) -> None:
    printed = _printed(
        "Error: not signed in to Claude",
        {"type": "result", "subtype": "error_max_turns", "is_error": True},
        tmp_path=tmp_path,
    )

    assert "Error: not signed in to Claude" in printed
    assert "Claude Code ended early: error_max_turns" in printed


# --- The files ---------------------------------------------------------------


def test_the_policy_reads_freely_and_writes_only_after_approval() -> None:
    policy = _yaml("policies/support-bot-pacific-api.yaml")

    assert policy["kind"] == "PermissionPolicy"
    assert policy["metadata"]["name"] == "support-bot-pacific-api"
    assert policy["spec"]["mode"] == "allowlist"
    reads, writes = policy["spec"]["statements"]
    for statement in (reads, writes):
        assert statement["effect"] == "allow"
        assert statement["actions"] == ["secret:Use"]
        assert statement["resources"] == ["prn:secret:pacific_api"]
    assert reads["when"] == [
        {"attr": "context.destination.method", "op": "in", "value": ["GET"]},
        {
            "attr": "context.destination.path",
            "op": "in",
            "value": ["/public/v1/test-read", "/public/v1/documents"],
        },
    ]
    assert "require" not in reads
    assert writes["when"] == [
        {"attr": "context.destination.method", "op": "in", "value": ["POST"]},
        {
            "attr": "context.destination.path",
            "op": "in",
            "value": ["/public/v1/test-write"],
        },
    ]
    assert writes["require"] == {"step": "self_approval", "ttl_seconds": 900}


def test_the_httpbin_policy_allows_one_get_of_the_echo_and_nothing_else() -> None:
    policy = _yaml("policies/support-bot-httpbin.yaml")

    assert policy["kind"] == "PermissionPolicy"
    assert policy["metadata"]["name"] == "support-bot-httpbin"
    assert policy["spec"]["mode"] == "allowlist"
    [echo] = policy["spec"]["statements"]
    assert echo["effect"] == "allow"
    assert echo["actions"] == ["secret:Use"]
    assert echo["resources"] == ["prn:secret:httpbin_demo"]
    assert echo["when"] == [
        {"attr": "context.destination.method", "op": "in", "value": ["GET"]},
        {"attr": "context.destination.path", "op": "in", "value": ["/anything"]},
    ]
    assert "require" not in echo


def test_the_agent_is_one_only_its_admin_may_use() -> None:
    agent = _yaml("agents/support_bot.yaml")

    assert agent["kind"] == "Agent"
    assert agent["metadata"]["name"] == "support_bot"
    [statement] = agent["spec"]["trust"]["statements"]
    assert statement["principals"] == ["prn:user:{{ADMIN}}"]
    assert statement["actions"] == ["agent:Assume"]
    assert "require" not in statement


def test_the_readme_names_each_file_of_the_demo() -> None:
    readme = (HERE / "README.md").read_text(encoding="utf-8")

    for path in sorted(HERE.rglob("*")):
        if (
            path.is_file()
            and "__pycache__" not in path.parts
            and path.name != "README.md"
        ):
            assert path.relative_to(HERE).as_posix() in readme, path
