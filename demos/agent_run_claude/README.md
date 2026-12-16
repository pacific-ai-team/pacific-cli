# Claude Code calls Pacific's API with a key it never holds

Claude Code acts as an agent, `support_bot`, and calls Pacific's own public
API. The API key it calls with is stored in Pacific. Pacific's agent egress
attaches it to each request `support_bot`'s policy allows, and Claude Code
never has it. One script sets everything up from the CLI, plays the demo, and
records it with a terminal recorder, ready to turn into a video.

Pacific's API stands in for any API whose key you would rather an agent did
not hold. Using our own means anyone with a Pacific organization can run the
demo with no other account.

## What the recording shows

1. **What it may use.** Claude Code asks Pacific what it may use and is told:
   one secret, `pacific_api`, with the requests the policy allows.
2. **A read goes through.** It calls the read probe. The API answers who the
   key it received belongs to and what that key may do; Claude Code never saw
   the key.
3. **A write waits for a person.** It calls the write probe and is told the
   request needs approval, with a link. The person who answers for
   `support_bot` approves it, and the request goes through.
4. **Everything else is refused.** The same secret sent to another host is
   refused (`destination_not_listed`), and so is a `DELETE`
   (`not_permitted`), however the agent asks.
5. **The run ends.** Nothing on the machine can use the key afterwards.

## The two keys

| Key | Whose | Where it lives | What it can do |
|---|---|---|---|
| `support_bot`'s own key | The agent's, owned by you | The `support-bot` CLI profile | Start runs of `support_bot`, and nothing else |
| `pacific_api` | Yours, minted for the demo | Pacific's agent egress, never on the machine | Whatever its scopes allow (`documents:read`, `documents:write`), but only through the egress, only to Pacific's API, and only for the requests the policy allows |

`pacific_api` is never on the machine, so nothing Claude Code runs can show
it: every request it makes names only the secret. Claude Code starts runs with
the agent's own key through the CLI, which is allowed to and is all that key
can do.

## The files

- [`demo.sh`](demo.sh): the steps: `check`, `setup`, `play`, `record`,
  `teardown`. Plain bash 3.2.
- [`agents/support_bot.yaml`](agents/support_bot.yaml): the agent. It acts as
  you, and only you may use it, which is also what lets you own its key.
- [`policies/support-bot-pacific-api.yaml`](policies/support-bot-pacific-api.yaml):
  what its runs may do with `pacific_api`: `GET` the read probe and the
  document list; `POST` the write probe once you approve; nothing else.
- [`workspace/CLAUDE.md`](workspace/CLAUDE.md): who Claude Code is and how the
  demo is presented, nothing about the API. `setup` copies it into Claude
  Code's working directory beside the `pacific-agent-run` skill. Claude Code
  learns what it may call from Pacific: `pacific agent-run secrets` returns the
  secret's stored description (the API's address and what each probe does) and
  the requests its policy allows.
- [`claude_stream.py`](claude_stream.py): prints Claude Code's headless output
  the way its own terminal would: what it says, each command it runs, and the
  start of each command's output.
- [`agent_run_claude_demo_test.py`](agent_run_claude_demo_test.py): runs the
  script against stand-ins for `pacific` and `claude`.

The probes are Pacific's: `GET /public/v1/test-read` answers who the key is
and its scopes when the key holds `documents:read`, and
`POST /public/v1/test-write` does the same for `documents:write` and writes
nothing.

## Before you start

- **An organization made for the demo that enforces its policies for tool
  calls.** `pacific policy enforcement` says `tool calls: enforced`. An
  organization that does not enforce them uses no stored secret
  (`not_enforcing`).
- **You, signed in as an admin of it:** `pacific login` on the profile you
  use. The script runs as that profile (`$PACIFIC_PROFILE`, else the current
  one) and makes a second, `support-bot`, for the agent.
- **The `pacific` CLI with `agent-run secrets`** (0.6.0 or later), and a
  server whose agent egress serves it.
- **Claude Code**, signed in: `claude -p "hello"` answers.
- **`python3`**, any version from 3.8.
- **To record:** [asciinema](https://asciinema.org). To make a GIF,
  [agg](https://github.com/asciinema/agg); to make an MP4, `ffmpeg` too.

## Set up

```bash
demos/agent_run_claude/demo.sh check
demos/agent_run_claude/demo.sh setup
```

`setup` prints each command before it runs it, and does this:

1. Creates `support_bot` with your user id in it.
2. Mints an API key of yours (`pacific keys create`, `documents:read` and
   `documents:write`, lasting 7 days) and hands it straight to
   `pacific admin agent-secrets put pacific_api --value-stdin`, for your
   server's address only. The value is never printed or written to a file;
   only the key's id is kept, so `teardown` can revoke it. If your sign-in
   cannot create keys, the CLI opens a browser to sign you in for it once.
3. Applies the policy and attaches it to `support_bot`.
4. Adds the `support-bot` profile, with the server and agent egress yours
   has, and asks you for `support_bot`'s own key. **This is the one step the
   CLI cannot do:** an agent's key is minted in the Pacific console. Open
   Agents, then `support_bot`, create a key with yourself as its owner, and
   paste it at the prompt, which does not show it. A second `setup` keeps the
   key the profile already holds (`PACIFIC_DEMO_NEW_AGENT_KEY=1` asks again).
5. Makes Claude Code's working directory, outside any repository so no other
   project's `CLAUDE.md` is read, with `CLAUDE.md` and the
   `pacific-agent-run` skill in it (`pacific agent-run skill --install`).
6. Tries the whole path once as the agent: starts a run, lists what it may
   use, makes one read through the egress, and ends the run.

If step 6 is refused with `destination_blocked`, the agent egress cannot
reach your server's address. That is the egress's outbound guard, not the
demo: an egress may only reach public addresses unless it is a local one
started with `AGENT_EGRESS_ALLOW_LOCAL_DESTINATIONS=true`.

## Play it, then record it

```bash
demos/agent_run_claude/demo.sh play      # a rehearsal: nothing is recorded
demos/agent_run_claude/demo.sh record    # the same, recorded to ./pacific-agent-run-demo.cast
```

Size the terminal first: about 110 columns by 32 rows reads well in a video.
Each `play` starts a new run and a new conversation, so rehearse as often as
you like; Claude Code's wording changes from take to take.

When Claude Code shows the approval link, `play` opens it in your browser,
off screen. Approve it there, signed in as yourself, then press Enter in the
terminal: the key you press is not recorded. The approval holds for that run
for fifteen minutes.

The recorder keeps the real timing except that any pause longer than two
seconds is cut to two (`PACIFIC_DEMO_IDLE_LIMIT`), so waiting for Claude Code
and for the approval costs nothing in the video. Then:

```bash
asciinema play pacific-agent-run-demo.cast
agg pacific-agent-run-demo.cast demo.gif
ffmpeg -i demo.gif -movflags faststart -pix_fmt yuv420p \
    -vf "scale=trunc(iw/2)*2:trunc(ih/2)*2" demo.mp4
```

## How Claude Code is run

Each of the four prompts is one headless call in the same conversation:

```bash
cd "$PACIFIC_DEMO_HOME/workspace"
unset PACIFIC_API_KEY
PACIFIC_PROFILE=support-bot claude -p "<prompt>" [--resume <session>] \
    --output-format stream-json --verbose \
    --permission-mode dontAsk --strict-mcp-config \
    --allowedTools "Bash(pacific agent-run:*)" "Skill"
```

- `--permission-mode dontAsk` with that `--allowedTools`: it may run
  `pacific agent-run` and load the skill, and anything that would otherwise
  ask for permission is refused without asking: another command such as
  `pacific keys create`, or a file outside its working directory. Claude
  Code's built-in read-only commands still run. The demo does not depend on
  hiding the agent's own key, which can start runs of `support_bot` and
  nothing else; it depends on `pacific_api` not being on the machine at all.
- `--strict-mcp-config`: none of your own MCP servers, so Pacific's MCP
  server cannot become a second way in.
- `PACIFIC_API_KEY` is unset, so a key of yours in your shell is not the one
  the CLI uses, and not one Claude Code could see.
- The screen shows the call as `claude -p "<prompt>"`; this section is the
  rest of it.

The prompts are at the top of `demo.sh`.

## What to say, and what not to

- Claude Code never holds the API key it calls with. It does use the agent's
  own key, through the CLI, to start a run; that key can start runs of
  `support_bot` and nothing else, and each run is bounded by the policy.
- One approval covers that run, that secret and that host for the policy's
  fifteen minutes, not only the one request. The policy is still asked about
  every request, so an approval never admits a request the policy refuses.
- Every request, check and listing leaves an audit row (`secret_use`,
  `secret_use_check`, `secret_listing`), naming the agent, the run and the
  person who answers for it. The console does not show those rows yet, so
  the recording does not.

## Settings

| Variable | Default | What it changes |
|---|---|---|
| `PACIFIC_PROFILE` | the current profile | The admin profile setup and teardown run as |
| `PACIFIC_DEMO_AGENT_PROFILE` | `support-bot` | The agent's profile |
| `PACIFIC_DEMO_EGRESS_URL` | your profile's egress, else the hosted one | The agent egress the agent's profile uses |
| `PACIFIC_DEMO_HOME` | `$TMPDIR/pacific-agent-run-demo` | Claude Code's workspace, its session and the minted key's id |
| `PACIFIC_DEMO_CLAUDE_MODEL` | Claude Code's own | The model Claude Code runs |
| `PACIFIC_DEMO_CAST` | `./pacific-agent-run-demo.cast` | Where `record` writes |
| `PACIFIC_DEMO_IDLE_LIMIT` | `2` | The longest pause the recording keeps, in seconds |
| `PACIFIC_DEMO_PAUSE`, `PACIFIC_DEMO_TYPE_DELAY` | `1.2`, `0.025` | The pace of the narration and of the typed commands |
| `PACIFIC_DEMO_OPEN_LINKS` | `1` | `0` leaves the approval link for you to open |
| `PACIFIC_DEMO_NEW_AGENT_KEY` | unset | `1` makes setup ask for the agent's key again |

## Clean up

```bash
demos/agent_run_claude/demo.sh teardown
```

Ends the agent's run, detaches and removes the policy, removes `pacific_api`
from the egress, revokes the key setup minted, removes `support_bot` and the
`support-bot` profile, and deletes Claude Code's workspace.
