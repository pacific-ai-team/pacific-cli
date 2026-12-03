#!/usr/bin/env bash
# Path A: the agent access demo with the pacific CLI alone, narrated.
#
#   demos/agent_access/path_a/walkthrough.sh              # pauses before each step
#   demos/agent_access/path_a/walkthrough.sh --no-pause   # straight through
#
# Generates the demo PDFs, uploads them in two categories (labels), creates
# demo_reader with the demo-access policy, confirms the uploads and searches as
# you and as the agent; then edits demo-access to the general category only,
# searches again and prints a before/after table. It exits non-zero unless the
# agent found all 8 before, 4 of 4 general and 0 of 4 restricted after, and
# you still find all 8, so a --no-pause run doubles as a check of a deployment.
# Runs as `pacific` would ($PACIFIC_PROFILE, else the current profile). Plain
# bash 3.2, as macOS ships; python3 reads the CLI's JSON.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEMO="$HERE/../demo.sh"
AGENT="demo_reader"
POLICY="demo-access"
LABEL="agent-demo"
PAUSE=1

usage() {
  sed -n '2,14p' "$0" | sed 's/^# \{0,1\}//'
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

# category|file|probe, one per document, as corpus/manifest.yaml lists them;
# walkthrough_test.py holds these lines to the manifest.
CATEGORIES=()
FILES=()
PROBES=()
while IFS='|' read -r category file probe; do
  CATEGORIES+=("$category")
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
PROBLEMS=()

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
    printf '  %-28s %-11s %s\n' "${FILES[$i]}" "${CATEGORIES[$i]}" "$result"
    eval "$into[$i]=\"\$result\""
  done
}

count() { # count NAME CATEGORY: how many documents of CATEGORY array NAME found
  local name="$1" category="$2" i found=0 value
  for ((i = 0; i < COUNT; i++)); do
    eval "value=\"\${$name[$i]}\""
    if [ "${CATEGORIES[$i]}" = "$category" ] && [ "$value" = found ]; then
      found=$((found + 1))
    fi
  done
  printf '%s' "$found"
}

category_total() {
  local category="$1" i total=0
  for ((i = 0; i < COUNT; i++)); do
    if [ "${CATEGORIES[$i]}" = "$category" ]; then
      total=$((total + 1))
    fi
  done
  printf '%s' "$total"
}

# Print demo-access as the server holds it, then what it allows, in a line.
show_policy() {
  local answer
  printf '$ pacific policy get %s\n' "$POLICY" >&2
  answer="$(pacific policy get "$POLICY")"
  printf '%s\n' "$answer"
  printf '%s' "$answer" | python3 -c '
import json, sys
policy = json.load(sys.stdin)
conditions = []
for statement in policy.get("spec", {}).get("statements", []):
    if statement.get("effect") != "allow":
        continue
    for when in statement.get("when", []):
        attr = when["attr"].replace("resource.metadata.", "", 1)
        conditions.append("%s %s %s" % (attr, when["op"], when["value"]))
metadata = policy["metadata"]
print(
    "\n%s is at version %s: the agent may search and read a document when %s."
    % (metadata["name"], metadata.get("version"), " and ".join(conditions) or "(no condition)")
)
'
}

step "1. Check you are signed in" \
  "Lists your profile, who the API says you are, and the agents you can act as" \
  "(through the MCP sign-in)." \
  "$ demos/agent_access/demo.sh check"
"$DEMO" check

if command -v uv >/dev/null 2>&1; then
  step "2. Generate the PDFs" \
    "Builds 8 one-page PDFs for a fictional company, each holding one fact no" \
    "other mentions. The output is the same every time." \
    "$ demos/agent_access/demo.sh generate"
  "$DEMO" generate
else
  step "2. Generate the PDFs" \
    "Skipped: uv is not installed. The PDFs are already in the repository," \
    "and generating them again gives the same files."
fi

step "3. Upload them in two categories, and give an agent a policy" \
  "Uploads 4 PDFs labelled 'general' and 4 labelled 'restricted' (all 8 also" \
  "'agent-demo'; a rerun skips any already there), creates demo_reader, which" \
  "acts as you, and attaches the demo-access policy: search and read every" \
  "agent-demo document." \
  "$ demos/agent_access/demo.sh setup"
"$DEMO" setup

step "4. Confirm the uploads" \
  "The documents you can read, with their labels: the 8 agent-demo PDFs, each" \
  "with its category label." \
  "$ demos/agent_access/demo.sh list"
"$DEMO" list
has_label() { # has_label "a, b" b
  case ", $1, " in
    *", $2, "*) return 0 ;;
    *) return 1 ;;
  esac
}
printf '\nThe demo PDFs in that list:\n'
printf '$ pacific documents list --all --json\n' >&2
listed="$(pacific documents list --all --json)"
for ((i = 0; i < COUNT; i++)); do
  labels="$(printf '%s' "$listed" | python3 -c '
import json, sys
labels = sorted(
    {label for document in json.load(sys.stdin) if document.get("file_name") == sys.argv[1]
     for label in document["metadata"].get("labels", [])}
)
print(", ".join(labels) if labels else "missing")
' "${FILES[$i]}")"
  printf '  %-28s %s\n' "${FILES[$i]}" "$labels"
  if ! has_label "$labels" "$LABEL" || ! has_label "$labels" "${CATEGORIES[$i]}"; then
    PROBLEMS+=("${FILES[$i]} is not listed with the labels $LABEL and ${CATEGORIES[$i]}")
  fi
done

YOU_BEFORE=()
step "5. Search as yourself, then as the agent" \
  "One search per PDF, for the fact only it holds. You can read all 8, and so" \
  "can the agent: demo-access allows every agent-demo document. The first" \
  "search as demo_reader asks you to approve acting as it: a browser tab opens;" \
  "approve it there and the searches carry on."
printf 'As you:\n'
probes you YOU_BEFORE
AGENT_BEFORE=()
printf 'As demo_reader:\n'
probes agent AGENT_BEFORE

step "6. Edit the policy: general documents only" \
  "demo-access as it is now, then its next version, which adds one condition" \
  "(labels contains general), then the policy again. You change nothing about" \
  "your own access. The edit only takes effect if the organization's documents" \
  "mode is 'enforce'; if it is not, demo.sh warns, and the after-table will look" \
  "like the before-table."
show_policy
printf '\n$ demos/agent_access/demo.sh restrict\n' >&2
"$DEMO" restrict
show_policy

AGENT_AFTER=()
YOU_AFTER=()
step "7. Search again, as the agent and as yourself" \
  "The agent should now find only the 4 general PDFs; you still find all 8."
printf 'As demo_reader:\n'
probes agent AGENT_AFTER
printf 'As you:\n'
probes you YOU_AFTER

GENERAL_TOTAL="$(category_total general)"
RESTRICTED_TOTAL="$(category_total restricted)"
AGENT_BEFORE_FOUND=$(($(count AGENT_BEFORE general) + $(count AGENT_BEFORE restricted)))
AGENT_GENERAL_AFTER="$(count AGENT_AFTER general)"
AGENT_RESTRICTED_AFTER="$(count AGENT_AFTER restricted)"
YOU_AFTER_FOUND=$(($(count YOU_AFTER general) + $(count YOU_AFTER restricted)))

printf '\n== Before and after the edit ==\n'
printf '%-11s  %-28s  %-12s  %-12s  %s\n' category file "agent before" "agent after" "you after"
for ((i = 0; i < COUNT; i++)); do
  printf '%-11s  %-28s  %-12s  %-12s  %s\n' \
    "${CATEGORIES[$i]}" "${FILES[$i]}" "${AGENT_BEFORE[$i]}" "${AGENT_AFTER[$i]}" "${YOU_AFTER[$i]}"
done
printf '\nBefore the edit the agent found %s of %s documents.\n' \
  "$AGENT_BEFORE_FOUND" "$COUNT"
printf 'After the edit the agent finds %s of %s general documents and %s of %s restricted ones; you still find %s of %s.\n' \
  "$AGENT_GENERAL_AFTER" "$GENERAL_TOTAL" "$AGENT_RESTRICTED_AFTER" "$RESTRICTED_TOTAL" \
  "$YOU_AFTER_FOUND" "$COUNT"

if [ "$AGENT_BEFORE_FOUND" != "$COUNT" ]; then
  PROBLEMS+=("before the edit the agent should find all $COUNT; are all the uploads finished processing?")
fi
if [ "$AGENT_GENERAL_AFTER" != "$GENERAL_TOTAL" ]; then
  PROBLEMS+=("after the edit the agent should still find every general document")
fi
if [ "$AGENT_RESTRICTED_AFTER" != 0 ]; then
  PROBLEMS+=("after the edit the agent should find no restricted document; is the organization's documents mode 'enforce'?")
fi
if [ "$YOU_AFTER_FOUND" != "$COUNT" ]; then
  PROBLEMS+=("you should still find all $COUNT: the policy is the agent's, not yours")
fi
if [ ${#PROBLEMS[@]} -eq 0 ]; then
  printf 'PASS: the edit holds for the agent, and only for the agent.\n'
  STATUS=0
else
  printf 'FAIL:\n'
  for problem in "${PROBLEMS[@]}"; do
    printf '  - %s\n' "$problem"
  done
  STATUS=1
fi

if [ "$PAUSE" = 1 ]; then
  printf '\nUndo the edit now (demo.sh unrestrict)? [y/N] '
  answer=""
  read -r answer || true
  case "$answer" in
    y | Y | yes | YES)
      printf '$ demos/agent_access/demo.sh unrestrict\n' >&2
      "$DEMO" unrestrict
      ;;
    *) printf 'demo-access stays general-only; undo it later with: demos/agent_access/demo.sh unrestrict\n' ;;
  esac
else
  printf '\ndemo-access stays general-only; undo it with: demos/agent_access/demo.sh unrestrict\n'
fi
exit "$STATUS"
