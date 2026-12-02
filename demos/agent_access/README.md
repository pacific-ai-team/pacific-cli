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

_To be written._

## Path B — reference script

_To be written._

## Path C — Claude Code

_To be written._

## Path D — other MCP clients

_To be written._
