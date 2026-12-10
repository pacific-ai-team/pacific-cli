"""The wire models, held to pacific-server's own.

The token route and the egress are in no OpenAPI document the CLI carries, so
``contract_test.py`` cannot check these. The bodies below are the ones
pacific-server's tests build and assert (``pacific/auth/agent_run_identity/
verifier_test.py``, ``pacific/router/v1/agent_only/run_identity_test.py``,
``pacific/agent_egress/app_test.py`` at 762209f), and the vocabularies are its
enums member for member. When the server changes one, change it here first and
watch what fails.
"""

import json

import pytest
from pydantic import ValidationError

from pacific_cli.agent_run.config import (
    PACIFIC_CLI_AGENT_RUN_FORWARDED_HEADERS,
    PACIFIC_CLI_AGENT_RUN_IDENTITY_TOKEN_PATH,
)
from pacific_cli.agent_run.fake_egress_test import (
    ACCOUNTABLE_USER_ID,
    ACTING_USER_ID,
    AGENT_IDENTITY_ID,
    ORGANIZATION_ID,
)
from pacific_cli.agent_run.types import (
    PacificCliAgentRunApprovalState,
    PacificCliAgentRunApprovalStatus,
    PacificCliAgentRunEgressIdentity,
    PacificCliAgentRunIdentityTokenClaims,
    PacificCliAgentRunIdentityTokenRequest,
    PacificCliAgentRunIssuedIdentity,
    PacificCliAgentRunPresentedReply,
    PacificCliAgentRunPresentRequest,
    PacificCliAgentRunProbeCaseName,
    PacificCliAgentRunPublicJwk,
    PacificCliAgentRunRefusalCode,
    PacificCliAgentRunRefusalResponse,
    PacificCliAgentRunTokenRefusalCode,
    PacificCliAgentRunWorkload,
)

RUN_KEY = "kPrK_qmxVWaYVA9wwBF6Iuo3vVzz7TxHCTwXBygrS4k"
JWK = {
    "kty": "OKP",
    "crv": "Ed25519",
    "x": "11qYAYKxCrfVS_7TyWQHOg7hcvPapiMlrwIaaPcHURo",
    "alg": "EdDSA",
}
WORKLOAD = (
    f"wimse://pacific.test/organizations/{ORGANIZATION_ID}"
    f"/agents/{AGENT_IDENTITY_ID}/runs/{RUN_KEY}"
)

#: ``AgentRunRefusal``, then ``AgentEgressFault``, then every ``SecretUseResult``
#: but ``presented``, which is the answer that is not a refusal.
SERVER_REFUSAL_CODES = {
    "identity_token_missing",
    "identity_token_invalid",
    "identity_token_expired",
    "proof_missing",
    "proof_invalid",
    "proof_expired",
    "proof_lifetime",
    "proof_token_mismatch",
    "proof_audience",
    "proof_method",
    "proof_query",
    "proof_body",
    "proof_replayed",
    "replay_guard_unavailable",
    "body_too_large",
    "request_invalid",
    "too_many_in_flight",
    "not_enforcing",
    "not_permitted",
    "needs_approval",
    "policy_unavailable",
    "secret_unknown",
    "secret_expired",
    "secret_store_unavailable",
    "destination_not_listed",
    "credential_unavailable",
    "destination_blocked",
    "destination_unreachable",
    "destination_failed",
    "reply_withheld",
}


def test_the_refusal_codes_are_the_servers() -> None:
    assert {
        code.value for code in PacificCliAgentRunRefusalCode
    } == SERVER_REFUSAL_CODES
    assert {code.value for code in PacificCliAgentRunTokenRefusalCode} == {
        "agent_run_needs_agent_key",
        "agent_run_needs_accountable_person",
        "agent_run_identity_unavailable",
    }
    assert {state.value for state in PacificCliAgentRunApprovalState} == {
        "pending",
        "approved",
        "denied",
        "expired",
        "revoked",
        "not_found",
    }


def test_the_token_route_and_the_forwarded_headers_are_the_servers() -> None:
    assert (
        PACIFIC_CLI_AGENT_RUN_IDENTITY_TOKEN_PATH
        == "/public/v1/agent-runs/identity-token"
    )
    assert set(PACIFIC_CLI_AGENT_RUN_FORWARDED_HEADERS) == {
        "accept",
        "accept-language",
        "content-type",
        "idempotency-key",
        "if-match",
        "if-modified-since",
        "if-none-match",
        "if-unmodified-since",
        "user-agent",
    }


def test_the_token_request_is_exactly_the_public_key() -> None:
    """The server's model forbids any other member, so one more is a 422."""
    request = PacificCliAgentRunIdentityTokenRequest(
        public_key=PacificCliAgentRunPublicJwk.model_validate(JWK)
    )

    assert request.model_dump(mode="json") == {"public_key": JWK}


def test_an_issued_identity_is_read_as_the_server_answers_it() -> None:
    issued = PacificCliAgentRunIssuedIdentity.model_validate_json(
        json.dumps(
            {
                "identity_token": "aGVhZGVy.Y2xhaW1z.c2lnbmF0dXJl",
                "workload": WORKLOAD,
                "expires_at": "2026-12-10T12:15:00Z",
            }
        )
    )
    workload = PacificCliAgentRunWorkload.parse(issued.workload)

    assert workload.trust_domain == "pacific.test"
    assert workload.organization_id == ORGANIZATION_ID
    assert workload.agent_identity_id == AGENT_IDENTITY_ID
    assert workload.run_key == RUN_KEY
    assert issued.expires_at.isoformat() == "2026-12-10T12:15:00+00:00"


@pytest.mark.parametrize(
    "identifier",
    [
        f"spiffe://pacific.test/organizations/{ORGANIZATION_ID}/agents/{AGENT_IDENTITY_ID}/runs/{RUN_KEY}",
        f"wimse://pacific.test/organizations/{ORGANIZATION_ID}/agents/{AGENT_IDENTITY_ID}",
        f"wimse://pacific.test/organizations/{ORGANIZATION_ID}/agents/{AGENT_IDENTITY_ID}/runs/short",
        f"{WORKLOAD}/more",
    ],
)
def test_what_is_not_a_runs_workload_identifier_is_refused(identifier: str) -> None:
    with pytest.raises(ValueError):
        PacificCliAgentRunWorkload.parse(identifier)


def test_identity_token_claims_are_read_under_the_names_the_issuer_writes() -> None:
    """``verifier_test._identity_claims``, with a claim the profile does not define."""
    claims = PacificCliAgentRunIdentityTokenClaims.model_validate(
        {
            "iss": "https://api.pacific.test",
            "sub": WORKLOAD,
            "iat": 1_796_904_000,
            "exp": 1_796_904_900,
            "jti": "019b0000-0000-7000-8000-00000000000a",
            "cnf": {"jwk": JWK},
            "pacific.app/accountable_user": str(ACCOUNTABLE_USER_ID),
            "pacific.app/acting_user": str(ACTING_USER_ID),
            "pacific.app/added_later": "ignored",
        }
    )

    assert claims.accountable_user == ACCOUNTABLE_USER_ID
    assert claims.acting_user == ACTING_USER_ID
    assert claims.cnf.jwk.thumbprint() == RUN_KEY
    assert claims.exp - claims.iat == 900


def test_the_egress_identity_is_read_as_the_egress_answers_it() -> None:
    """``app_test.py``'s 200 from ``/v1/identity``."""
    identity = PacificCliAgentRunEgressIdentity.model_validate(
        {
            "workload": WORKLOAD,
            "organization_id": str(ORGANIZATION_ID),
            "agent_identity_id": str(AGENT_IDENTITY_ID),
            "run_key": RUN_KEY,
            "accountable_user_id": str(ACCOUNTABLE_USER_ID),
            "acting_user_id": str(ACTING_USER_ID),
            "expires_at": "2026-12-10T12:15:00Z",
        }
    )

    assert identity.run_key == RUN_KEY
    assert identity.accountable_user_id == ACCOUNTABLE_USER_ID


def test_a_present_request_is_serialized_once_and_leaves_out_what_was_not_asked() -> (
    None
):
    bare = PacificCliAgentRunPresentRequest(
        secret="crm_key", method="GET", url="https://api.crm.example/v1/accounts/acme"
    )
    full = PacificCliAgentRunPresentRequest(
        secret="crm_key",
        method="POST",
        url="https://api.crm.example/v1/accounts",
        headers={"Idempotency-Key": "k-1"},
        json_body={"name": "Acme", "tiers": ["gold", 1, None]},
    )

    assert bare.body() == (
        b'{"secret":"crm_key","method":"GET",'
        b'"url":"https://api.crm.example/v1/accounts/acme"}'
    )
    assert json.loads(full.body()) == {
        "secret": "crm_key",
        "method": "POST",
        "url": "https://api.crm.example/v1/accounts",
        "headers": {"Idempotency-Key": "k-1"},
        "json_body": {"name": "Acme", "tiers": ["gold", 1, None]},
    }
    assert b" " not in bare.body()


def test_a_presented_reply_is_text_when_it_is_text_and_bytes_when_it_is_not() -> None:
    text = PacificCliAgentRunPresentedReply.model_validate(
        {
            "status": 200,
            "headers": {"content-type": "application/json"},
            "body_base64": "eyJvayI6dHJ1ZX0=",
        }
    )
    binary = PacificCliAgentRunPresentedReply.model_validate(
        {"status": 200, "headers": {}, "body_base64": "/9j/4A=="}
    )

    assert text.shown().model_dump() == {
        "status": 200,
        "headers": {"content-type": "application/json"},
        "body": '{"ok":true}',
        "body_base64": "eyJvayI6dHJ1ZX0=",
    }
    assert binary.content() == b"\xff\xd8\xff\xe0"
    assert binary.shown().body is None


def test_a_refusal_is_read_with_its_code_and_an_approval_when_one_is_asked() -> None:
    """``AgentEgressRefusalBody.as_detail()`` under FastAPI's ``detail``."""
    plain = PacificCliAgentRunRefusalResponse.model_validate(
        {"detail": {"error_code": "proof_replayed", "message": "Refused."}}
    ).detail
    held = PacificCliAgentRunRefusalResponse.model_validate(
        {
            "detail": {
                "error_code": "needs_approval",
                "message": "Held.",
                "approval": {
                    "approval_id": "019b0000-0000-7000-8000-0000000000a1",
                    "approval_url": "https://api.pacific.test/approvals/a1",
                    "status_url": "https://api.pacific.test/v1/approvals/a1/state",
                    "expires_at": "2026-12-10T12:10:00Z",
                    "step": "self_approval",
                },
            }
        }
    ).detail

    assert plain.error_code is PacificCliAgentRunRefusalCode.PROOF_REPLAYED
    assert plain.approval is None
    assert held.error_code is PacificCliAgentRunRefusalCode.NEEDS_APPROVAL
    assert held.approval is not None
    assert held.approval.step == "self_approval"


def test_a_code_the_cli_does_not_know_is_kept_as_it_was_sent() -> None:
    refusal = PacificCliAgentRunRefusalResponse.model_validate(
        {"detail": {"error_code": "added_next_year", "message": "New."}}
    ).detail
    status = PacificCliAgentRunApprovalStatus.model_validate({"state": "escalated"})

    assert refusal.error_code == "added_next_year"
    assert status.state == "escalated"


@pytest.mark.parametrize(
    "body",
    [
        {"detail": "Not Found"},
        {"detail": [{"loc": ["body"], "msg": "Field required"}]},
        {"detail": {"reason": "insufficient_scope", "required": "tools:read"}},
        {"error": "bad gateway"},
    ],
)
def test_what_is_not_the_egress_refusal_shape_is_not_read_as_one(body: dict) -> None:
    with pytest.raises(ValidationError):
        PacificCliAgentRunRefusalResponse.model_validate(body)


def test_every_probe_case_names_a_door_refusal_and_only_the_valid_one_is_accepted() -> (
    None
):
    expected = {case.value: case.expected for case in PacificCliAgentRunProbeCaseName}

    assert expected == {
        "no_identity_token": "identity_token_missing",
        "tampered_identity_token": "identity_token_invalid",
        "no_proof": "proof_missing",
        "valid": "accepted",
        "replayed_proof": "proof_replayed",
        "proof_from_another_key": "proof_invalid",
        "proof_for_another_token": "proof_token_mismatch",
        "proof_for_another_address": "proof_audience",
        "proof_for_another_method": "proof_method",
        "proof_for_another_query": "proof_query",
        "proof_for_another_body": "proof_body",
        "proof_too_long_lived": "proof_lifetime",
        "expired_proof": "proof_expired",
    }
    assert [case.expected_status for case in PacificCliAgentRunProbeCaseName].count(
        200
    ) == 1
