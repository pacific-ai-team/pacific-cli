"""The probe: every case refused with its own code by an egress that checks, and caught when an egress does not."""

import json
from pathlib import Path

import pytest

from pacific_cli.agent_run.fake_egress_test import (
    AGENT_KEY,
    EGRESS,
    SECRET_VALUE,
    FakeAgentRunDeployment,
    fake_runtime,
    proof_of,
    refusal_body,
)
from pacific_cli.agent_run.probe import (
    PACIFIC_CLI_AGENT_RUN_PROBE_CASES,
    PacificCliAgentRunProbeService,
)
from pacific_cli.agent_run.service_test import _service
from pacific_cli.agent_run.types import (
    PacificCliAgentRunProbeCaseName as Case,
)
from pacific_cli.agent_run.types import (
    PacificCliAgentRunRefusalCode as Code,
)

EVERY_CASE = [
    ("no_identity_token", "identity_token_missing", 401),
    ("tampered_identity_token", "identity_token_invalid", 401),
    ("no_proof", "proof_missing", 401),
    ("valid", "accepted", 200),
    ("replayed_proof", "proof_replayed", 401),
    ("proof_from_another_key", "proof_invalid", 401),
    ("proof_for_another_token", "proof_token_mismatch", 401),
    ("proof_for_another_address", "proof_audience", 401),
    ("proof_for_another_method", "proof_method", 401),
    ("proof_for_another_query", "proof_query", 401),
    ("proof_for_another_body", "proof_body", 401),
    ("proof_too_long_lived", "proof_lifetime", 401),
    ("expired_proof", "proof_expired", 401),
]


@pytest.fixture
def deployment() -> FakeAgentRunDeployment:
    return FakeAgentRunDeployment()


def _probe(
    tmp_path: Path, deployment: FakeAgentRunDeployment
) -> PacificCliAgentRunProbeService:
    service = _service(fake_runtime(tmp_path, deployment))
    service.start(ephemeral=False)
    return PacificCliAgentRunProbeService(service.session())


def test_the_one_table_declares_every_case_in_order_with_the_answer_it_must_get() -> (
    None
):
    """The names are also the ``--only`` choices and the JSON's ``case``: none may be without a row."""
    assert list(PACIFIC_CLI_AGENT_RUN_PROBE_CASES) == list(Case)
    assert [
        (name.value, "accepted" if refusal is None else refusal.value)
        for name, (refusal, _) in PACIFIC_CLI_AGENT_RUN_PROBE_CASES.items()
    ] == [(case, expected) for case, expected, _ in EVERY_CASE]
    assert len({send for _, send in PACIFIC_CLI_AGENT_RUN_PROBE_CASES.values()}) == len(
        Case
    )


def test_an_egress_that_checks_refuses_every_case_with_its_own_code(
    tmp_path: Path, deployment: FakeAgentRunDeployment
) -> None:
    report = _probe(tmp_path, deployment).report()

    assert report.passed
    assert [
        (case.case.value, case.got, case.http_status) for case in report.cases
    ] == EVERY_CASE
    assert all(case.passed and case.got == case.expected for case in report.cases)
    # One request a case, but for the replay, which sends its own admitted
    # request first: no case leans on another having been sent.
    assert deployment.answers == [
        answer
        for case, got, _ in EVERY_CASE
        for answer in (
            ["200", got]
            if case == "replayed_proof"
            else ["200" if got == "accepted" else got]
        )
    ]


def test_the_probe_reaches_nothing_but_the_egress_and_sends_no_key_or_secret(
    tmp_path: Path, deployment: FakeAgentRunDeployment
) -> None:
    probe = _probe(tmp_path, deployment)
    before = len(deployment.requests)

    probe.report()

    sent = deployment.requests[before:]
    assert len(sent) == 14
    assert {f"{request.url.scheme}://{request.url.host}" for request in sent} == {
        EGRESS
    }
    assert deployment.outside_requests == []
    assert len(deployment.issued) == 1
    for request in sent:
        shown = f"{request.url} {dict(request.headers)} {request.content!r}"
        assert AGENT_KEY not in shown
        assert SECRET_VALUE not in shown


@pytest.mark.parametrize(
    ("skipped", "case", "got"),
    [
        (Code.IDENTITY_TOKEN_INVALID, Case.TAMPERED_IDENTITY_TOKEN, "accepted"),
        (Code.PROOF_REPLAYED, Case.REPLAYED_PROOF, "accepted"),
        (Code.PROOF_INVALID, Case.PROOF_FROM_ANOTHER_KEY, "accepted"),
        (Code.PROOF_TOKEN_MISMATCH, Case.PROOF_FOR_ANOTHER_TOKEN, "accepted"),
        (Code.PROOF_AUDIENCE, Case.PROOF_FOR_ANOTHER_ADDRESS, "accepted"),
        (Code.PROOF_METHOD, Case.PROOF_FOR_ANOTHER_METHOD, "accepted"),
        (Code.PROOF_QUERY, Case.PROOF_FOR_ANOTHER_QUERY, "accepted"),
        # Admitted, and then no request for a secret: the body is not one.
        (Code.PROOF_BODY, Case.PROOF_FOR_ANOTHER_BODY, "request_invalid"),
        (Code.PROOF_LIFETIME, Case.PROOF_TOO_LONG_LIVED, "accepted"),
        (Code.PROOF_EXPIRED, Case.EXPIRED_PROOF, "accepted"),
    ],
)
def test_an_egress_that_skips_one_check_fails_exactly_that_case(
    tmp_path: Path,
    deployment: FakeAgentRunDeployment,
    skipped: Code,
    case: Case,
    got: str,
) -> None:
    """Each bad request is wrong in one way only: with its check gone, nothing else refuses it."""
    deployment.skipped = {skipped}

    report = _probe(tmp_path, deployment).report()

    failed = [answered for answered in report.cases if not answered.passed]
    assert not report.passed
    assert [(answered.case, answered.got) for answered in failed] == [(case, got)]
    assert failed[0].expected == skipped.value
    assert deployment.outside_requests == []


def test_an_egress_that_takes_a_proof_twice_fails_the_probe(
    tmp_path: Path, deployment: FakeAgentRunDeployment
) -> None:
    deployment.skipped = {Code.PROOF_REPLAYED}

    report = _probe(tmp_path, deployment).report()

    replay = next(case for case in report.cases if case.case is Case.REPLAYED_PROOF)
    assert not report.passed
    assert replay.model_dump(mode="json") == {
        "case": "replayed_proof",
        "expected": "proof_replayed",
        "got": "accepted",
        "http_status": 200,
        "passed": False,
    }
    proofs = [proof_of(request)["jti"] for request in deployment.admitted]
    first, second = (
        request
        for request in deployment.admitted
        if proofs.count(proof_of(request)["jti"]) == 2
    )
    assert first.headers["Authorization"] == second.headers["Authorization"]


def test_only_the_named_cases_are_sent_in_the_order_the_probe_declares(
    tmp_path: Path, deployment: FakeAgentRunDeployment
) -> None:
    report = _probe(tmp_path, deployment).report(
        [Case.EXPIRED_PROOF, Case.NO_PROOF, Case.NO_IDENTITY_TOKEN]
    )

    assert report.passed
    assert [case.case for case in report.cases] == [
        Case.NO_IDENTITY_TOKEN,
        Case.NO_PROOF,
        Case.EXPIRED_PROOF,
    ]
    assert deployment.answers == [
        "identity_token_missing",
        "proof_missing",
        "proof_expired",
    ]


def test_a_replay_alone_sends_the_request_it_replays_first(
    tmp_path: Path, deployment: FakeAgentRunDeployment
) -> None:
    report = _probe(tmp_path, deployment).report([Case.REPLAYED_PROOF])

    assert report.passed
    assert [case.got for case in report.cases] == ["proof_replayed"]
    assert deployment.answers == ["200", "proof_replayed"]


def test_a_replay_of_a_request_that_was_never_admitted_shows_why_it_was_not(
    tmp_path: Path, deployment: FakeAgentRunDeployment
) -> None:
    probe = _probe(tmp_path, deployment)
    deployment.egress_answer = (
        401,
        "application/json",
        refusal_body("identity_token_expired", "Lapsed."),
    )

    report = probe.report([Case.VALID, Case.REPLAYED_PROOF])

    assert not report.passed
    assert [(case.got, case.passed) for case in report.cases] == [
        ("identity_token_expired", False),
        ("identity_token_expired", False),
    ]


@pytest.mark.parametrize(
    ("answer", "got"),
    [
        ((502, "text/html", b"<html>Bad Gateway</html>"), "http_502"),
        ((401, "application/json", b'{"detail":"Unauthorized"}'), "http_401"),
        # The right code under another status is not the door's answer either.
        (
            (403, "application/json", refusal_body("identity_token_missing", "No.")),
            "identity_token_missing",
        ),
    ],
)
def test_an_answer_that_is_not_the_doors_refusal_is_not_a_pass(
    tmp_path: Path,
    deployment: FakeAgentRunDeployment,
    answer: tuple[int, str, bytes],
    got: str,
) -> None:
    probe = _probe(tmp_path, deployment)
    deployment.egress_answer = answer

    report = probe.report([Case.NO_IDENTITY_TOKEN])

    assert not report.passed
    assert [(case.got, case.http_status, case.passed) for case in report.cases] == [
        (got, answer[0], False)
    ]


def test_the_tampered_token_differs_from_the_runs_in_one_character_of_its_signature(
    tmp_path: Path, deployment: FakeAgentRunDeployment
) -> None:
    probe = _probe(tmp_path, deployment)

    probe.report([Case.TAMPERED_IDENTITY_TOKEN])

    sent = deployment.requests[-1].headers["Workload-Identity-Token"]
    real = deployment.issued[0]
    differing = [
        index for index, (a, b) in enumerate(zip(sent, real, strict=True)) if a != b
    ]
    assert differing == [real.rindex(".") + 1]


@pytest.mark.parametrize(
    ("content_type", "body"),
    [
        ("text/html", b"<html><title>Welcome</title></html>"),
        ("application/json", b'{"status": "ok"}'),
        ("application/json", b""),
    ],
)
def test_a_200_that_is_not_the_egress_saying_who_the_run_is_is_not_accepted(
    tmp_path: Path,
    deployment: FakeAgentRunDeployment,
    content_type: str,
    body: bytes,
) -> None:
    """A proxy in front of the egress can answer 200 with a page of its own to everything."""
    probe = _probe(tmp_path, deployment)
    deployment.egress_answer = (200, content_type, body)

    report = probe.report([Case.VALID, Case.REPLAYED_PROOF, Case.NO_PROOF])

    assert not report.passed
    assert [
        (case.case, case.got, case.http_status, case.passed) for case in report.cases
    ] == [
        (Case.NO_PROOF, "http_200", 200, False),
        (Case.VALID, "http_200", 200, False),
        (Case.REPLAYED_PROOF, "http_200", 200, False),
    ]


def test_a_200_that_names_another_run_is_not_this_run_being_accepted(
    tmp_path: Path, deployment: FakeAgentRunDeployment
) -> None:
    probe = _probe(tmp_path, deployment)
    other = _service(fake_runtime(tmp_path / "other", deployment))
    other.start(ephemeral=False)
    theirs = other.whoami().raw
    deployment.egress_answer = (200, "application/json", json.dumps(theirs).encode())

    report = probe.report([Case.VALID])

    assert [(case.got, case.passed) for case in report.cases] == [("http_200", False)]
