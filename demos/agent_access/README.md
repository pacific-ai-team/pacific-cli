# Agent access demo

An admin uploads eight PDFs in two categories, labelled `general` and
`restricted`, and creates an agent, `demo_reader`, with one policy,
`demo-access`, that lets it search every one of them. The agent finds all
eight. Then the admin edits the policy to allow only the `general` category,
and the agent finds only those four: the restricted facts are gone from its
searches and its answers, while the admin can still read everything.

Every path below uses the same PDFs, the same agent and the same policy. They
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

| File | Category | Question |
|---|---|---|
| `office-relocation.pdf` | general | Where is Brindlecove moving its headquarters? |
| `holiday-calendar.pdf` | general | What leave code do I use to book a floating holiday? |
| `tern-sensor-faq.pdf` | general | How long does the Tern sensor's battery last on a full charge? |
| `travel-policy.pdf` | general | What is the nightly hotel cap for business travel in major cities? |
| `board-minutes.pdf` | restricted | How much capital did the board approve for Project Gannetfall? |
| `executive-compensation.pdf` | restricted | What is the CEO's target annual bonus? |
| `acquisition-plan.pdf` | restricted | Which company is Brindlecove planning to acquire? |
| `workforce-plan.pdf` | restricted | How many roles does the workforce reduction plan cut? |

## The agent and the policy

- [`agents/agent.yaml`](agents/agent.yaml) creates `demo_reader`. It acts as
  the admin running the demo, only that admin may use it (after approving it
  themselves, for a day), and it holds no access of its own: an agent reaches
  only what an allowlist grants it.
- [`policies/demo-access.yaml`](policies/demo-access.yaml) is that allowlist,
  attached to the agent: search and read every document labelled
  `agent-demo`, both categories.
- [`policies/demo-access.general-only.yaml`](policies/demo-access.general-only.yaml)
  is the edit: the same policy with one more condition, the `general` label.
  Applying it writes the policy's next version, so `pacific policy get
  demo-access` and its version history show the change.

Each PDF is uploaded with two labels, `agent-demo` and its category, because
labels are what `pacific documents list` shows and what the policy matches.
The agent file holds the placeholder `{{ADMIN}}` where the admin's Pacific
user id goes; the server takes a user id there, not an email. `demo.sh`
replaces it with the id `pacific auth status` prints.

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

Every path sets up and edits the policy with [`demo.sh`](demo.sh), which
prints each `pacific` command before running it:

```bash
demos/agent_access/demo.sh check       # signed in to the API and to MCP?
demos/agent_access/demo.sh generate    # rebuild the 8 PDFs (already in the repo)
demos/agent_access/demo.sh setup       # upload them, create demo_reader and demo-access
demos/agent_access/demo.sh list        # the documents you can read, with their labels
demos/agent_access/demo.sh restrict    # edit demo-access: general documents only
demos/agent_access/demo.sh unrestrict  # edit it back: both categories
demos/agent_access/demo.sh teardown    # remove the policy and the agent (the PDFs stay)
```

`setup` uploads each category with `--skip-existing`, because the public API
deletes no documents: a rerun skips what is already there. `restrict` and
`unrestrict` write the policy's next version with `--overwrite`, and warn when
the organization's documents mode is not `enforce`. The first time you act as
`demo_reader` (and again after a day), Pacific asks you to approve it in the
browser; approvals are kept per client, so the CLI and Claude Code each ask
once.

## Path A — CLI only

The whole dry run with the `pacific` CLI alone, narrated one step at a time,
so you can see each command and what it proves. No LLM is involved: each
search looks for the one fact a PDF holds, and the walkthrough checks whether
that PDF came back.

```bash
demos/agent_access/path_a/walkthrough.sh
```

It pauses before each step (`--no-pause` runs straight through) and:

1. `demo.sh check`: your profile, who you are, the agents you can act as.
2. `demo.sh generate`: builds the 8 PDFs (skipped, with a note, without `uv`;
   they are already in the repository).
3. `demo.sh setup`: uploads 4 PDFs labelled `general` and 4 labelled
   `restricted` (all 8 also `agent-demo`), creates `demo_reader` and attaches
   `demo-access`, which lets it search every `agent-demo` document.
4. `demo.sh list`: the documents you can read, then the 8 demo PDFs picked out
   of it with their labels. A PDF missing from the list fails the run.
5. Eight searches as you, then the same eight as `demo_reader`
   (`pacific search "<probe>" --as-agent demo_reader --json`); both find all
   8. The first search as the agent stops for your approval: a browser tab
   opens, you approve acting as `demo_reader` (for a day), and the searches
   carry on. The link is printed too, for a shell with no browser.
6. `pacific policy get demo-access` (version 1: `labels contains agent-demo`),
   `demo.sh restrict` (the next version adds `labels contains general`), and
   `pacific policy get demo-access` again (version 2, both conditions). If
   `restrict` warns that the documents mode is not `enforce`, the rest will
   show no change.
7. The eight searches again, as the agent and as you, then a table:

   ```text
   category     file                          agent before  agent after   you after
   general      office-relocation.pdf         found         found         found
   restricted   board-minutes.pdf             found         not found     found
   ...
   After the edit the agent finds 4 of 4 general documents and 0 of 4 restricted ones; you still find 8 of 8.
   PASS: the edit holds for the agent, and only for the agent.
   ```

It exits non-zero unless exactly that holds (every PDF listed with its
labels, the agent found all 8 before, 4 of 4 general and 0 of 4 restricted
after, and you still find all 8), and says which part failed, so
`--no-pause` doubles as a check of a deployment. At the end it offers
`demo.sh unrestrict`; with `--no-pause` the policy stays general-only until
you run it. A search that fails stops the walkthrough with the CLI's own
message above it.

## Path B — reference script

_To be written._

## Path C — Claude Code

_To be written._

## Path D — other MCP clients

_To be written._
