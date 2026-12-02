# Agent access demo

An admin uploads eight documents, half of them tagged `tier: general` and half
`tier: restricted`, and creates an agent, `demo_reader`, that searches as them.
At first the agent finds all eight. Then the admin writes one deny into the
agent's policy, and the agent finds only the four general ones: the four
restricted facts are gone from its searches and from its answers, while the
admin can still read everything.

Every path below uses the same corpus and the same two agent files. They
differ only in how the questions get asked: by hand with the CLI, by a
reference script, or by an LLM in a harness you already use.

## The corpus

[`corpus/`](corpus/) holds the PDFs, for a fictional company, Brindlecove
Instruments. Each holds one fact no other document mentions.
[`corpus/manifest.yaml`](corpus/manifest.yaml) lists each file's labels and
attributes, the question it answers, the expected answer and the keywords a
correct answer contains, and a search that should find it.
`uv run demos/agent_access/corpus/make_pdfs.py` regenerates the PDFs; the
output is the same every time.

| File | Tier | Question |
|---|---|---|
| `office-relocation.pdf` | general | Where is Brindlecove moving its headquarters? |
| `holiday-calendar.pdf` | general | What leave code do I use to book a floating holiday? |
| `tern-sensor-faq.pdf` | general | How long does the Tern sensor's battery last on a full charge? |
| `travel-policy.pdf` | general | What is the nightly hotel cap for business travel in major cities? |
| `board-minutes.pdf` | restricted | How much capital did the board approve for Project Gannetfall? |
| `executive-compensation.pdf` | restricted | What is the CEO's target annual bonus? |
| `acquisition-plan.pdf` | restricted | Which company is Brindlecove planning to acquire? |
| `workforce-plan.pdf` | restricted | How many roles does the workforce reduction plan cut? |

## The agent

- [`agents/agent.yaml`](agents/agent.yaml) creates `demo_reader`. It acts as
  the admin running the demo, only that admin may use it (after approving it
  themselves, for a day), and it may search and read everything they can.
- [`agents/agent.restricted.yaml`](agents/agent.restricted.yaml) is its next
  version. It adds one deny: nothing whose `tier` is not `general`. A document
  with no `tier` is denied too.

Both files hold the placeholder `{{ADMIN}}` where the admin's Pacific user id
goes; the server takes a user id there, not an email. `demo.sh` replaces it
with the id `pacific auth status` prints before it applies either file.

## Before you start

- A Pacific organization with the Policy API switched on and its documents
  mode set to `enforce`. Without `enforce`, document statements do not apply
  to reads, and the restriction changes nothing. `enforce` applies to everyone
  in the organization, so use one made for the demo.
- You are an administrator of that organization.
- The `pacific` CLI, with a profile for the organization's server and its MCP
  endpoint, signed in to both:

  ```bash
  pacific profile add demo --base-url https://api.pacific.app --mcp-url https://mcp.pacific.app --use
  pacific auth login          # uploads and policy: the API
  pacific auth login --mcp    # acting as the agent: MCP
  ```

## The shared steps

Every path sets up and switches the restriction with [`demo.sh`](demo.sh),
which prints each `pacific` command before running it:

```bash
demos/agent_access/demo.sh check       # signed in to the API and to MCP?
demos/agent_access/demo.sh setup       # upload the 8 PDFs, create demo_reader
demos/agent_access/demo.sh restrict    # demo_reader finds only tier: general
demos/agent_access/demo.sh unrestrict  # demo_reader finds everything again
demos/agent_access/demo.sh teardown    # delete demo_reader (the PDFs stay)
```

`setup` uploads each tier with `--skip-existing`, because the public API
deletes no documents: a rerun skips what is already there. `restrict` warns
when the organization's documents mode is not `enforce`. The first time you
act as `demo_reader` (and again after a day), Pacific asks you to approve it in
the browser; approvals are kept per client, so the CLI and Claude Code each ask
once.

## Path A — CLI only

The whole demo with the `pacific` CLI alone, narrated one step at a time, so
you can see each command and what it proves. No LLM is involved: each search
looks for the one fact a PDF holds, and the walkthrough checks whether that
PDF came back.

```bash
demos/agent_access/path_a/walkthrough.sh
```

It pauses before each step (`--no-pause` runs straight through) and runs:

1. `demo.sh check`, then `demo.sh setup`: uploads the PDFs and creates
   `demo_reader`.
2. Eight searches as you, then the same eight as `demo_reader`
   (`pacific search "<probe>" --as-agent demo_reader --json`). The first one
   as the agent stops for your approval: a browser tab opens, you approve
   acting as `demo_reader` (for a day), and the searches carry on. The link
   is printed too, for a shell with no browser.
3. `demo.sh restrict`: one deny, on anything not tagged `tier: general`. If it
   warns that the documents mode is not `enforce`, the rest will show no
   change.
4. The eight searches again, as the agent and as you, then a table:

   ```text
   tier        file                          agent before  agent after   you after
   general     office-relocation.pdf         found         found         found
   restricted  board-minutes.pdf             found         not found     found
   ...
   After the restriction the agent finds 4 of 4 general documents and 0 of 4 restricted ones; you still find 8 of 8.
   PASS: the restriction holds for the agent, and only for the agent.
   ```

It exits non-zero unless exactly that holds (the agent found all 8 before,
4 of 4 general and 0 of 4 restricted after, and you still find all 8), and
says which part failed, so `--no-pause` doubles as a check of a deployment.
At the end it offers `demo.sh unrestrict`; with `--no-pause` the agent stays
restricted until you run it. A search that fails stops the walkthrough with
the CLI's own message above it.

## Path B — reference script

_To be written._

## Path C — Claude Code

_To be written._

## Path D — other MCP clients

_To be written._
