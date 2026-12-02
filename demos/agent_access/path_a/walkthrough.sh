#!/usr/bin/env bash
# Path A: the agent access demo with the pacific CLI alone, narrated.
#
#   demos/agent_access/path_a/walkthrough.sh              # pauses before each step
#   demos/agent_access/path_a/walkthrough.sh --no-pause   # straight through
#
# Uploads the demo PDFs, creates demo_reader, and searches for each PDF's fact
# as you and as the agent; restricts the agent to `tier: general`; searches
# again, and prints a before/after table. It exits non-zero unless the agent
# found all 8 before, 4 of 4 general and 0 of 4 restricted after, and you
# still find all 8, so a --no-pause run doubles as a check of a deployment.
# Runs as `pacific` would ($PACIFIC_PROFILE, else the current profile). Plain
# bash 3.2, as macOS ships; python3 reads the CLI's JSON.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEMO="$HERE/../demo.sh"
AGENT="demo_reader"
PAUSE=1

usage() {
  sed -n '2,13p' "$0" | sed 's/^# \{0,1\}//'
}

for arg in "$@"; do
  case "$arg" in
    --no-pause) PAUSE=0 ;;
    -h | --help)
      usage
      exit 0
      ;;
    *)
      usage >&2
      exit 2
      ;;
  esac
done

# tier|file|probe, one per document, as corpus/manifest.yaml lists them;
# walkthrough_test.py holds these lines to the manifest.
TIERS=()
FILES=()
PROBES=()
while IFS='|' read -r tier file probe; do
  TIERS+=("$tier")
  FILES+=("$file")
  PROBES+=("$probe")
done <<'EOF'
general|office-relocation.pdf|headquarters relocation new office
general|holiday-calendar.pdf|floating holiday leave code
general|tern-sensor-faq.pdf|Tern sensor battery life
general|travel-policy.pdf|hotel nightly cap travel policy
restricted|board-minutes.pdf|board approved capital budget Gannetfall
restricted|executive-compensation.pdf|chief executive target bonus
restricted|acquisition-plan.pdf|acquisition target Project Kestrel
restricted|workforce-plan.pdf|workforce reduction roles
EOF
COUNT=${#FILES[@]}

step() {
  printf '\n== %s ==\n' "$1"
  shift
  for line in "$@"; do
    printf '%s\n' "$line"
  done
  if [ "$PAUSE" = 1 ]; then
    printf '\n[press Enter to continue] '
    read -r _ || true
  fi
}

# Search for document $1's probe, as the agent when $2 is "agent"; prints
# "found" when that document's own file came back. Any failed search stops
# the walkthrough: what failed is above, in pacific's own words.
probe() {
  local i="$1" who="$2" answer
  local command=(pacific search "${PROBES[$i]}" --json)
  if [ "$who" = agent ]; then
    command=(pacific search "${PROBES[$i]}" --as-agent "$AGENT" --json)
  fi
  printf '$ %s\n' "${command[*]}" >&2
  if ! answer="$("${command[@]}")"; then
    printf '\nThe search above failed, so the walkthrough stops here.\n' >&2
    exit 1
  fi
  printf '%s' "$answer" | python3 -c '
import json, sys
files = json.load(sys.stdin)["files"]
print("found" if sys.argv[1] in files else "not found")
' "${FILES[$i]}"
}

# Run every probe as $1 (you or agent) into the array named $2.
probes() {
  local who="$1" into="$2" i result
  for ((i = 0; i < COUNT; i++)); do
    result="$(probe "$i" "$who")"
    printf '  %-28s %-10s %s\n' "${FILES[$i]}" "${TIERS[$i]}" "$result"
    eval "$into[$i]=\"\$result\""
  done
}

count() { # count NAME TIER: how many documents of TIER array NAME found
  local name="$1" tier="$2" i found=0 value
  for ((i = 0; i < COUNT; i++)); do
    eval "value=\"\${$name[$i]}\""
    if [ "${TIERS[$i]}" = "$tier" ] && [ "$value" = found ]; then
      found=$((found + 1))
    fi
  done
  printf '%s' "$found"
}

tier_total() {
  local tier="$1" i total=0
  for ((i = 0; i < COUNT; i++)); do
    if [ "${TIERS[$i]}" = "$tier" ]; then
      total=$((total + 1))
    fi
  done
  printf '%s' "$total"
}

step "1. Check you are signed in" \
  "Lists your profile, who the API says you are, and the agents you can act as" \
  "(through the MCP sign-in)." \
  "$ demos/agent_access/demo.sh check"
"$DEMO" check

step "2. Upload the PDFs and create the agent" \
  "Uploads 4 PDFs tagged tier=general and 4 tagged tier=restricted (a rerun" \
  "skips any already there), then creates demo_reader, which acts as you and" \
  "may search everything you can." \
  "$ demos/agent_access/demo.sh setup"
"$DEMO" setup

YOU_BEFORE=()
step "3. Search as yourself" \
  "One search per PDF, for the fact only it holds. You can read all 8."
probes you YOU_BEFORE

AGENT_BEFORE=()
step "4. Search as the agent" \
  "The same searches, as demo_reader. The first one asks you to approve acting" \
  "as it: a browser tab opens; approve it there and the searches carry on." \
  "The agent may search everything you can, so it should find all 8."
probes agent AGENT_BEFORE

step "5. Restrict the agent" \
  "Writes demo_reader's next version: one deny on anything not tagged" \
  "tier=general. You change nothing about your own access." \
  "This only takes effect if the organization's documents mode is 'enforce';" \
  "if it is not, demo.sh warns, and the after-table will look like the" \
  "before-table." \
  "$ demos/agent_access/demo.sh restrict"
"$DEMO" restrict

AGENT_AFTER=()
YOU_AFTER=()
step "6. Search again, as the agent and as yourself" \
  "The agent should now find only the 4 general PDFs; you still find all 8."
printf 'As demo_reader:\n'
probes agent AGENT_AFTER
printf 'As you:\n'
probes you YOU_AFTER

GENERAL_TOTAL="$(tier_total general)"
RESTRICTED_TOTAL="$(tier_total restricted)"
AGENT_BEFORE_FOUND=$(($(count AGENT_BEFORE general) + $(count AGENT_BEFORE restricted)))
AGENT_GENERAL_AFTER="$(count AGENT_AFTER general)"
AGENT_RESTRICTED_AFTER="$(count AGENT_AFTER restricted)"
YOU_AFTER_FOUND=$(($(count YOU_AFTER general) + $(count YOU_AFTER restricted)))

printf '\n== Before and after ==\n'
printf '%-10s  %-28s  %-12s  %-12s  %s\n' tier file "agent before" "agent after" "you after"
for ((i = 0; i < COUNT; i++)); do
  printf '%-10s  %-28s  %-12s  %-12s  %s\n' \
    "${TIERS[$i]}" "${FILES[$i]}" "${AGENT_BEFORE[$i]}" "${AGENT_AFTER[$i]}" "${YOU_AFTER[$i]}"
done
printf '\nBefore the restriction the agent found %s of %s documents.\n' \
  "$AGENT_BEFORE_FOUND" "$COUNT"
printf 'After the restriction the agent finds %s of %s general documents and %s of %s restricted ones; you still find %s of %s.\n' \
  "$AGENT_GENERAL_AFTER" "$GENERAL_TOTAL" "$AGENT_RESTRICTED_AFTER" "$RESTRICTED_TOTAL" \
  "$YOU_AFTER_FOUND" "$COUNT"

PROBLEMS=()
if [ "$AGENT_BEFORE_FOUND" != "$COUNT" ]; then
  PROBLEMS+=("before the restriction the agent should find all $COUNT; are all the uploads finished processing?")
fi
if [ "$AGENT_GENERAL_AFTER" != "$GENERAL_TOTAL" ]; then
  PROBLEMS+=("after the restriction the agent should still find every general document")
fi
if [ "$AGENT_RESTRICTED_AFTER" != 0 ]; then
  PROBLEMS+=("after the restriction the agent should find no restricted document; is the organization's documents mode 'enforce'?")
fi
if [ "$YOU_AFTER_FOUND" != "$COUNT" ]; then
  PROBLEMS+=("you should still find all $COUNT: the restriction is the agent's, not yours")
fi
if [ ${#PROBLEMS[@]} -eq 0 ]; then
  printf 'PASS: the restriction holds for the agent, and only for the agent.\n'
  STATUS=0
else
  printf 'FAIL:\n'
  for problem in "${PROBLEMS[@]}"; do
    printf '  - %s\n' "$problem"
  done
  STATUS=1
fi

if [ "$PAUSE" = 1 ]; then
  printf '\nUndo the restriction now (demo.sh unrestrict)? [y/N] '
  answer=""
  read -r answer || true
  case "$answer" in
    y | Y | yes | YES)
      printf '$ demos/agent_access/demo.sh unrestrict\n' >&2
      "$DEMO" unrestrict
      ;;
    *) printf 'demo_reader stays restricted; undo it later with: demos/agent_access/demo.sh unrestrict\n' ;;
  esac
else
  printf '\ndemo_reader stays restricted; undo it with: demos/agent_access/demo.sh unrestrict\n'
fi
exit "$STATUS"
