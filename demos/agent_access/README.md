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

_To be written._

## Path C — Claude Code

Your own Claude Code asks the questions, connected straight to Pacific's MCP
server, and a project skill runs the whole demo:
[`.claude/skills/agent-demo/SKILL.md`](../../.claude/skills/agent-demo/SKILL.md).

```bash
claude mcp add --transport http pacific https://mcp.pacific.app
claude mcp login pacific          # or /mcp inside Claude Code, then sign in
cd pacific-cli && claude          # start Claude Code in this repository
```

Then type `/agent-demo`. It checks you are signed in (`demo.sh check`), runs
`demo.sh setup`, shows the eight files with their category labels
(`demo.sh list`) and the `demo-access` policy (`pacific policy get
demo-access`), and asks the eight questions as `demo_reader`. Then it edits the
policy with `demo.sh restrict`, shows the edited statement next to the old one,
asks the questions again, and prints a before-and-after table by category with
a summary line. Expect 8 of 8 before; after, the 4 general questions answered
and the 4 restricted ones withheld.

The first search as `demo_reader` asks you to approve it. Depending on your
Claude Code version, it shows a dialog offering to open the link, or prints the
link and waits. Approve it yourself in the browser. Approvals are kept per
client, so Claude Code asks even if you approved `demo_reader` in the CLI.

In this path, the agent's identity rides on the model passing
`pacific__acting_as` on every call; a call without it runs as you, with your
full access. The skill requires it on every search, and the table's last column
shows the value sent. To check the transcript, open each `search_content` call
(`Ctrl+O` opens the transcript viewer, which expands MCP calls) and look for
`"pacific__acting_as": "demo_reader"` among its arguments. Path B pins the
identity in code instead.

## Path D — other MCP clients

Claude Desktop, claude.ai or any MCP client that signs in with OAuth: add
Pacific's MCP server (`https://mcp.pacific.app`; on claude.ai and Claude
Desktop, as a custom connector) and sign in. Run `demo.sh setup` in a terminal,
paste [`path_d/prompt.md`](path_d/prompt.md) into a new conversation, then run
`demo.sh restrict`, which edits the `demo-access` policy to allow only the
documents labelled `general` (`pacific policy get demo-access` shows the
change), and paste the prompt again into a fresh one. The prompt asks the eight
questions as `demo_reader` and ends with a table that names the
`pacific__acting_as` value each call sent. Compare the two tables with the
manifest's expected answers: the `restricted` questions go unanswered the
second time.

Every client keeps its own approval, so expect one approval link per client.
As in Path C, the identity rides on the model passing `pacific__acting_as` on
each call; check the tool-call details in the conversation for it.
