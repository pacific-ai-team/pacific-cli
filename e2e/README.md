# End-to-end: the real CLI against a live server

`policy_journey_test.py` runs the installed `pacific` command, in subprocesses,
against a running pacific-server. It is one ordered journey: list each kind,
dry-run an Agent (nothing written), apply it, reapply it unchanged (no new
version), put it in a PrincipalSet with a PermissionPolicy attached, change
one of the agent's inline grants, write from the stale version (409
`version_conflict`), and find each write in `policy changes` under the request
id the CLI printed. It deletes everything it wrote, all named `e2e-<run>`.

`uv run pytest` does not collect it. It runs only when asked for, and is
skipped when neither variable below is set. With only one set it fails.

## What it needs

| Variable | Value |
| --- | --- |
| `PACIFIC_CLI_E2E_BASE_URL` | The server's API. `http://localhost:5001` for a pacific-server on this machine (`make run-all`), or a review stack of the paired pacific-server build. |
| `PACIFIC_CLI_E2E_API_KEY` | A personal API key (`pacific_sk_...`). Not an agent key and not a browser session. |

The key's person, and the organization it belongs to, must be:

- an administrator of the organization (`pacific policy me` says `admin: yes`),
- in an organization made for this run, or one where `e2e-*` objects may come
  and go,
- with the Policy API on: the organization-scoped feature flag
  `access_policy_api_enabled`. Without it every policy route answers 404.

Nothing else. No browser session is used: the journey calls no browser-only
route. Creating the agent accepts the Pacific MCP terms for the key's person,
which the journey does with `--accept-mcp-terms`.

Make the key once from a browser sign-in on the same server:

```bash
pacific -p local login
pacific -p local keys create --name "CLI e2e" --expires 7d
```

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
