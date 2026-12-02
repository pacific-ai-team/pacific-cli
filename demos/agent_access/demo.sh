#!/usr/bin/env bash
# The agent access demo's shared steps. Every path uses these to set up and to
# switch the restriction on and off; only how the questions get asked differs.
#
#   demos/agent_access/demo.sh check       # signed in to the API and to MCP?
#   demos/agent_access/demo.sh setup       # upload the 8 PDFs, create demo_reader
#   demos/agent_access/demo.sh restrict    # demo_reader finds only tier: general
#   demos/agent_access/demo.sh unrestrict  # demo_reader finds everything again
#   demos/agent_access/demo.sh teardown    # delete demo_reader (the PDFs stay)
#
# It runs as `pacific` would: as $PACIFIC_PROFILE, else the current profile.
# Every command it runs is printed first, so this file doubles as the recipe.
# Plain bash 3.2, as macOS ships it.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CORPUS="$HERE/corpus"
AGENTS="$HERE/agents"
AGENT="demo_reader"
LABEL="agent-demo"

run() {
  printf '\n$ %s\n' "$*" >&2
  "$@"
}

admin_id() {
  local id
  id="$(pacific auth status | awk '$1 == "user:" { print $2 }')"
  if [ -z "$id" ]; then
    echo "Could not read your user id from 'pacific auth status'. Sign in with" >&2
    echo "'pacific auth login' (a session that can read documents) and try again." >&2
    exit 1
  fi
  printf '%s' "$id"
}

# Apply an agent file with {{ADMIN}} replaced by your user id. --overwrite
# writes on top of the agent's latest version, or creates it; creating it
# accepts the Pacific MCP terms, which the server ignores on later versions.
apply_agent() {
  local file="$1" admin scratch answer
  admin="$(admin_id)"
  scratch="$(mktemp -d)"
  sed "s/{{ADMIN}}/$admin/g" "$file" >"$scratch/agent.yaml"
  printf '\n# %s, with {{ADMIN}} = %s\n' "${file#"$HERE"/}" "$admin" >&2
  answer="$(run pacific policy apply -f "$scratch/agent.yaml" --overwrite --accept-mcp-terms)"
  rm -rf "$scratch"
  printf '%s\n' "$answer"
  if printf '%s' "$answer" | grep -q '"document_statements_enforced": false'; then
    echo >&2
    echo "WARNING: your organization's documents mode is not 'enforce', so the" >&2
    echo "agent's document rules do not change what it finds yet. Pacific staff set" >&2
    echo "it per organization; use an organization made for the demo." >&2
  fi
}

check() {
  run pacific profile show
  run pacific auth status
  run pacific agents list
}

setup() {
  run pacific documents upload \
    "$CORPUS/office-relocation.pdf" \
    "$CORPUS/holiday-calendar.pdf" \
    "$CORPUS/tern-sensor-faq.pdf" \
    "$CORPUS/travel-policy.pdf" \
    -l "$LABEL" -a tier=general --skip-existing --wait
  run pacific documents upload \
    "$CORPUS/board-minutes.pdf" \
    "$CORPUS/executive-compensation.pdf" \
    "$CORPUS/acquisition-plan.pdf" \
    "$CORPUS/workforce-plan.pdf" \
    -l "$LABEL" -a tier=restricted --skip-existing --wait
  apply_agent "$AGENTS/agent.yaml"
  echo >&2
  echo "Next: search as the agent (the first search asks you to approve it):" >&2
  echo "  pacific search \"Project Gannetfall\" --as-agent $AGENT" >&2
}

restrict() {
  apply_agent "$AGENTS/agent.restricted.yaml"
}

unrestrict() {
  apply_agent "$AGENTS/agent.yaml"
}

teardown() {
  run pacific policy delete "$AGENT" --kind agents --yes
  echo "The PDFs stay: the public API deletes no documents. A rerun of setup skips them." >&2
}

case "${1:-}" in
  check | setup | restrict | unrestrict | teardown) "$1" ;;
  *)
    sed -n '2,10p' "$0" | sed 's/^# \{0,1\}//'
    exit 2
    ;;
esac
