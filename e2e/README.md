# End-to-end: the real CLI against a live server

`policy_journey_test.py` runs the installed `pacific` command, in subprocesses,
against a running pacific-server. It is one ordered journey: list each kind,
dry-run an Agent (nothing written), apply it, reapply it unchanged (no new
version), put it in a PrincipalSet with a PermissionPolicy attached, grant the
agent one Pacific tool its default allowlist leaves out through an inline
statement (its effective access changes), write from the stale version (409
`version_conflict`), and find each write in `policy changes` under the request
id the CLI printed, the inline grant labelled `widening`. The same request id
finds the write's Observe entry (`pacific activity`): the person who wrote, no
agent, no initiating person. A search made with the key finds its own entry,
judged at the policy revision `pacific access` reports (or none, when no policy
decided it). It deletes everything it wrote, all named `e2e-<run>`.

A second test compares that policy-API edit with the equivalent settings edit
on a twin agent, and runs only with a browser session (below). Each agent gets
a key owned by the fixture's person, held for their approval and approved; then
one agent is widened through the policy API and the other through the settings
route. Both come to the same effective decision, both writes are `widening` in
the history, both agents' `permission_revision` moves with no live grant left,
and each key's approval no longer covers its next call, which is held again.
That call's Observe entry names the agent, the person it ran as, the key's
owner as the initiating person, and the revision it was judged at.

Steps the CLI has no command for are raw HTTP through the CLI's own client.

`uv run pytest` does not collect it. It runs only when asked for, and is
skipped when neither variable below is set. With only one set it fails.

## What it needs

| Variable | Value |
| --- | --- |
| `PACIFIC_CLI_E2E_BASE_URL` | The server's API. `http://localhost:5001` for a pacific-server on this machine (`make run-all`), or a deployed pacific-server (a review stack or staging). |
| `PACIFIC_CLI_E2E_API_KEY` | A personal API key (`pacific_sk_...`). Not an agent key and not a browser session. |

The key's person, and the organization it belongs to, must be:

- an administrator of the organization (`pacific policy me` says `admin: yes`),
- in an organization made for this run, or one where `e2e-*` objects may come
  and go,
- with the Policy API on: the organization-scoped feature flag
  `access_policy_api_enabled`. Without it every policy route answers 404.

Nothing else for the journey: it calls no browser-only route. Creating the agent accepts the Pacific MCP terms for the key's person,
which the journey does with `--accept-mcp-terms`.

Make the key once from a browser sign-in on the same server:

```bash
pacific -p local login
pacific -p local keys create --name "CLI e2e" --expires 7d
```

### The settings comparison

`PACIFIC_CLI_E2E_SESSION_TOKEN`, a browser-session access token of the same
person, runs the second test; without it that test is skipped. A personal API
key cannot call the settings route the Site saves an agent through, nor mint an
agent key or approve one: those take a browser session, and the first two one
signed in within the last five minutes. So it is for a run by hand, right after
signing in, not for CI.

## Server routes it assumes

| Step | Route |
| --- | --- |
| Policy writes, reads, versions | `PUT`/`GET /public/v1/policy/{kind}/{name}`, `.../versions` |
| Change history | `GET /public/v1/policy/changes` (`pacific policy changes`) |
| Effective decision | `GET /public/v1/policy/principals/{kind}/{id}/effective-access` (`pacific access`) |
| Observe entry | `GET /public/v1/policy/calls` (`pacific activity`) |
| A tool call with the key | `POST /public/v1/search/content` |
| Settings edit (session) | `GET /v1/agent-identities`, `PATCH /v1/agent-identities/{id}` |
| Agent key (session) | `POST /v1/agent-identities/{id}/keys` |
| Key approval (session) | `POST /v1/agent-assumptions/key-approvals/{link}/approve` |

## Run it

```bash
PACIFIC_CLI_E2E_BASE_URL=http://localhost:5001 \
PACIFIC_CLI_E2E_API_KEY="$(cat path/to/key)" \
uv run pytest e2e -v
```

The key reaches each command through `PACIFIC_API_KEY` only, every command runs
with its own empty config directory, and each command's output is checked
never to contain the key. A failure prints the output with the key blanked.

## In CI

`.github/workflows/e2e.yml` runs it by hand (`workflow_dispatch`, with an
optional server) and on a pull request when the repository holds both
secrets, `PACIFIC_CLI_E2E_BASE_URL` and `PACIFIC_CLI_E2E_API_KEY`. A fork's pull
request never sees them and skips.
