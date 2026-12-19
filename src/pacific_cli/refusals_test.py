"""A refused call reads as the server said it: the reason and its sentence, the capability named.

Each body is one a route answers now. A credential carries no scopes, so no
refusal is turned into advice to sign in with one.
"""

import json

import pytest
from pydantic import JsonValue

from pacific_cli.auth.types import PacificCliApiError
from pacific_cli.refusals import PacificCliRefusalService


def _refused(status: int, body: JsonValue) -> PacificCliApiError:
    return PacificCliApiError(
        f"{status} as the client wrote it",
        status_code=status,
        body=json.dumps(body).encode(),
    )


@pytest.mark.parametrize(
    ("body", "said"),
    [
        (
            {
                "detail": {
                    "reason": "tool_not_permitted",
                    "message": "Your organization's rules block createMonitor for you.",
                    "tool": "createMonitor",
                }
            },
            "403 tool_not_permitted: Your organization's rules block createMonitor "
            "for you.",
        ),
        (
            {
                "detail": {
                    "reason": "policy_not_permitted",
                    "message": "No policy lets you run createMonitor.",
                    "tool": "createMonitor",
                }
            },
            "403 policy_not_permitted: No policy lets you run createMonitor.",
        ),
        (
            {
                "detail": {
                    "reason": "approval_required",
                    "message": "createMonitor needs an approval.",
                    "approval_url": "http://pacific.test/approvals/1",
                }
            },
            "403 approval_required: createMonitor needs an approval.",
        ),
        (
            {
                "detail": "This needs the Manage secrets capability (manage_secrets)",
                "error_code": "capability_required",
                "capability": "manage_secrets",
            },
            "403 capability_required: This needs the Manage secrets capability "
            "(manage_secrets)",
        ),
        (
            {
                "detail": "Your role cannot do this.",
                "error_code": "capability_required",
                "capability": "configure_connector",
            },
            "403 capability_required: Your role cannot do this. (configure_connector)",
        ),
    ],
    ids=[
        "tool-not-permitted",
        "policy-not-permitted",
        "approval-required",
        "capability-named-in-the-sentence",
        "capability-named-after-it",
    ],
)
def test_a_refusal_is_the_reason_and_the_servers_sentence(
    body: JsonValue, said: str
) -> None:
    rendered = PacificCliRefusalService.rendered(_refused(403, body))

    assert rendered.message == said
    assert rendered.status_code == 403
    assert "--scope" not in rendered.message and "keys create" not in rendered.message


@pytest.mark.parametrize(
    "body",
    [
        {"detail": "Not Found"},
        {"detail": [{"loc": ["body"], "msg": "Field required"}]},
        {"error": "forbidden", "message": "Agent credentials cannot change policy"},
    ],
    ids=["plain-detail", "validation", "policy-api"],
)
def test_what_is_not_a_gate_refusal_is_left_as_the_client_wrote_it(
    body: JsonValue,
) -> None:
    refused = _refused(404, body)

    assert PacificCliRefusalService.rendered(refused) is refused
