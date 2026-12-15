# Agent run demo

An agent reads an account from a CRM. The CRM's key is stored in Pacific, and
the agent never holds it: each run of the agent proves which agent it is with
a key pair made where it runs, and asks Pacific's agent egress to make the
request. The egress checks the proof, asks the organization's policy, attaches
the key, and returns the CRM's reply.

The demo has four parts: the set-up an administrator does once, a run
beginning, one request, and what each thing an attacker could take is worth.
Every command is `pacific agent-run`; the main README's
[Act as an agent run](../../README.md#act-as-an-agent-run) is the reference.

## The agent and the policy

- [`agents/agent.yaml`](agents/agent.yaml) creates `crm_reader`. It acts as the
  admin running the demo and only that admin may use it, which is also what
  lets that admin own a key for it.
- [`policies/crm-reads.yaml`](policies/crm-reads.yaml) lets the agent have the
  stored secret `crm_key` attached to a `GET`, and to nothing else.
- [`policies/crm-reads.approve-deletes.yaml`](policies/crm-reads.approve-deletes.yaml)
  is the edit: the same policy, plus a `DELETE` once the person who answers
  for the run has approved it.

The agent file holds the placeholder `{{ADMIN}}` where the admin's Pacific
user id goes; the server takes a user id there, not an email.

## Set-up

An administrator does this once, signed in as themselves (`pacific login`).
`api.crm.example` stands for the system the key is for;
[On your own machine](#on-your-own-machine) runs the same demo against a
pacific-server and a stand-in CRM on loopback.

1. **The organization enforces policies.** A secret is used only where a
   policy decides it, so an organization that does not enforce them uses none
   (`not_enforcing`).

   ```bash
   pacific policy enforcement            # tool calls: enforced
   ```

2. **The agent**, with you as the person it acts as:

   ```bash
   ADMIN=$(pacific whoami | awk '$1 == "user:" { print $2 }')
   sed "s/{{ADMIN}}/$ADMIN/g" demos/agent_run/agents/agent.yaml > /tmp/crm_reader.yaml
   pacific policy apply -f /tmp/crm_reader.yaml --accept-mcp-terms
   ```

3. **The agent's own API key, owned by a person.** In the Pacific console,
   open `crm_reader` and create a key for it with yourself as its owner (the
   console calls `POST /v1/agent-identities/{agent id}/keys`; the CLI mints no
   agent keys). The owner is the person who answers for every run the key
   starts. Keep the key in a profile of its own, so that nothing you run as
   the agent runs as you:

   ```bash
   pacific profile add crm-agent --base-url https://api.pacific.app \
       --egress-url https://agent-egress.pacific.app
   pacific -p crm-agent auth set-key     # paste the agent's key at the prompt
   ```

4. **The secret**, every address it may ever be sent to, and what an agent
   needs to know of it:

   ```bash
   pacific admin agent-secrets put crm_key --destination api.crm.example \
       --description "Acme's CRM: accounts and contacts" \
       --docs-url https://docs.crm.example/api
   ```

   The description and the link are for the agent. A run that may use the
   secret is shown both, and never the value.

5. **The policy**, attached to the agent. To see the refusal first, leave the
   `attach` until after the first request below.

   ```bash
   pacific policy apply -f demos/agent_run/policies/crm-reads.yaml
   pacific policy attach crm-reads agent crm_reader
   ```

   `apply` reports `secret:Use` under `unenforced_actions`. That report is
   about tool calls and documents; the egress is what applies `secret:Use`, as
   the refusal before the attach and the reply after it show.

## A run begins

```console
$ pacific -p crm-agent agent-run start
Started an agent run.
workload:        wimse://pacific.app/organizations/<organization id>/agents/<agent id>/runs/fLNL5ONst8rQrWztIPPRLijeU00w7mXu8MQZbDZ_DF8
run id:          fLNL5ONst8rQrWztIPPRLijeU00w7mXu8MQZbDZ_DF8
organization:    <organization id>
agent:           <agent id>
answers for it:  <your user id>
acting user:     <your user id>
issued by:       https://api.pacific.app (key agent-run-identity-v1)
issued:          2026-12-10 23:05:44 UTC
expires:         2026-12-10 23:20:44 UTC
api:             https://api.pacific.app
egress:          https://agent-egress.pacific.app
run file:        ~/.config/pacific/agent-runs/crm-agent.json (owner-only; it holds the run's private key)
```

`start` made an Ed25519 key pair on this machine and sent the public half,
with the agent's key, to the API. The API answered with an identity token: a
signed statement that this public key is one run of `crm_reader`, in this
organization, with you answering for it, for fifteen minutes. The run id is
the public key's thumbprint, so the name of the run is the key itself.

The private key went into the run file and nowhere else. The agent's key was
used for that one request; nothing sends it to the egress.

```bash
pacific -p crm-agent agent-run show      # the same, read back from the run file, and the token's claims
pacific -p crm-agent agent-run whoami    # who the egress takes the run to be
```

`show` tells you what the run claims. `whoami` tells you what the egress
established from the token and a proof: the same organization, agent, run and
accountable person, or a refusal.

## What the run may use

Before the policy is attached, the run is told of no secret at all, though
one is stored:

```console
$ pacific -p crm-agent agent-run secrets
No stored secret is this run's to use.
```

Attach the policy (step 5) and ask again:

```console
$ pacific -p crm-agent agent-run secrets
crm_key: Acme's CRM: accounts and contacts
  docs      https://docs.crm.example/api
  sent as   bearer
  api.crm.example
    GET /
```

The egress built that answer for this run. It read the secret's name out of
the organization's policies, looked the secret up, and asked the policy, as
this run, whether each kind of request to each of its addresses is allowed.
Another agent in the same organization is told nothing of `crm_key`. This is
how an agent finds out which APIs it may call: it asks, and it is told what
it can use and nothing else.

## One request

Before the policy is attached, the agent may not use the secret, and nothing
is sent to the CRM:

```console
$ pacific -p crm-agent agent-run curl --secret crm_key https://api.crm.example/v1/accounts/acme
not_permitted: No policy allows this agent to use that secret for this request.
```

Attach the policy (step 5) and ask again:

```console
$ pacific -p crm-agent agent-run curl --secret crm_key https://api.crm.example/v1/accounts/acme
{"account": "acme"}
```

The CRM received `Authorization: Bearer <the stored key>`. The run sent the
egress a name, a method and an address; what came back is the CRM's reply,
which the egress searches for the key before the run sees any of it.

The policy and the secret each still refuse what they do not allow:

```console
$ pacific -p crm-agent agent-run curl --secret crm_key -X DELETE https://api.crm.example/v1/accounts/acme
not_permitted: No policy allows this agent to use that secret for this request.
$ pacific -p crm-agent agent-run curl --secret crm_key https://elsewhere.example/v1/accounts
destination_not_listed: That secret is not one that may be sent to this address.
```

A refusal exits 1. With `--json` it is one document on stdout, for a script:

```json
{
  "refused": {
    "http_status": 403,
    "error_code": "not_permitted",
    "message": "No policy allows this agent to use that secret for this request.",
    "approval": null
  }
}
```

A request can be asked about without being made. `--dry-run` has the egress
check it as it would a use and send nothing:

```console
$ pacific -p crm-agent agent-run curl --secret crm_key https://api.crm.example/v1/accounts/acme --dry-run
allowed: the egress would send GET https://api.crm.example/v1/accounts/acme with crm_key.
$ pacific -p crm-agent agent-run curl --secret crm_key -X DELETE https://api.crm.example/v1/accounts/acme --dry-run
not_permitted: No policy allows this agent to use that secret for this request.
```

### A request a person approves

Edit the policy so that a `DELETE` waits for you:

```bash
pacific policy apply -f demos/agent_run/policies/crm-reads.approve-deletes.yaml --overwrite
```

The run is told so before it tries, and nobody is asked yet:

```console
$ pacific -p crm-agent agent-run secrets
crm_key: Acme's CRM: accounts and contacts
  docs      https://docs.crm.example/api
  sent as   bearer
  api.crm.example
    GET /
    DELETE /  (needs approval)
$ pacific -p crm-agent agent-run curl --secret crm_key -X DELETE https://api.crm.example/v1/accounts/acme --dry-run
needs_approval: the egress would hold DELETE https://api.crm.example/v1/accounts/acme until the person who answers for this run approves it. Sending it is what asks them; `--wait` then sees it through.
```

Sending it is what asks:

```console
$ pacific -p crm-agent agent-run curl --secret crm_key -X DELETE https://api.crm.example/v1/accounts/acme --wait
needs_approval: A policy holds this use until the person who answers for this agent approves it. They decide at the approval link; then send the same request again.
The person who answers for this run decides at:

  https://<your Pacific app>/approvals/requests/<token>

Approved; sending the request again.
{"deleted": "acme"}
```

Open the link signed in as the key's owner and approve with a reason. The
command waits for the decision (ten minutes at most), then asks again with a
new proof. Without `--wait` it exits 1 with the same link. The approval is for
that run: start another and it is asked on its own.

## Hand it to an AI agent

The commands are enough for a person. An agent also needs to be told when to
reach for them and what each answer means, and that is a skill:

```bash
pacific -p crm-agent agent-run skill              # print it, to paste into any agent's instructions
pacific -p crm-agent agent-run skill --install    # or write it where Claude Code reads a project's skills
```

`--install` writes `.claude/skills/pacific-agent-run/SKILL.md` under the
current directory. With it, an agent asked to "look up Acme in the CRM" runs
`secrets` to see what it may call, checks a request that changes something
before it makes it, and shows you the approval link when a policy holds one.
It is never given a key, and the skill tells it not to ask for one.

## What an attacker gets

**The identity token** (`show --token` prints it). It is not a bearer token.
The egress refuses it alone with `proof_missing`, and a proof for it can only
be signed with the private key it names.

**A whole request, token and proof together.** `proof` prints exactly that:

```bash
pacific -p crm-agent agent-run proof GET /v1/identity --curl > request.sh
sh request.sh        # 200: the egress says who the run is
sh request.sh        # 401 proof_replayed: it took that proof once
```

Sent first by the attacker, it works once, for the request it was signed for
and nothing else: a proof names its method, address, query and body, and lasts
a minute. Change any of them and the egress answers `proof_method`,
`proof_audience`, `proof_query` or `proof_body`; wait and it answers
`proof_expired`.

**The run file.** This is the run: its private key and its token. Whoever
reads it can act as this run until the token lapses, fifteen minutes at most,
and cannot renew it, because renewing takes the agent's key. It is mode 0600
in a directory only you can open, and `pacific agent-run end` deletes it.

**The agent's API key.** This is the credential to guard. With it someone can
start runs of this agent, and only that: each run does what the agent's
policies allow, and every use of a secret is recorded with the agent, the run
and the person who answers for the key. A revoked key starts and renews
nothing, so the runs it began end within fifteen minutes.

**The secret.** It is not on this machine to take. No command reads a stored
value back, the egress attaches it on its side and sends it only to the
addresses it was stored with, and a reply that contains it is withheld
(`reply_withheld`).

`probe` checks the egress's half of this, against the egress you are about to
trust. It sends one request that is right and twelve that are each wrong in
one way, and compares every answer with the one the egress must give:

```console
$ pacific -p crm-agent agent-run probe
case                       expected                got                     http
no_identity_token          identity_token_missing  identity_token_missing  401   ok
tampered_identity_token    identity_token_invalid  identity_token_invalid  401   ok
no_proof                   proof_missing           proof_missing           401   ok
valid                      accepted                accepted                200   ok
replayed_proof             proof_replayed          proof_replayed          401   ok
proof_from_another_key     proof_invalid           proof_invalid           401   ok
proof_for_another_token    proof_token_mismatch    proof_token_mismatch    401   ok
proof_for_another_address  proof_audience          proof_audience          401   ok
proof_for_another_method   proof_method            proof_method            401   ok
proof_for_another_query    proof_query             proof_query             401   ok
proof_for_another_body     proof_body              proof_body              401   ok
proof_too_long_lived       proof_lifetime          proof_lifetime          401   ok
expired_proof              proof_expired           proof_expired           401   ok

13 of 13 answered as they must be.
```

It exits 1 if any line differs, and prints `DIFFERS` on that line.

## Without a CRM of your own

httpbin.org can stand in for the CRM, with a random value that is a credential
for nothing. One of its addresses checks the credential it is sent against the
user and password written in the address, and answers yes or no without
repeating either, so it shows whether the egress attached the stored value.
Do the set-up as above, with this in place of step 4:

```bash
SECRET=$(openssl rand -hex 16)
printf %s "$SECRET" | pacific admin agent-secrets put crm_key --form basic \
    --username demo --destination httpbin.org --value-stdin
```

Before the policy is attached the answer is `not_permitted`. After it, the run
sends no credential and httpbin says the right one arrived; ask it for another
password and it says no:

```console
$ pacific -p crm-agent agent-run curl --secret crm_key -i "https://httpbin.org/basic-auth/demo/$SECRET"
HTTP 200 OK
content-type: application/json
date: Fri, 11 Dec 2026 00:14:29 GMT

{
  "authenticated": true,
  "user": "demo",
  "authorized": true
}
$ pacific -p crm-agent agent-run curl --secret crm_key -i https://httpbin.org/basic-auth/demo/wrong
HTTP 401 Unauthorized
date: Fri, 11 Dec 2026 00:14:34 GMT
```

The value is in the address only so that the check has a right answer; a run
would not have it.

An address that repeats the credential it was sent is one whose reply a run is
not shown. With the secret stored as a bearer token instead (`put crm_key
--destination httpbin.org`), `https://httpbin.org/bearer` answers with the
token, and the egress ends a use whose reply carries the secret with
`reply_withheld`, which is a 502 of its own. Where a proxy in front of the
egress shows its own page for a 502, as the hosted egress's edge did when this
was written, the code does not reach the CLI, and it says what it can:

```console
$ pacific -p crm-agent agent-run curl --secret crm_key https://httpbin.org/bearer
Error: 502 from POST https://agent-egress.pacific.app/v1/present, which did not answer as the agent egress does: an HTML page titled "pacific.app | 502: Bad gateway". Whether the request was sent to the outside system is not known: something in front of the egress can answer in its place. Check before repeating a request that is not safe to send twice.
```

## On your own machine

With a pacific-server checkout beside this one, the same demo runs on
loopback against the server's stand-in CRM. In pacific-server, with its `.env`
set as its `docs/identity/AGENT_RUN_IDENTITY.md` says under "Running it
locally":

```bash
make run-all
make agent-egress-demo-setup ORG=<organization id>     # the CRM's key, stored as crm_key
make run-agent-egress-demo-crm SHOW=1                  # the CRM, on 127.0.0.1:8099
AGENT_EGRESS_SECRETS_FILE=<the path the setup printed> \
    AGENT_EGRESS_ALLOW_LOCAL_DESTINATIONS=true make run-agent-egress
```

`agent-egress-demo-setup` takes the place of step 4: it stores `crm_key` for
`127.0.0.1:8099` in a file the local egress reads. Do steps 1 to 3 and 5 with
the built-in `local` profile (`pacific -p local login`), then, with the
agent's key in `$PACIFIC_API_KEY`:

```bash
pacific -p local agent-run start
pacific -p local agent-run whoami
pacific -p local agent-run probe
pacific -p local agent-run curl --secret crm_key http://127.0.0.1:8099/v1/accounts/acme
```

With `SHOW=1` the CRM logs the credential each request carried, so its log
shows the real key arriving while the CLI's output never does. The built-in
`local` profile names the egress as `http://localhost:5003`, which is the
address a local egress knows itself by; a proof is made for the address it is
sent to, so reaching the same egress as `http://127.0.0.1:5003` is refused
with `proof_audience`.

## Clean up

```bash
pacific -p crm-agent agent-run end                 # the run file and its private key
pacific policy detach crm-reads agent crm_reader
pacific policy rm crm-reads
pacific policy rm crm_reader --kind agents
pacific admin agent-secrets remove crm_key
pacific profile rm crm-agent
```
