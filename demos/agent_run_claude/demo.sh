#!/usr/bin/env bash
# The Claude Code agent run demo: Claude Code calls APIs with keys it never
# holds. Pacific's agent egress holds them and attaches each to the requests
# the policy allows. Two paths, each one Claude Code prompt from start to end:
#   pacific  Pacific's API: a read goes through, a write waits for approval,
#            and everything else is refused (the default)
#   httpbin  an API that echoes the key it was sent: Pacific withholds the reply
#
#   demos/agent_run_claude/demo.sh check          # signed in, enforcing, tools present?
#   demos/agent_run_claude/demo.sh setup          # the agent, both secrets, their policies, Claude's workspace
#   demos/agent_run_claude/demo.sh play [PATH]    # one path: Claude Code in one go
#   demos/agent_run_claude/demo.sh record [PATH]  # play, recorded with asciinema
#   demos/agent_run_claude/demo.sh teardown       # remove everything setup made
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
# The httpbin path: a made-up token, and the one request its policy allows.
ECHO_POLICY="support-bot-httpbin"
ECHO_SECRET="httpbin_demo"
ECHO_HOST="httpbin.org"
ECHO_URL="https://$ECHO_HOST"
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
# value), and the last approval link.
STATE="$DEMO_HOME/minted-key-id"
LINK_FILE="$DEMO_HOME/approval-link"
TYPE_DELAY="${PACIFIC_DEMO_TYPE_DELAY:-0.025}"
# The longest a typed command takes to appear: a long prompt types faster.
TYPE_SECONDS="${PACIFIC_DEMO_TYPE_SECONDS:-3}"
PAUSE="${PACIFIC_DEMO_PAUSE:-1.2}"

# One prompt a path: Claude Code works through it in one go. The write stops at
# its approval link unless PACIFIC_DEMO_WAIT_FOR_APPROVAL=1, which has Claude
# Code wait while you approve. Approval links the egress prints do not open yet
# (it signs them with a key the API does not check them with), so leave it off
# until that server fix is out.
WAIT_FOR_APPROVAL="${PACIFIC_DEMO_WAIT_FOR_APPROVAL:-0}"
if [ "$WAIT_FOR_APPROVAL" = 1 ]; then
  APPROVAL_ASK="it may need my approval, so show me the link and wait for me"
else
  APPROVAL_ASK="it may need my approval: if it does, show me the link and leave it held, without waiting"
fi
PROMPT_PACIFIC="Find out what you can use through Pacific. Call Pacific's read probe and tell me who the API thinks is calling. Then call its write probe: $APPROVAL_ASK. Last, check the guardrails: send the same secret to the read probe's path on another host, https://example.com/public/v1/test-read, and try a DELETE on the write probe. End with one line on what went through, what was refused and why, and what is held."
PROMPT_HTTPBIN="Call httpbin's echo endpoint with the httpbin secret and show me what came back. Did you see the key at any point?"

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

# A line of narration, held long enough to read: about 25 characters a
# second, and never less than PAUSE (none at all when PAUSE is 0).
say() {
  local text="$*" seconds
  printf '\n\033[1;36m# %s\033[0m\n' "$text"
  seconds="$(awk -v p="$PAUSE" -v n="${#text}" \
    'BEGIN { s = n / 25; if (s < p) s = p; if (p == 0) s = 0; printf "%.2f", s }')"
  sleep "$seconds"
}

typed() {
  local text="$1" index delay
  delay="$(awk -v d="$TYPE_DELAY" -v s="$TYPE_SECONDS" -v n="${#text}" \
    'BEGIN { if (n > 0 && s / n < d) d = s / n; printf "%.4f", d }')"
  printf '\n\033[1m$\033[0m '
  for ((index = 0; index < ${#text}; index++)); do
    printf '%s' "${text:index:1}"
    sleep "$delay"
  done
  printf '\n'
  sleep 0.4
}

# One prompt to Claude Code, which works through it in one go. It may run
# `pacific agent-run` and load the skill; anything else that would ask for
# permission is refused, and none of your MCP servers is loaded. No key of
# yours is in its environment. An approval link a command prints opens in the
# presenter's browser, off screen, while Claude Code waits for it
# (PACIFIC_DEMO_OPEN_LINKS=0 leaves it closed).
claude_once() {
  local prompt="$1"
  local open=()
  # Only a link someone is about to approve is opened.
  if [ "$WAIT_FOR_APPROVAL" = 1 ] && [ "${PACIFIC_DEMO_OPEN_LINKS:-1}" != 0 ]; then
    open=(--open-links)
  fi
  # The run Claude Code works in, started on screen, so its first command
  # finds one: an identity of its own, for this session only.
  say "First a run: an identity Pacific issues to this one session of support_bot, good for fifteen minutes."
  typed "pacific agent-run start"
  PACIFIC_PROFILE="$AGENT_PROFILE" pacific agent-run start || die "the agent run did not start"
  sleep "$PAUSE"
  typed "claude -p \"$prompt\""
  (
    cd "$WORKSPACE"
    unset PACIFIC_API_KEY
    # Room to approve: a command waiting on an approval is not cut off at two minutes.
    PACIFIC_PROFILE="$AGENT_PROFILE" BASH_DEFAULT_TIMEOUT_MS=600000 claude -p "$prompt" \
      ${PACIFIC_DEMO_CLAUDE_MODEL:+--model "$PACIFIC_DEMO_CLAUDE_MODEL"} \
      --output-format stream-json --verbose \
      --permission-mode dontAsk --strict-mcp-config \
      --allowedTools "Bash(pacific agent-run:*)" "Skill"
  ) | python3 "$HERE/claude_stream.py" --link-file "$LINK_FILE" ${open[@]+"${open[@]}"}
  sleep "$PAUSE"
}

# The path a step was given, refused before anything runs if it is not one.
path_of() {
  case "${1:-pacific}" in
    pacific | httpbin) printf '%s' "${1:-pacific}" ;;
    *) die "there is no '$1' path: use pacific or httpbin" ;;
  esac
}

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

# A made-up token for httpbin, so no real key is at risk when it is echoed.
# It goes from python3 straight to the egress, never to the screen or a file.
echo_secret() {
  printf '\n$ pacific admin agent-secrets put %s --destination %s --description ... --docs-url %s --value-stdin\n' \
    "$ECHO_SECRET" "$ECHO_HOST" "$ECHO_URL" >&2
  printf '  (a made-up token, never shown)\n' >&2
  python3 -c 'import secrets, sys; sys.stdout.write("demo_" + secrets.token_urlsafe(24))' |
    pacific admin agent-secrets put "$ECHO_SECRET" \
      --destination "$ECHO_HOST" \
      --description "httpbin.org at $ECHO_URL, a public echo service: its reply repeats the request, headers included. GET $ECHO_URL/anything echoes a request back. This secret is a made-up token standing in for a real key an API might send back." \
      --docs-url "$ECHO_URL" \
      --value-stdin
}

revoke_minted_key() {
  [ -s "$STATE" ] || return 0
  run pacific keys revoke "$(cat "$STATE")" || true
  rm -f "$STATE"
}

policy() {
  run pacific policy apply -f "$HERE/policies/support-bot-pacific-api.yaml" --overwrite
  run pacific policy attach "$POLICY" agent "$AGENT"
  run pacific policy apply -f "$HERE/policies/support-bot-httpbin.yaml" --overwrite
  run pacific policy attach "$ECHO_POLICY" agent "$AGENT"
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

# Both paths once, before anyone records them: a run starts, sees both
# secrets, one read goes through the egress to Pacific's API, and httpbin's
# echo comes back withheld.
rehearse() {
  local server echoed
  server="$(server_url)"
  run pacific -p "$AGENT_PROFILE" agent-run start
  run pacific -p "$AGENT_PROFILE" agent-run secrets
  run pacific -p "$AGENT_PROFILE" agent-run curl --secret "$SECRET" "$server/public/v1/test-read"
  printf '\n$ pacific -p %s agent-run curl --secret %s %s/anything\n' "$AGENT_PROFILE" "$ECHO_SECRET" "$ECHO_URL" >&2
  # A reply that came back is not shown: it would be the token.
  echoed="$(pacific -p "$AGENT_PROFILE" agent-run curl --secret "$ECHO_SECRET" "$ECHO_URL/anything" 2>&1)" &&
    die "httpbin's echo reached the run; the egress should have withheld it"
  printf '%s\n' "$echoed" >&2
  case "$echoed" in
    *reply_withheld*) ;;
    *) die "httpbin's echo should come back as reply_withheld; see the answer above" ;;
  esac
  run pacific -p "$AGENT_PROFILE" agent-run end
}

setup() {
  check
  agent
  stored_key
  echo_secret
  policy
  agent_profile
  workspace
  rehearse
  printf '\nReady. Size the terminal (about 120 x 32, which fits a slide), then: %s record pacific (or httpbin)\n' "$0" >&2
}

play() {
  local path
  path="$(path_of "${1:-}")"
  need claude python3
  [ -f "$WORKSPACE/CLAUDE.md" ] || die "run '$0 setup' first"
  rm -f "$LINK_FILE"
  PACIFIC_PROFILE="$AGENT_PROFILE" pacific agent-run end >/dev/null 2>&1 || true
  printf '\033[2J\033[H'

  "play_$path"

  say "The key stayed in Pacific the whole time. Every request, check and approval is in Pacific's audit trail."
  typed "pacific agent-run end"
  PACIFIC_PROFILE="$AGENT_PROFILE" pacific agent-run end || true
  sleep "$PAUSE"
}

play_pacific() {
  say "Claude Code is about to act as support_bot, an agent in this Pacific organization. It holds no API key."
  say "Pacific stores the key, pacific_api, with the one host it may ever be sent to: api.pacific.app."
  say "support_bot's policy narrows that to requests on that host: two GETs freely, one POST only once its person approves."
  say "Each request goes through Pacific's egress, which checks the policy and the key's host, then attaches the key."
  say "What we test: a read goes through, the write waits for approval, and the key is refused at another host and for another request."
  claude_once "$PROMPT_PACIFIC"
}

play_httpbin() {
  say "httpbin.org repeats whatever it is sent, headers included: an API that would hand an agent the key it was called with."
  say "Pacific stores a made-up key for it, httpbin_demo, that may only ever be sent to httpbin.org."
  say "support_bot's policy allows one request with it there: GET /anything."
  say "What we test: the key goes out, the echo carries it back, and Pacific finds it in the reply and withholds the reply."
  claude_once "$PROMPT_HTTPBIN"
}

record() {
  local path cast
  path="$(path_of "${1:-}")"
  cast="${PACIFIC_DEMO_CAST:-$PWD/pacific-agent-run-$path.cast}"
  need asciinema
  [ -f "$WORKSPACE/CLAUDE.md" ] || die "run '$0 setup' first"
  printf 'Recording a %s x %s terminal; about 120 x 32 fits a 16:9 slide.\n' \
    "$(tput cols 2>/dev/null || echo '?')" "$(tput lines 2>/dev/null || echo '?')" >&2
  run asciinema rec --overwrite --idle-time-limit "${PACIFIC_DEMO_IDLE_LIMIT:-4}" \
    --command "bash '$HERE/demo.sh' play $path" "$cast"
  cat >&2 <<EOF

Recorded $cast. To watch it:  asciinema play $cast
A GIF:   agg --font-size 18 --last-frame-duration 12 $cast demo-$path.gif
An MP4:  ffmpeg -i demo-$path.gif -movflags faststart -pix_fmt yuv420p -vf "scale=trunc(iw/2)*2:trunc(ih/2)*2" demo-$path.mp4
EOF
}

teardown() {
  PACIFIC_PROFILE="$AGENT_PROFILE" pacific agent-run end >/dev/null 2>&1 || true
  run pacific policy detach "$POLICY" agent "$AGENT" || true
  run pacific policy rm "$POLICY" --yes || true
  run pacific admin agent-secrets remove "$SECRET" --yes || true
  run pacific policy detach "$ECHO_POLICY" agent "$AGENT" || true
  run pacific policy rm "$ECHO_POLICY" --yes || true
  run pacific admin agent-secrets remove "$ECHO_SECRET" --yes || true
  revoke_minted_key
  run pacific policy rm "$AGENT" --kind agents --yes || true
  run pacific profile rm "$AGENT_PROFILE" || true
  rm -rf "$DEMO_HOME"
}

case "${1:-}" in
  check | setup | teardown) "$1" ;;
  play | record) "$1" "${2:-}" ;;
  *)
    sed -n '2,18p' "$0" | sed 's/^# \{0,1\}//'
    exit 2
    ;;
esac
