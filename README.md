# pacific — the command line for Pacific

Use Pacific to manage access and context for your team and their AI agents
from the command line, over its public API (`/public/v1`).

```bash
uv tool install pacific-cli    # or: pipx install pacific-cli
pacific login                  # sign in to Pacific's cloud in the browser
pacific try                    # upload the sample documents and search them
```

The package is `pacific-cli`; the command it installs is `pacific`. It needs
Python 3.12 or later (`uv tool` and `pipx` fetch one if you need it).

## Profiles: which server, as whom

Out of the box the CLI talks to Pacific's cloud through a built-in `prod`
profile (`https://api.pacific.app`, MCP `https://mcp.pacific.app`), so
`pacific login` works straight after install. A built-in `local` profile
(`http://localhost:5001`, MCP `http://localhost:8001`) points at a
pacific-server running on your machine. Each also names its server's agent
egress (`https://agent-egress.pacific.app`, `http://localhost:5003`), where
`pacific agent-run` sends an agent's requests; for any other server, add it
with `--egress-url`, or set `$PACIFIC_EGRESS_URL`.

```bash
pacific login                           # signs in to prod, the built-in default
pacific profile use local               # a server on this machine
pacific profile use prod                # back to Pacific's cloud
pacific profile add staging --base-url https://pacific.example.com --use   # any other server
pacific profile ls                      # * marks the current profile
pacific profile show                    # what this command would run as, and why
```

A command runs as `--profile`, then `$PACIFIC_PROFILE`, then the current
profile. `$PACIFIC_API_KEY` replaces that profile's credential, and
`$PACIFIC_BASE_URL` stands in for a profile when none is selected, so a CI job
needs no config file. With none of these, it runs as the built-in `prod`
profile; adding a profile named `prod` or `local` replaces the built-in. Profiles live in `$PACIFIC_CLI_CONFIG_DIR`, else
`$XDG_CONFIG_HOME/pacific`, else `~/.config/pacific`: `config.json` holds the
servers and `credentials.json` (mode 0600) the keys and sessions.

## Signing in

- **API key** — `pacific auth set-key` (or `--stdin`). A key carries the scopes
  it was minted with (`documents:write` to upload, `tools:read`/`tools:write`
  for policy, `admin:read`/`admin:write` for dummy users and stored secrets), so
  it is how to give
  a profile less than your full access.
- **Browser** — `pacific login` opens the server's sign-in page and waits
  on a loopback port, as Claude Code does (RFC 8252: discovery, a client
  registered for that one redirect, PKCE S256, the token bound to the public
  API). The session refreshes itself. `--no-browser` prints the link instead.

  `--scope` (repeatable) limits the session to those API scopes, as a key's
  scopes limit it; with none it acts with your full access:

  ```bash
  pacific login --scope documents:write --scope tools:read
  ```

  The server refuses a scope it does not define before you sign in. A server
  whose public API does not take browser sessions (its
  `MCP_BROKER_PUBLIC_API_TOKENS_ENABLED` is off, or it predates broker tokens on
  cloud) answers the CLI's check with a 401; `login` then revokes the session
  and says to use a key.

```bash
pacific whoami                          # who the server says you are, your scopes
                                        # (asks with documents:read)
curl -H "Authorization: Bearer $(pacific auth token)" "$URL/public/v1/documents"
pacific logout                          # revokes the browser sessions (API and MCP)
```

## Trying it, and the sample documents

`pacific try` is the quickstart in one command: it copies the sample documents
into `./pacific-samples` (or `try DIR`), uploads them and waits until they are
searchable, searches them, and prints what to do next. It is safe to rerun:
samples already on disk are reused, and ones already uploaded (same name, no
labels) are skipped, so a rerun only searches again. Only hits in the samples
are shown; when there are none yet, it prints the search to retry once
indexing catches up.

The CLI ships the sample documents docs.pacific.app uses, so the quickstart
needs no files of your own. No sign-in is needed to copy them.

```bash
pacific samples list                    # each file and what it is
pacific samples copy                    # into ./pacific-samples (or: copy DIR)
pacific upload pacific-samples/*.pdf --wait
```

`copy` refuses before writing anything when a sample file is already there;
`--overwrite` replaces it.

## Uploading with policy metadata

```bash
pacific upload deck.pdf memo.docx \
  -l board -l refcode:r100 \
  -a deal_stage=diligence -a region=emea -a region=us \
  --wait                                # until each is searchable; prints its id
pacific upload *.pdf -l demo --skip-existing --wait   # safe to rerun
pacific ls                              # oldest 50, with their labels
pacific ls --limit 200                  # or --all, printed a page at a time
pacific job JOB_ID
```

`--skip-existing` reads the documents you can read once, skips a file already
uploaded with the same name and labels, and stops before sending anything when
a file's name is there with other labels (uploading would make a second copy).
Attributes are not compared: the documents list does not return them. Skipped
files are reported on stderr, so `--json` stays the jobs this run started.

Labels are matched lower-cased as `resource.metadata.labels`; each `--attr`
key as `resource.metadata.<key>` (a key given twice keeps both values). One
file goes to `/ingest`; more go to `/ingest/bulk` in batches of
`$PACIFIC_CLI_UPLOAD_BATCH_SIZE` (100, the server's default cap).

## Policies

```bash
pacific policy apply -f board-readers.yaml --dry-run   # the server's verdict, nothing written
pacific policy apply -f board-readers.yaml             # create, or write the next version
pacific policy ls                                      # --kind agents|services|resource-sets
pacific policy get board-readers > board-readers.json  # edit, then apply it back
pacific principals user --query alice
pacific policy attach board-readers user alice@acme.com
pacific policy attach board-readers group "Investment Committee"
pacific policy attached user alice@acme.com
pacific policy detach board-readers user alice@acme.com
pacific policy me
pacific policy enforcement                             # whether your organization enforces tool calls and documents now
pacific policy simulate --as alice@acme.com                          # what she can search now
pacific policy simulate --as alice@acme.com --candidate restrict.yaml # and after a change
pacific access agent research_bot                      # each connector's tools, and what the policies answer
pacific access user alice@acme.com                     # --json for the server's answer
pacific activity --agent-id research_bot --outcome blocked  # call history, newest first
pacific activity --user-id alice@acme.com --since 2026-11-25T10:00:00Z
```

`simulate` judges documents for a person without writing anything: a sample of
what you can read (or the ones named with `--document PRN`), each allowed or
denied under the active policies and, with `--candidate`, under those plus
PermissionPolicy files you have not applied yet, with the statements that
decided it. `--action` picks the action judged (`document:Search` by default).
It needs an organization administrator and `tools:read`, and refuses agent keys.
Documents are shown by PRN: the documents list does not carry one, so the CLI
cannot put file names beside them.

A policy file is sent as written; the server validates it. A write whose
`metadata.version` is not the latest is refused with the latest version;
`--overwrite` writes on top of it instead. Writing needs an organization
administrator, `tools:write`, and the organization's Policy API switched on
(`access_policy_api_enabled`). Document statements apply to reads only once the
organization's documents mode is `enforce`; `attach` and `attached` say which
surfaces apply now.

`access` shows, for each connector, its tools by what they declare (read,
write, destructive, undeclared), whether a call is allowed now, needs approval
or is refused, and the statements that decided. A member asks about themselves
and the agents they may act as; an administrator about anyone. When the
organization does not enforce tool-call policies yet, it says so and each
decision is what the policies would answer.

`policy enforcement` answers that question on its own, for the organization
you are signed in to: one line for tool calls and one for documents, each
`enforced` or `not enforced`. `--json` prints the two as booleans. The
`Applied now to:` line that `me`, `attach` and `attached` print names the
surfaces policies can apply to; it lists tool calls for every organization, so
read `policy enforcement` to know whether yours enforces them.

`activity` prints the organization's recent tool calls and API calls, newest
first, one per line: when, how it ended, who, what was called, and what decided
it. Filter with `--agent-id`, `--user-id` (an id or an email), `--tool`,
`--outcome` and `--since`; `--internal-tools hidden` leaves out the tools
Pacific's own AI uses to run itself. A page with more after it prints the
cursor to pass back with `--cursor`. `--json` prints the server's reply.

## Schemas

An entity schema is a type Pacific extracts from your documents (a company, a
fund, a loan) and the attributes to read for it. Write one as a file:

```yaml
# company.yaml
entity_type: Company
description: A company we lend to or invest in
attributes:
  - display_name: Net Leverage
    description: Net debt divided by EBITDA, as a multiple
    value_type: multiple
  - display_name: Sector
    description: The industry the company operates in
    value_type: text
```

```bash
pacific schemas apply -f company.yaml        # create Company, or edit it if it exists
pacific schemas list
pacific schemas get Company                  # an id or the entity type's name
pacific schemas get Company --draft          # an attribute edit no FindAll has run yet
pacific schemas history Company              # every saved edit, newest first
```

`apply` creates the type when no schema has that `entity_type`, and otherwise
replaces its description and attributes with the file's. An attribute keeps its
id, and the values already extracted for it, by keeping its `display_name` (in
any case); an attribute the file leaves out is removed, and the server refuses
to remove one a monitor watches. A write starts no extraction: a new type is
inert, and an attribute edit is a draft until a FindAll runs it. A description
edit applies at once. There is no delete; remove a type in the schema editor.
`value_type` is one of the editor's types (`text`, `number`, `multiple`,
`currency`, `percentage`, `date`, `year`, `list`, ...); the server validates the
file. A condition's unit must fit it: "exceeds 6x" needs a `multiple`.

Reading needs `entities:read` and writing `entities:write`. A full-access
browser sign-in holds both. Every command takes `--json` for the server's reply.

## Monitors

A monitor watches an entity type's extracted values for a condition you write
in plain language, and emails its subscribers when a document makes it true.

```bash
pacific monitors preview "Alert when a company's net leverage exceeds 6x"   # nothing is stored
pacific monitors create "Alert when a company's net leverage exceeds 6x" \
  --name "Leverage over 6x" --subscriber analyst@example.com --severity HIGH
pacific monitors list
pacific monitors get MONITOR_ID
pacific monitors events MONITOR_ID --since 2026-12-01   # the times it fired, newest first
pacific monitors subscribe MONITOR_ID --subscriber pm@example.com
pacific monitors delete MONITOR_ID
```

The server compiles the condition into typed conditions on an entity type, and
adds an attribute to the type when the condition names one it lacks; `preview`
shows the type, conditions and attributes a create would use, without writing.
To pin what it chose, pass the preview's ids to `create` with
`--entity-schema-id` and `--entity-id`, or watch a FindAll's entities with
`--findall-id`. `--disabled` creates it switched off.

Reading needs `monitors:read`, and `preview` needs `entities:read` as well,
because it reads the entity types and entities a create would use. `create` and
`delete` need `monitors:write` and `entities:write`, because a monitor can add an
attribute to its type; `subscribe` needs `monitors:write`. Each write scope
includes its read, so this covers every monitor command:

```bash
pacific login --scope monitors:write --scope entities:write
pacific keys create -s monitors:write -s entities:write --name "demo" --expires 7d
```

## Connectors

See the connectors you can use, connect one, and ask for or set who may.

```bash
pacific connectors list                 # where each stands for you: tools (MCP) and indexing
pacific connectors list --connected     # only the ones you have connected
pacific connectors show google-drive    # one connector, and what to do to use it
pacific connectors connect gmail --purpose MCP --reason "Summarize my inbox"
pacific connectors requests
pacific connectors cancel REQUEST_ID
pacific connectors ask-admin linear --purpose MCP --reason "Triage my issues"
pacific connectors allow linear --for MCP   # admins: MCP, INDEXED, BOTH or OFF
```

An admin's list is every connector they can add for the organization; a
member's is the ones whose tools they can get: allowed by an admin, or added
by their own connect. `show` answers for any
connector, listed or not. `connect` prints the links to consent at; pass
`--work-id` with the same id to retry the same work. `allow` leaves who the
connector is open to as it is.

Listing needs `tools:read`; `connect`, `cancel`, `ask-admin` and `allow` need
`tools:write`, which includes it:

```bash
pacific login --scope tools:write
```

## Searching, and acting as an agent

```bash
pacific search "board deck budget"                       # as you
pacific login --mcp                                      # once: sign in to the MCP endpoint
pacific agents list                                      # who you may act as
pacific search "board deck budget" --as demo_reader
pacific search "board deck budget" --as demo_reader --json   # files, best first
```

As you, `search` calls the public API's `/search/content` with the profile's
key or browser session. As an agent, it calls the same search as the MCP tool
`search_content`, through a separate sign-in to the profile's MCP endpoint
(`--mcp-url`; the built-in `prod` profile has `https://mcp.pacific.app`), and the agent's
rules decide what it finds. Approving that sign-in accepts the server's MCP
terms of service, as connecting any MCP client does.

A person's session acts as an agent one call at a time: each call names the
agent in `pacific__acting_as`, and a call that names none runs as you. The CLI
adds it to every call it makes with `--as`, so none can leave it out.
The first search as an agent (and the first after an approval lapses) prints
an approval link and opens it; the CLI waits until you approve, up to
`$PACIFIC_CLI_AGENT_APPROVAL_TIMEOUT` (ten minutes), then runs the search.
Approvals are kept per MCP client: approving an agent for the CLI does not
approve it for Claude Code. An agent is created with `pacific policy apply` on
an `Agent` file; `--json` from `search` names the files that answered, best
match first, which is what a script checks.

## Dummy users

Test members to try policies on, for an organization administrator: create
one, attach policies to it or grant it what a real member would get, test
through an agent that acts as it, then remove it.

```bash
pacific admin dummy-users create "Test Analyst"          # test-analyst-<suffix>@your-domain
pacific admin dummy-users create "Test Banker" --email banker --json
pacific admin dummy-users list
pacific policy attach board-readers user "Test Analyst"
pacific admin dummy-users remove "Test Analyst"          # an id, email or name
pacific admin dummy-users remove --all
```

A dummy user is a member with no access of its own and no way to sign in,
listed only to administrators. Its address is the `--email` local part (by
default the name, lower-cased with dashes), a random suffix and your
organization's domain. Creating one again with the same name and local part
returns the same dummy user, so a setup script can rerun; an organization holds
at most 50.

The server checks that you are a current administrator on every call and
refuses agent keys. Listing needs `admin:read`, and creating and removing
`admin:write` (which includes `admin:read`). A full-access browser sign-in
holds both; a key or a scoped sign-in holds them only if it named them:

```bash
pacific login --scope admin:write --scope tools:write
pacific keys create -s admin:write -s tools:write --name "policy tests" --expires 7d
```

## Secrets for agents

A credential your agents use without holding it, for an organization
administrator. Store it once; a policy names it as `prn:secret:NAME`; the server
attaches it to the requests of an agent run that policy allows, and only to the
addresses you listed. The agent never holds it.

```bash
pacific admin agent-secrets put crm_key --destination api.crm.example   # asks for the value, hidden
pacific admin agent-secrets put billing --form header --header X-Api-Key \
    --destination billing.example:8443
pass show crm/client-secret | pacific admin agent-secrets put crm_oauth \
    --form client_credentials --client-id pacific-agents \
    --token-url https://login.crm.example/oauth/token \
    --destination api.crm.example --value-stdin
pacific admin agent-secrets remove crm_key
```

The value is typed at a hidden prompt (twice) or piped in with `--value-stdin`.
It is never an argument, so it is in no shell history and no process list, and
the CLI prints it nowhere. `--form` says how it is attached: `bearer` (the
default) as `Authorization: Bearer`, `header` in a header you name, `basic` as a
user name's password, `client_credentials` as an OAuth client secret the server
exchanges for the access token it sends. `--destination` is every address it may
ever be sent to, whatever a policy allows; `--expires-at` is when it stops being
usable.

Nothing reads a stored value back, and there is no command that lists what is
stored: keep the names you use where your policies are. `put` on a name that is
taken replaces it (value, form and addresses together) and says `Replaced`;
`remove` deletes it at once, and it cannot be recovered. Agent runs see either
change within about a minute.

Both commands need `admin:write` and a current administrator, and refuse agent
keys, as the dummy-user commands do. A server that is not set up to store
secrets answers `503 secret_store_unavailable` and stores nothing.

## Running as an agent, with a stored secret

What an agent's own process does, from the command line: prove which agent
identity a run is, and have a stored secret attached to a request without ever
holding it.

```bash
export PACIFIC_API_KEY=...                    # the agent identity's own key, not yours
pacific agent-run identity                    # who the agent egress takes this run to be
pacific agent-run request GET https://api.crm.example/v1/accounts --secret crm_key
pacific agent-run request POST https://api.crm.example/v1/notes -s crm_key \
    -H Accept:application/json --json-body '{"account": "acme", "note": "renewal call"}'
```

Each command is one run. It makes a key pair that stays in the process, trades
the agent identity's key for an identity token bound to that key pair (good
for fifteen minutes, and useless without the key pair), and signs a proof for
each request it sends the profile's agent egress. The proof names the exact
request and is accepted once. The agent identity's key itself is never sent to
the egress.

`request` asks the egress to send METHOD URL with the secret attached. The
egress does that only when all of these hold, checked in this order:

1. The organization's policy mode is `enforce` (`pacific policy enforcement`).
2. A policy attached to the agent identity allows `secret:Use` on
   `prn:secret:NAME` for this host, method and path.
3. The secret is stored, has not lapsed, and lists the address
   (`pacific admin agent-secrets put NAME --destination HOST`).
4. The address is a public `https://` one.

The outside system's reply prints on stdout and nothing else does, so it
pipes; the run, the request and the reply's status go to stderr. A refusal
exits non-zero with the check that refused it and the command that fixes it,
and the secret was sent nowhere. A reply that echoes the secret back is
withheld (`reply_withheld`). When a policy holds a use for approval, the
command prints the approval link, waits for the person who answers for the
agent identity (up to `$PACIFIC_CLI_AGENT_RUN_APPROVAL_TIMEOUT`, five
minutes), then sends the request again.

A run starts only from an agent identity's own key that a person owns: that
person answers for the run. Your own key or browser session is refused
(`agent_run_needs_agent_key`). Keep the key off your own profile, in
`$PACIFIC_API_KEY` for these commands or on a profile of its own:

```bash
pacific profile add crm-agent --base-url https://api.pacific.app \
    --egress-url https://agent-egress.pacific.app
pacific -p crm-agent auth set-key --stdin     # paste the key, then Ctrl-D
pacific -p crm-agent agent-run identity
```

[demos/agent_secret](demos/agent_secret/) walks the whole way through: an
agent identity, a stored secret, the policy that allows its use, and a request
that arrives at an outside API with the secret attached.

## API keys

```bash
pacific keys create -s documents:write -s tools:read --name "CI deploy" --expires 90d
pacific keys ls                         # without their values
pacific keys revoke api_key_...
```

`create` prints the key's value once, on stdout, so it can be piped straight
into another profile (`... | pacific -p ci auth set-key --stdin`). A key's
scopes must be within the session that creates it, and lifetimes are a fixed
menu: `30m`, `7d`, `30d`, `90d`, `1y`, `never`.

Keys are managed only from a browser sign-in that asked for `keys:manage`:
never with a key (so a leaked key cannot mint its own replacements), never
with a session that did not ask, and `create` and `rotate` only within the
server's fresh-sign-in window (five minutes by default). Full access does not
include `keys:manage`, but a sign-in asking for `keys:manage` alone has full
access besides. Each command tries the
profile's own browser session first; when the server refuses it for one of
those reasons, or the profile holds an API key, the command signs you in once
asking for `keys:manage` alone, makes the request, and revokes that sign-in.
To keep a session that may list and revoke without signing in each time:

```bash
pacific login --scope keys:manage
```

## Old command names

Commands renamed to short top-level verbs keep their old names as hidden
aliases: they run the same command but are left out of `--help`.

| Old | New |
|---|---|
| `auth login`, `auth logout`, `auth status` | `login`, `logout`, `whoami` |
| `documents upload`, `documents list`, `documents job` | `upload`, `ls`, `job` |
| `policy access`, `policy calls`, `policy principals` | `access`, `activity`, `principals` |
| `policy list`, `policy delete` | `policy ls`, `policy rm` |
| `keys list`, `profile list`, `profile remove` | `keys ls`, `profile ls`, `profile rm` |
| `search --as-agent` | `search --as` |

## Developing

```bash
uv sync
uv run pytest                           # tests sit beside the code as *_test.py
uv run ruff format src && uv run ruff check src
uv run pyrefly check
```

`src/pacific_cli/contract_test.py` holds every model the CLI parses a response
with to that route's schema in `openapi/public_api_openapi.json`: the part of
the server's published public API document this CLI calls. Refresh it from the
full document with `python scripts/trim_openapi.py <public_api_openapi.json>`.
A server change that renames a field, adds an enum member or wraps a response
then fails it.

## Releasing

Push a `vX.Y.Z` tag matching `pyproject.toml`'s version and the `release`
workflow publishes it to PyPI. [RELEASING.md](RELEASING.md) has the steps.
