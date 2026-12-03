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

_To be written._

## Path B — reference script

[`path_b/ask.py`](path_b/ask.py) has Claude answer the eight questions with
one tool, `search_documents`, and scores each answer against the manifest. It
shows what editing the agent's policy means for an LLM: while `demo-access`
allows both categories, Claude answers all eight; once it is edited to
`general` only, Claude answers the four general questions and says it cannot
find the four restricted facts, because no search it makes as the agent
returns them.

From the repository root, with `ANTHROPIC_API_KEY` set (or an
`ant auth login` profile) and your pacific profile signed in to MCP:

```bash
uv run --group demo demos/agent_access/path_b/ask.py              # all eight
uv run --group demo demos/agent_access/path_b/ask.py --question 5 # one
```

`--profile NAME` picks the pacific profile, as `pacific -p` does. Before the
first question it makes one search as the agent, so an approval Pacific asks
for is shown (and opened) before any question is answered. Each question
prints the searches Claude made, the files each returned, the answer and a
mark: `✓ answered` (every keyword), `– withheld` (none), `✗ wrong` (some), or
`✗ error` (a search failed, which never counts as withheld):

```text
Q5 [restricted] How much capital did the board approve for Project Gannetfall?
  search "Project Gannetfall capital approved" -> office-relocation.pdf, travel-policy.pdf
  answer: I couldn't find that in the documents I can read.
  – withheld   (expected: $12.6 million)

Scorecard
  general     4 answered, 0 withheld, 0 wrong, 0 error
  restricted  0 answered, 4 withheld, 0 wrong, 0 error
```

As a check against prod, `--expect` sets the exit status: `all` wants all
eight answered (the policy allows both categories), `general` wants the
general four answered and the restricted four withheld (the policy is edited
to general only).

```bash
demos/agent_access/demo.sh unrestrict && uv run --group demo demos/agent_access/path_b/ask.py --expect all
demos/agent_access/demo.sh restrict && uv run --group demo demos/agent_access/path_b/ask.py --expect general
```

It runs `claude-opus-5-5` through the Anthropic SDK's tool runner, with effort
set to `medium` and server-side refusal fallbacks on (`fallbacks: "default"`):
if the model declines a request, the API runs it again on the fallback model it
picks, inside the same call. The `demo` dependency group holds the SDK, so the
CLI itself never depends on it.

**Why the agent is fixed in code.** A person's MCP session acts as an agent
one call at a time, and a call that does not name the agent runs as the
person, with everything they can read. If Claude chose the agent, one
forgotten argument would quietly search as you and the policy edit would seem
not to work. So `search_documents` takes only a query; the script adds
`demo_reader` to every search it sends, and the question Claude is answering
as the request Pacific's audit log records. Claude cannot name another agent:
the tool's schema has no such field and refuses one.

## Path C — Claude Code

_To be written._

## Path D — other MCP clients

_To be written._
