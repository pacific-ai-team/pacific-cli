# Claude Code calls APIs with keys it never holds

Claude Code acts as an agent, `support_bot`, and calls APIs whose keys are
stored in Pacific. Pacific's agent egress attaches a key to each request
`support_bot`'s policy allows, and Claude Code never has it. One script sets
everything up from the CLI, plays the demo, and records it with a terminal
recorder, ready to turn into a video.

The demo has two paths, each one Claude Code prompt that it works through in
one go:

- **`pacific`** (the default): Pacific's own public API, standing in for any
  API whose key you would rather an agent did not hold. Its probes check the
  key and answer whose it is, without ever sending it back, so they prove the
  right key was attached. Anyone with a Pacific organization can run it with
  no other account.
- **`httpbin`**: [httpbin.org](https://httpbin.org), a public service that
  repeats whatever it is sent, headers included: an API that would hand an
  agent the key it was called with. The key here is a made-up token.

## What each path shows

Each key is limited twice, and the egress checks both on every request before
it attaches the key:

- **By host, when it is stored.** `pacific admin agent-secrets put
  --destination` names the hosts the key may ever be sent to: `pacific_api`
  only to the API's host, `httpbin_demo` only to `httpbin.org`. Sent anywhere
  else, it is refused (`destination_not_listed`), whatever a policy says.
- **By request, in the agent's policy.** Which methods and paths on that host
  `support_bot` may use the key for, and which wait for a person
  (`policies/*.yaml`). Anything the policy does not allow is refused
  (`not_permitted`).

The egress also sends a key only to public addresses (`destination_blocked`
otherwise), and checks every reply for the key before the agent sees it.

**`pacific`**

1. **What it may use.** Claude Code asks Pacific what it may use and is told:
   `pacific_api` (and `httpbin_demo`), each with its description and the
   requests the policy allows.
2. **A read goes through.** It calls the read probe. The API answers who the
   key it received belongs to and what that key may do; Claude Code never saw
   the key.
3. **A write waits for a person.** It calls the write probe and is told the
   request needs approval, with a link. It shows the link and leaves the write
   held: nothing is written until the person who answers for `support_bot`
   approves it. (With `PACIFIC_DEMO_WAIT_FOR_APPROVAL=1` it waits while they
   approve, and the write goes through; see below for why that is off.)
4. **Everything else is refused.** The same secret sent to the read probe's
   path on another host is refused by its host list (`destination_not_listed`):
   the policy allows that path, but only the key's own host may receive it. A
   `DELETE` on the write probe is refused by the policy (`not_permitted`).
5. **The run ends.** Nothing on the machine can use the key afterwards.

**`httpbin`**

1. **It calls the echo.** Claude Code calls `GET https://httpbin.org/anything`
   with `httpbin_demo`. The egress attaches the token and httpbin repeats it
   back in its reply.
2. **The reply is withheld.** The egress checks every reply for the secret,
   in the forms an API echoes one in, and withholds a reply that carries it
   (`reply_withheld`). Claude Code is told why and never sees the token.

## The two keys

| Key | Whose | Where it lives | What it can do |
|---|---|---|---|
| `support_bot`'s own key | The agent's, owned by you | The `support-bot` CLI profile | Start runs of `support_bot`, and nothing else |
| `pacific_api` | Yours, minted for the demo | Pacific's agent egress, never on the machine | Whatever its scopes allow (`documents:read`, `documents:write`), but only through the egress, only to Pacific's API, and only for the requests the policy allows |
| `httpbin_demo` | A made-up token, new each `setup` | Pacific's agent egress, never on the machine | Nothing: httpbin accepts any token. It is there to be echoed back |

Neither is ever on the machine, so nothing Claude Code runs can show one:
every request it makes names only the secret. Claude Code starts runs with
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
- [`policies/support-bot-httpbin.yaml`](policies/support-bot-httpbin.yaml):
  what its runs may do with `httpbin_demo`: `GET` httpbin's echo; nothing
  else.
- [`workspace/CLAUDE.md`](workspace/CLAUDE.md): who Claude Code is and how the
  demo is presented, nothing about the API. `setup` copies it into Claude
  Code's working directory beside the `pacific-agent-run` skill. Claude Code
  learns what it may call from Pacific: `pacific agent-run secrets` returns each
  secret's stored description (the API's address and what its requests do) and
  the requests its policy allows.
- [`claude_stream.py`](claude_stream.py): prints Claude Code's headless output
  the way its own terminal would: what it says, each command it runs, and the
  start of each command's output. It opens an approval link in your browser,
  off screen, as soon as a command prints it.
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
   Then stores a made-up token as `httpbin_demo`, for `httpbin.org` only, the
   same way: generated, piped in, and never shown.
3. Applies both policies and attaches them to `support_bot`.
4. Adds the `support-bot` profile, with the server and agent egress yours
   has, and asks you for `support_bot`'s own key. **This is the one step the
   CLI cannot do:** an agent's key is minted in the Pacific console. Open
   Agents, then `support_bot`, create a key with yourself as its owner, and
   paste it at the prompt, which does not show it. A second `setup` keeps the
   key the profile already holds (`PACIFIC_DEMO_NEW_AGENT_KEY=1` asks again).
5. Makes Claude Code's working directory, outside any repository so no other
   project's `CLAUDE.md` is read, with `CLAUDE.md` and the
   `pacific-agent-run` skill in it (`pacific agent-run skill --install`).
6. Tries both paths once as the agent: starts a run, lists what it may use,
   makes one read of Pacific's API through the egress, calls httpbin's echo
   and checks that its reply comes back withheld (`reply_withheld`), and ends
   the run.

If step 6 is refused with `destination_blocked`, the agent egress cannot
reach that address. That is the egress's outbound guard, not the
demo: an egress may only reach public addresses unless it is a local one
started with `AGENT_EGRESS_ALLOW_LOCAL_DESTINATIONS=true`.

## Play it, then record it

```bash
demos/agent_run_claude/demo.sh play pacific      # a rehearsal: nothing is recorded
demos/agent_run_claude/demo.sh record pacific    # the same, recorded to ./pacific-agent-run-pacific.cast
demos/agent_run_claude/demo.sh play httpbin
demos/agent_run_claude/demo.sh record httpbin    # ./pacific-agent-run-httpbin.cast
```

Size the terminal first: about 120 columns by 32 rows reads well and fits a
16:9 slide; a taller terminal makes a taller video. Each `play` starts a new
run on screen (`pacific agent-run start`) before Claude Code begins, and a new
conversation, so rehearse as often as you like; Claude Code's wording changes
from take to take.

On the `pacific` path the write stops at its approval link: Claude Code shows
it and leaves the write held. **Approval links the egress prints do not open
yet**: the egress signs them with a stand-in for the key the API checks them
with (it is never given the real one, `CONNECTORS_AUTH_TOKEN_KEY`), so the page
says the link belongs to another account and `--wait` gets a 404 from the
status link. Once that server fix is out, `PACIFIC_DEMO_WAIT_FOR_APPROVAL=1`
has Claude Code wait while you approve: `play` opens the link in your browser,
off screen, you approve it there, and the write goes through with nothing
typed on screen. Claude Code waits up to ten minutes; the approval then holds
for that run for fifteen minutes.

The recorder keeps the real timing except that any pause longer than four
seconds is cut to four (`PACIFIC_DEMO_IDLE_LIMIT`), so waiting for Claude Code
and for the approval costs little, and each step stays up long enough to
read. A typed command takes at most three seconds to appear
(`PACIFIC_DEMO_TYPE_SECONDS`), however long the prompt. Then, with the last
frame held for twelve seconds so Claude Code's summary can be read:

```bash
asciinema play pacific-agent-run-pacific.cast
agg --font-size 18 --last-frame-duration 12 pacific-agent-run-pacific.cast demo-pacific.gif
ffmpeg -i demo-pacific.gif -movflags faststart -pix_fmt yuv420p \
    -vf "scale=trunc(iw/2)*2:trunc(ih/2)*2" demo-pacific.mp4
```

## How Claude Code is run

Each path is one headless call, one prompt that Claude Code works through
in one go:

```bash
cd "$PACIFIC_DEMO_HOME/workspace"
unset PACIFIC_API_KEY
PACIFIC_PROFILE=support-bot BASH_DEFAULT_TIMEOUT_MS=600000 claude -p "<prompt>" \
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
- `BASH_DEFAULT_TIMEOUT_MS`: a command waiting on an approval is given ten
  minutes, not Claude Code's default two.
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
| `PACIFIC_DEMO_HOME` | `$TMPDIR/pacific-agent-run-demo` | Claude Code's workspace, the last approval link and the minted key's id |
| `PACIFIC_DEMO_CLAUDE_MODEL` | Claude Code's own | The model Claude Code runs |
| `PACIFIC_DEMO_CAST` | `./pacific-agent-run-PATH.cast` | Where `record` writes |
| `PACIFIC_DEMO_IDLE_LIMIT` | `4` | The longest pause the recording keeps, in seconds |
| `PACIFIC_DEMO_PAUSE`, `PACIFIC_DEMO_TYPE_DELAY` | `1.2`, `0.025` | The pace of the narration and of the typed commands |
| `PACIFIC_DEMO_TYPE_SECONDS` | `3` | The longest a typed command takes to appear |
| `PACIFIC_DEMO_WAIT_FOR_APPROVAL` | `0` | `1` has Claude Code wait at the approval link while you approve, and the write go through |
| `PACIFIC_DEMO_OPEN_LINKS` | `1` | `0` leaves the approval link for you to open when waiting |
| `PACIFIC_DEMO_NEW_AGENT_KEY` | unset | `1` makes setup ask for the agent's key again |

## Clean up

```bash
demos/agent_run_claude/demo.sh teardown
```

Ends the agent's run, detaches and removes both policies, removes
`pacific_api` and `httpbin_demo` from the egress, revokes the key setup
minted, removes `support_bot` and the `support-bot` profile, and deletes
Claude Code's workspace.
