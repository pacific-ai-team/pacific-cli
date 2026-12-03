#!/usr/bin/env bash
# The agent access demo's shared steps. Every path uses these to set up and to
# edit the policy; only how the questions get asked differs.
#
#   demos/agent_access/demo.sh check       # signed in to the API and to MCP?
#   demos/agent_access/demo.sh generate    # rebuild the 8 PDFs (already in the repo)
#   demos/agent_access/demo.sh setup       # upload them, then run `agent`
#   demos/agent_access/demo.sh agent       # create demo_reader and demo-access, attach it
#   demos/agent_access/demo.sh list        # the documents you can read, with their labels
#   demos/agent_access/demo.sh restrict    # edit demo-access: general documents only
#   demos/agent_access/demo.sh unrestrict  # edit it back: both categories
#   demos/agent_access/demo.sh teardown    # remove the policy and the agent (the PDFs stay)
#
# It runs as `pacific` would: as $PACIFIC_PROFILE, else the current profile.
# Every command it runs is printed first, so this file doubles as the recipe.
# Plain bash 3.2, as macOS ships it.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CORPUS="$HERE/corpus"
AGENTS="$HERE/agents"
POLICIES="$HERE/policies"
AGENT="demo_reader"
POLICY="demo-access"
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

# Apply a policy-API file as written, or, when it holds {{ADMIN}}, with that
# replaced by your user id. --overwrite writes on top of the object's latest
# version, or creates it, so every edit shows in its version history.
apply() {
  local file="$1" shown="${1#"$HERE"/}" scratch answer
  shift
  scratch="$(mktemp -d)"
  if grep -q '{{ADMIN}}' "$file"; then
    local admin
    admin="$(admin_id)"
    sed "s/{{ADMIN}}/$admin/g" "$file" >"$scratch/$(basename "$file")"
    printf '\n# %s, with {{ADMIN}} = %s\n' "$shown" "$admin" >&2
  else
    cp "$file" "$scratch/$(basename "$file")"
    printf '\n# %s\n' "$shown" >&2
  fi
  answer="$(run pacific policy apply -f "$scratch/$(basename "$file")" --overwrite "$@")"
  rm -rf "$scratch"
  printf '%s\n' "$answer"
  if printf '%s' "$answer" | grep -q '"document_statements_enforced": false'; then
    echo >&2
    echo "WARNING: your organization's documents mode is not 'enforce', so" >&2
    echo "document rules do not change what the agent finds yet. Pacific staff set" >&2
    echo "it per organization; use an organization made for the demo." >&2
  fi
}

check() {
  run pacific profile show
  run pacific auth status
  run pacific agents list
}

generate() {
  run uv run "$CORPUS/make_pdfs.py"
}

setup() {
  run pacific documents upload \
    "$CORPUS/office-relocation.pdf" \
    "$CORPUS/holiday-calendar.pdf" \
    "$CORPUS/tern-sensor-faq.pdf" \
    "$CORPUS/travel-policy.pdf" \
    -l "$LABEL" -l general --skip-existing --wait
  run pacific documents upload \
    "$CORPUS/board-minutes.pdf" \
    "$CORPUS/executive-compensation.pdf" \
    "$CORPUS/acquisition-plan.pdf" \
    "$CORPUS/workforce-plan.pdf" \
    -l "$LABEL" -l restricted --skip-existing --wait
  agent
}

# The agent and its policy, for documents uploaded some other way (one at a
# time, say, in an organization too large for --skip-existing to list).
agent() {
  # Creating an agent accepts the Pacific MCP terms; later versions ignore it.
  apply "$AGENTS/agent.yaml" --accept-mcp-terms
  apply "$POLICIES/demo-access.yaml"
  run pacific policy attach "$POLICY" agent "$AGENT"
  echo >&2
  echo "Next: search as the agent (it asks you to approve it once):" >&2
  echo "  pacific search \"Larkspur Yard\" --as-agent $AGENT --json" >&2
}

list() {
  run pacific documents list --all
}

restrict() {
  apply "$POLICIES/demo-access.general-only.yaml"
}

unrestrict() {
  apply "$POLICIES/demo-access.yaml"
}

teardown() {
  run pacific policy detach "$POLICY" agent "$AGENT"
  run pacific policy delete "$POLICY" --yes
  run pacific policy delete "$AGENT" --kind agents --yes
  echo "The PDFs stay: the public API deletes no documents. A rerun of setup skips them." >&2
}

case "${1:-}" in
  check | generate | setup | agent | list | restrict | unrestrict | teardown) "$1" ;;
  *)
    sed -n '2,14p' "$0" | sed 's/^# \{0,1\}//'
    exit 2
    ;;
esac
