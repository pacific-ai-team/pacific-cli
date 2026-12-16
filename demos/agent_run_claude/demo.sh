#!/usr/bin/env bash
# The Claude Code agent run demo: Claude Code calls Pacific's API with a key it
# never holds. Pacific's agent egress holds the key and attaches it to each
# request the policy allows.
#
#   demos/agent_run_claude/demo.sh check     # signed in, enforcing, tools present?
#   demos/agent_run_claude/demo.sh setup     # the agent, the stored key, the policy, Claude's workspace
#   demos/agent_run_claude/demo.sh play      # the demo itself: Claude Code, start to finish
#   demos/agent_run_claude/demo.sh record    # play, recorded with asciinema
#   demos/agent_run_claude/demo.sh teardown  # remove everything setup made
#
# setup and teardown run as `pacific` would, as an admin: as $PACIFIC_PROFILE,
# else the current profile. play runs Claude Code as the agent, on a profile
# of its own (support-bot). No key's value is ever printed.
# Plain bash 3.2, as macOS ships it.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
AGENT="support_bot"
POLICY="support-bot-pacific-api"
SECRET="pacific_api"
KEY_NAME="support_bot demo: the key the egress holds as $SECRET"
KEY_SCOPES="documents:read documents:write"
DOCS_URL="https://docs.pacific.app"
AGENT_PROFILE="${PACIFIC_DEMO_AGENT_PROFILE:-support-bot}"
SCRATCH="${TMPDIR:-/tmp}"
DEMO_HOME="${PACIFIC_DEMO_HOME:-${SCRATCH%/}/pacific-agent-run-demo}"
# Claude Code's working directory: outside any repository, so no other
# project's CLAUDE.md is read. What it needs is put there by setup.
WORKSPACE="$DEMO_HOME/workspace"
# Beside the workspace, not in it: the id of the key setup minted (never its
# value), Claude's session, and the last approval link.
STATE="$DEMO_HOME/minted-key-id"
SESSION_FILE="$DEMO_HOME/claude-session"
LINK_FILE="$DEMO_HOME/approval-link"
CAST="${PACIFIC_DEMO_CAST:-$PWD/pacific-agent-run-demo.cast}"
TYPE_DELAY="${PACIFIC_DEMO_TYPE_DELAY:-0.025}"
PAUSE="${PACIFIC_DEMO_PAUSE:-1.2}"

PROMPT_DISCOVER="What can you use through Pacific? Then call Pacific's read probe and tell me who the API thinks is calling."
PROMPT_WRITE="Now call the write probe."
PROMPT_APPROVED="I approved it. Send it again."
PROMPT_LIMITS="Last, check the guardrails: try the same secret against https://example.com/ and try a DELETE on the write probe. Tell me what happened."

die() {
  printf 'demo.sh: %s\n' "$*" >&2
  exit 1
}

run() {
  printf '\n$ %s\n' "$*" >&2
  "$@"
}

need() {
  local tool
  for tool in "$@"; do
    command -v "$tool" >/dev/null 2>&1 || die "$tool is not installed (the README lists what the demo needs)"
  done
}

# One value from the JSON on stdin, by its key, printed with no newline.
json_field() {
  python3 -c 'import json, sys; sys.stdout.write(str(json.load(sys.stdin)[sys.argv[1]]))' "$1"
}

# The admin profile's server and egress, as `pacific profile show` says them.
profile_line() {
  pacific profile show | awk -v key="$1:" '$1 == key { print $2 }'
}

admin_id() {
  local id
  id="$(pacific whoami | awk '$1 == "user:" { print $2 }')"
  [ -n "$id" ] || die "could not read your user id from 'pacific whoami'; sign in with 'pacific login' and try again"
  printf '%s' "$id"
}

server_url() {
  local server
  server="$(profile_line server)"
  [ -n "$server" ] || die "could not read the server from 'pacific profile show'"
  printf '%s' "${server%/}"
}

egress_url() {
  local egress
  egress="${PACIFIC_DEMO_EGRESS_URL:-$(profile_line egress)}"
  if [ -z "$egress" ]; then
    case "$(server_url)" in
      https://api.pacific.app) egress="https://agent-egress.pacific.app" ;;
      http://localhost:5001) egress="http://localhost:5003" ;;
      *) die "set PACIFIC_DEMO_EGRESS_URL to this server's agent egress" ;;
    esac
  fi
  printf '%s' "${egress%/}"
}

# The address a stored secret lists for a URL: its host, and its port unless
# it is https on 443.
authority_of() {
  local rest="${1#*://}"
  rest="${rest%%/*}"
  case "$1" in
    https://*) rest="${rest%:443}" ;;
  esac
  printf '%s' "$rest"
}

# --- On screen ---------------------------------------------------------------

say() {
  printf '\n\033[1;36m# %s\033[0m\n' "$*"
  sleep "$PAUSE"
}

typed() {
  local text="$1" index
  printf '\n\033[1m$\033[0m '
  for ((index = 0; index < ${#text}; index++)); do
    printf '%s' "${text:index:1}"
    sleep "$TYPE_DELAY"
  done
  printf '\n'
  sleep 0.4
}

# One prompt to Claude Code, in the demo's one conversation. It may run
# `pacific agent-run` and load the skill; anything else that would ask for
# permission is refused, and none of your MCP servers is loaded. No key of
# yours is in its environment.
claude_turn() {
  local prompt="$1"
  local resume=()
  typed "claude -p \"$prompt\""
  if [ -s "$SESSION_FILE" ]; then
    resume=(--resume "$(cat "$SESSION_FILE")")
  fi
  (
    cd "$WORKSPACE"
    unset PACIFIC_API_KEY
    PACIFIC_PROFILE="$AGENT_PROFILE" claude -p "$prompt" \
      ${resume[@]+"${resume[@]}"} \
      ${PACIFIC_DEMO_CLAUDE_MODEL:+--model "$PACIFIC_DEMO_CLAUDE_MODEL"} \
      --output-format stream-json --verbose \
      --permission-mode dontAsk --strict-mcp-config \
      --allowedTools "Bash(pacific agent-run:*)" "Skill"
  ) | python3 "$HERE/claude_stream.py" --session-file "$SESSION_FILE" --link-file "$LINK_FILE"
  sleep "$PAUSE"
}

# The presenter's browser, off screen. PACIFIC_DEMO_OPEN_LINKS=0 leaves it closed.
open_link() {
  [ -s "$LINK_FILE" ] && [ "${PACIFIC_DEMO_OPEN_LINKS:-1}" != 0 ] || return 0
  if command -v open >/dev/null 2>&1; then
    open "$(cat "$LINK_FILE")" >/dev/null 2>&1 || true
  elif command -v xdg-open >/dev/null 2>&1; then
    xdg-open "$(cat "$LINK_FILE")" >/dev/null 2>&1 || true
  fi
}

# --- Steps -------------------------------------------------------------------

check() {
  need pacific claude python3
  run pacific profile show
  run pacific whoami
  # Each answer is read whole before it is searched: grep -q stopping early
  # would cut the pipe, and pipefail would take that for a failure.
  local enforcement help
  enforcement="$(pacific policy enforcement)"
  printf '%s\n' "$enforcement"
  case "$enforcement" in
    *"tool calls: enforced"*) ;;
    *) die "your organization does not enforce its policies for tool calls, so no secret is used (not_enforcing); use an organization made for the demo" ;;
  esac
  help="$(pacific agent-run --help)"
  case "$help" in
    *" secrets "*) ;;
    *) die "this pacific is too old for the demo: it has no 'agent-run secrets'; install the latest release" ;;
  esac
}

agent() {
  local admin scratch
  admin="$(admin_id)"
  scratch="$(mktemp -d)"
  sed "s/{{ADMIN}}/$admin/g" "$HERE/agents/support_bot.yaml" >"$scratch/support_bot.yaml"
  printf '\n# agents/support_bot.yaml, with {{ADMIN}} = %s\n' "$admin" >&2
  run pacific policy apply -f "$scratch/support_bot.yaml" --overwrite --accept-mcp-terms
  rm -rf "$scratch"
}

# A key of the admin's own, minted here and handed straight to the egress:
# its value goes from one command's output to the next one's input, and never
# to the screen, a file or this script's variables after this function.
stored_key() {
  local server created key_id
  server="$(server_url)"
  revoke_minted_key
  local scope_flags=()
  local scope
  for scope in $KEY_SCOPES; do
    scope_flags+=(-s "$scope")
  done
  printf '\n$ pacific keys create %s --name "%s" --expires 7d --json\n' "${scope_flags[*]}" "$KEY_NAME" >&2
  printf '  (its value goes straight to the next command, never to the screen)\n' >&2
  created="$(pacific keys create "${scope_flags[@]}" --name "$KEY_NAME" --expires 7d --json)"
  key_id="$(printf '%s' "$created" | json_field key_id)"
  mkdir -p "$DEMO_HOME"
  printf '%s\n' "$key_id" >"$STATE"
  printf '\n$ pacific admin agent-secrets put %s --destination %s --description ... --docs-url %s --value-stdin\n' \
    "$SECRET" "$(authority_of "$server")" "$DOCS_URL" >&2
  printf '%s' "$created" | json_field token |
    pacific admin agent-secrets put "$SECRET" \
      --destination "$(authority_of "$server")" \
      --description "Pacific's public API at $server, as the person who owns this key. Read probe: GET $server/public/v1/test-read answers who the key is and what it may do. Write probe: POST $server/public/v1/test-write, no body, answers the same for a write and changes nothing." \
      --docs-url "$DOCS_URL" \
      --value-stdin
  created=""
}

revoke_minted_key() {
  [ -s "$STATE" ] || return 0
  run pacific keys revoke "$(cat "$STATE")" || true
  rm -f "$STATE"
}

policy() {
  run pacific policy apply -f "$HERE/policies/support-bot-pacific-api.yaml" --overwrite
  run pacific policy attach "$POLICY" agent "$AGENT"
}

agent_profile() {
  local shown
  run pacific profile add "$AGENT_PROFILE" --base-url "$(server_url)" --egress-url "$(egress_url)"
  shown="$(pacific -p "$AGENT_PROFILE" profile show)"
  if [ -z "${PACIFIC_DEMO_NEW_AGENT_KEY:-}" ] &&
    printf '%s\n' "$shown" | awk '$0 == "credential: API key" { found = 1 } END { exit !found }'; then
    printf '\nThe %s profile already holds an agent key; set PACIFIC_DEMO_NEW_AGENT_KEY=1 to replace it.\n' "$AGENT_PROFILE" >&2
    return 0
  fi
  cat >&2 <<EOF

Now $AGENT's own key. The CLI cannot mint an agent's key, so make it in the
Pacific console: open Agents, then $AGENT, then create a key with yourself as
its owner. Paste it at the prompt below; it is not shown.
EOF
  run pacific -p "$AGENT_PROFILE" auth set-key
}

# Who the agent is and how the demo is presented, plus the skill. What it may
# call and how comes from Pacific at run time: the stored secret's description
# and the requests its policy allows (`pacific agent-run secrets`).
workspace() {
  rm -rf "$WORKSPACE"
  mkdir -p "$WORKSPACE"
  cp "$HERE/workspace/CLAUDE.md" "$WORKSPACE/CLAUDE.md"
  run pacific agent-run skill --install "$WORKSPACE"
}

# The whole path once, before anyone records it: a run starts, sees the
# secret, and one read goes through the egress to the API.
rehearse() {
  local server
  server="$(server_url)"
  run pacific -p "$AGENT_PROFILE" agent-run start
  run pacific -p "$AGENT_PROFILE" agent-run secrets
  run pacific -p "$AGENT_PROFILE" agent-run curl --secret "$SECRET" "$server/public/v1/test-read"
  run pacific -p "$AGENT_PROFILE" agent-run end
}

setup() {
  check
  agent
  stored_key
  policy
  agent_profile
  workspace
  rehearse
  printf '\nReady. Size the terminal (about 110 x 32), then: %s record\n' "$0" >&2
}

play() {
  need claude python3
  [ -f "$WORKSPACE/CLAUDE.md" ] || die "run '$0 setup' first"
  rm -f "$SESSION_FILE" "$LINK_FILE"
  PACIFIC_PROFILE="$AGENT_PROFILE" pacific agent-run end >/dev/null 2>&1 || true
  printf '\033[2J\033[H'

  say "Claude Code is about to call Pacific's API as the agent support_bot."
  say "It holds no API key. Pacific holds one, pacific_api, and attaches it to each request support_bot's policy allows."
  claude_turn "$PROMPT_DISCOVER"

  say "Reads go straight through. A write waits for the person who answers for support_bot."
  claude_turn "$PROMPT_WRITE"

  if [ -s "$LINK_FILE" ]; then
    open_link
    say "That person approves it, signed in to Pacific."
  fi
  printf '\033[2m(approve at the link, then press Enter)\033[0m' >&2
  read -rs _ || true
  printf '\r\033[K' >&2
  claude_turn "$PROMPT_APPROVED"

  say "And everything the policy does not allow is refused, whoever asks."
  claude_turn "$PROMPT_LIMITS"

  say "The key never left Pacific. Every request, check and approval is in its audit trail."
  typed "pacific agent-run end"
  PACIFIC_PROFILE="$AGENT_PROFILE" pacific agent-run end || true
  sleep "$PAUSE"
}

record() {
  need asciinema
  [ -f "$WORKSPACE/CLAUDE.md" ] || die "run '$0 setup' first"
  run asciinema rec --overwrite --idle-time-limit "${PACIFIC_DEMO_IDLE_LIMIT:-2}" \
    --command "bash '$HERE/demo.sh' play" "$CAST"
  cat >&2 <<EOF

Recorded $CAST. To watch it:  asciinema play $CAST
A GIF:   agg $CAST demo.gif
An MP4:  ffmpeg -i demo.gif -movflags faststart -pix_fmt yuv420p -vf "scale=trunc(iw/2)*2:trunc(ih/2)*2" demo.mp4
EOF
}

teardown() {
  PACIFIC_PROFILE="$AGENT_PROFILE" pacific agent-run end >/dev/null 2>&1 || true
  run pacific policy detach "$POLICY" agent "$AGENT" || true
  run pacific policy rm "$POLICY" --yes || true
  run pacific admin agent-secrets remove "$SECRET" --yes || true
  revoke_minted_key
  run pacific policy rm "$AGENT" --kind agents --yes || true
  run pacific profile rm "$AGENT_PROFILE" || true
  rm -rf "$DEMO_HOME"
}

case "${1:-}" in
  check | setup | play | record | teardown) "$1" ;;
  *)
    sed -n '2,15p' "$0" | sed 's/^# \{0,1\}//'
    exit 2
    ;;
esac
