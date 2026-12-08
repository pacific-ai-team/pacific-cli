# Agent secret demo

An admin stores an API key with Pacific, creates an agent identity, and writes
a policy that lets that agent identity have the key used for reads of one
outside API. A run of the agent identity then asks Pacific to make a request,
and the request arrives at the outside API with the key attached. The run
never holds the key: it holds its own key and a short-lived proof of who it
is, and nothing it holds would open the outside API on its own.

## What you need

- A Pacific organization whose policy mode is `enforce`. A secret is used for
  no other organization. `pacific policy enforcement` shows the mode; Pacific
  staff set it per organization, so use one made for the demo.
- To be an administrator of it, signed in with `pacific login`.
- An outside API to call: a public `https://` address that checks a bearer
  key. It must not send the key back in its reply, or Pacific withholds the
  reply (`reply_withheld`).
- The key that API expects.

The commands below call the API at `https://api.demo.example/v1/accounts`.
Put your own address there, and its host in the two places that name
`api.demo.example`.

## 1. Create the agent identity

[`agents/agent.yaml`](agents/agent.yaml) creates `demo_caller`. It acts as
you, only you may use it, and it has no approval step, so a key of its own
runs unattended. The file holds `{{ADMIN}}` where your Pacific user id goes:
the id `pacific whoami` prints as `user`.

```bash
sed "s/{{ADMIN}}/<your user id>/g" demos/agent_secret/agents/agent.yaml > /tmp/agent.yaml
```

```bash
pacific policy apply -f /tmp/agent.yaml --accept-mcp-terms
```

## 2. Store the secret

You are asked for the value at a hidden prompt. `--destination` is every
address it may ever be sent to, whatever a policy allows.

```bash
pacific admin agent-secrets put demo_api_key --destination api.demo.example
```

## 3. Write the policy and attach it

[`policies/demo-secret-use.yaml`](policies/demo-secret-use.yaml) allows
`secret:Use` on `prn:secret:demo_api_key` for `GET` and `HEAD` requests to one
host. The file holds `{{HOST}}` where that host goes.

```bash
sed "s/{{HOST}}/api.demo.example/g" demos/agent_secret/policies/demo-secret-use.yaml > /tmp/policy.yaml
```

```bash
pacific policy apply -f /tmp/policy.yaml
```

```bash
pacific policy attach demo-secret-use agent demo_caller
```

## 4. Give the agent identity a key

In the Pacific web app, open the agent identity under Access and create a key
for it, owned by you. The owner is the person who answers for every run the
key starts. The value is shown once. Keep it in the environment of the shell
that plays the agent, not on your own profile:

```bash
read -rs PACIFIC_API_KEY && export PACIFIC_API_KEY
```

Run steps 5 to 7 in that shell, and the admin commands in another: with
`PACIFIC_API_KEY` set, every `pacific` command runs as the agent identity.

## 5. Prove the run's identity

```bash
pacific agent-run identity
```

The run makes a key pair, gets an identity token for it with the agent
identity's key, and asks Pacific's agent egress who a request signed by that
key pair comes from. The answer names the run, `demo_caller`, your
organization, and you as the person who answers for it.

## 6. Make the request

```bash
pacific agent-run request GET https://api.demo.example/v1/accounts --secret demo_api_key
```

The outside API's reply prints. Its own log shows the request arrived with
`Authorization: Bearer` and the key you stored in step 2. The shell that ran
the command never had it.

## 7. Ask for what the policy does not allow

```bash
pacific agent-run request DELETE https://api.demo.example/v1/accounts/acme --secret demo_api_key
```

`403 not_permitted`: the policy allows `GET` and `HEAD` only, and the outside
API's log shows nothing arrived. Each use, allowed or refused, is one row in
the organization's audit trail, naming the agent identity, the run, the
person who answers for it and the statement that decided it.

## Clean up

In the admin's shell:

```bash
pacific policy detach demo-secret-use agent demo_caller
```

```bash
pacific policy rm demo-secret-use --yes
```

```bash
pacific policy rm demo_caller --kind agents --yes
```

```bash
pacific admin agent-secrets remove demo_api_key --yes
```

Removing the agent identity revokes its key.
