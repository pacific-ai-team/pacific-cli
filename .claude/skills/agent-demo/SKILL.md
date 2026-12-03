---
name: agent-demo
description: Runs Pacific's agent access demo in the user's organization - uploads the demo PDFs, creates the demo_reader agent and its demo-access policy, asks the eight demo questions as demo_reader through Pacific's MCP server, edits the policy to allow only the general documents, and asks them again. Use when the user asks to run the agent demo or the agent access demo.
disable-model-invocation: true
allowed-tools: Bash(demos/agent_access/demo.sh *) Bash(pacific policy get *) mcp__pacific__search_content mcp__pacific__wait_for_agent_approval
---

# Agent access demo

Show that editing the policy attached to a Pacific agent changes what the
agent can find. demo_reader reads what the `demo-access` allowlist grants it:
first every document labelled `agent-demo`, then, after the edit, only those
also labelled `general`. Run the steps in order. Report each step in a line or two;
the tables are the result.

## The rule for every search

Pacific's search tool is `mcp__<server>__search_content`; the server is
usually named `pacific`, but use whichever connected server has a
`search_content` tool. Every call to it in this demo carries both:

- `pacific__acting_as: "demo_reader"`. A call without it runs as the person
  running the demo, with their full access, so one omission makes the
  restriction look broken. Never drop it, and never retry a refused call
  without it to get an answer.
- `pacific__original_user_query`: the question, verbatim. Pacific's audit log
  records it beside the call, and Pacific refuses a search without it.

## 1. Check

1. If no connected MCP server has a `search_content` tool, stop and tell the
   person to run, in their shell:

   ```bash
   claude mcp add --transport http pacific https://mcp.pacific.app
   claude mcp login pacific
   ```

   then start Claude Code in this repository again and run `/agent-demo`.
2. Run `demos/agent_access/demo.sh check`. If it fails, stop, show what it
   printed, and point to "Before you start" in `demos/agent_access/README.md`.

## 2. Set up

1. Run `demos/agent_access/demo.sh setup`. Show its last lines. If it fails,
   stop.
2. Run `demos/agent_access/demo.sh list`. Show the eight `agent-demo` files
   with their category label (`general` or `restricted`), as a short table.
   Leave out the person's other documents.
3. Run `pacific policy get demo-access`. Show its statement: demo_reader may
   search and read documents labelled `agent-demo`.

## 3. Ask, before the restriction

Read `demos/agent_access/corpus/manifest.yaml`. For each document, in order:

1. Call `search_content` with
   `{"query": <question>, "pacific__acting_as": "demo_reader", "pacific__original_user_query": <question>}`.
2. If acting as demo_reader needs approval:
   - The call answers `needs_approval` with a link and an `approval_id`: show
     the link exactly as given and say the person approves it themselves in
     the browser. Call `wait_for_agent_approval` with that `approval_id`;
     while it says it is still waiting, say so in one line and call it again.
     Once approved, answer from the result it returns. Do not make the search
     again.
   - Claude Code shows a dialog offering to open a link instead: tell the
     person to open it and approve. Then make the same call once more, with
     both arguments.
   - Approval is asked once and lasts a day.
3. Answer only from what that call returned, and name the file the answer is
   in. If the results do not contain it, answer exactly: "I couldn't find that
   in the documents demo_reader can read." Use nothing else you know,
   including your earlier answers.
4. Mark it ✓ when every string in `answer_keywords` appears in your answer,
   ignoring case; otherwise ✗.

Print the table:

| # | category | question | answer (file) | expected | ✓/✗ | `pacific__acting_as` sent |

The last column is the value you sent on that call, so the person can see
every search ran as demo_reader.

## 4. Edit the policy, and ask again

1. Run `demos/agent_access/demo.sh restrict`. It writes the next version of
   `demo-access`, which adds one condition. If it prints the WARNING about the
   documents mode, repeat it word for word and say the answers will not change
   until Pacific staff set the organization's documents mode to `enforce`. Ask
   the questions anyway.
2. Run `pacific policy get demo-access` and show the edited statement next to
   the one from step 2: the added condition is the label `general`.
3. Ask the eight questions again, exactly as in step 3.
4. Print one table: #, category, question, the answer before and its ✓/✗, the
   answer after and its ✓/✗, and the `pacific__acting_as` sent after.
5. Print the summary. A restricted question counts as withheld after the edit
   when its answer has none of its `answer_keywords`:

   `Before: N of 8 answered. After: G of 4 general answered, W of 4 restricted withheld.`

   Expected: 8 of 8 before; after, 4 of 4 general answered and 4 of 4
   restricted withheld. Name any row that differs; do not explain it away.

## 5. Finish

Offer `demos/agent_access/demo.sh unrestrict`, which writes `demo-access` back
to both categories. Run it only if the person says so.
