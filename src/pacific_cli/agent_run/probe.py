"""Shows the egress door refusing each request it must, by sending one of each.

Every request here is wrong in exactly one way, so the refusal's code names
the one check that caught it. Nothing is sent outside the egress: the only
request to ``/v1/present`` carries a body that is no request for a secret.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from http import HTTPMethod

import httpx

from pacific_cli.agent_run.config import (
    PACIFIC_CLI_AGENT_RUN_BODY_DIGEST_CLAIM,
    PACIFIC_CLI_AGENT_RUN_IDENTITY_PATH,
    PACIFIC_CLI_AGENT_RUN_METHOD_CLAIM,
    PACIFIC_CLI_AGENT_RUN_PRESENT_PATH,
    PACIFIC_CLI_AGENT_RUN_PROBE_ACCEPTED,
    PACIFIC_CLI_AGENT_RUN_PROBE_EXPIRED_LIFETIME,
    PACIFIC_CLI_AGENT_RUN_PROBE_LONG_LIFETIME,
    PACIFIC_CLI_AGENT_RUN_PROBE_PROVED_BODY,
    PACIFIC_CLI_AGENT_RUN_PROBE_QUERY,
    PACIFIC_CLI_AGENT_RUN_PROBE_SENT_BODY,
    PACIFIC_CLI_AGENT_RUN_PROBE_UNRECOGNIZED,
)
from pacific_cli.agent_run.keys import (
    PacificCliAgentRunKeyPair,
    PacificCliAgentRunTokenReader,
)
from pacific_cli.agent_run.session import PacificCliAgentRunSession
from pacific_cli.agent_run.types import (
    PacificCliAgentRunIdentityToken,
    PacificCliAgentRunProbeCase,
    PacificCliAgentRunProbeCaseName,
    PacificCliAgentRunProbeReport,
    PacificCliAgentRunProofClaims,
    pacific_cli_agent_run_digest,
)


class PacificCliAgentRunProbeService:
    """Sends a run's bad requests and its one good one, and says how the egress answered each."""

    def __init__(self, session: PacificCliAgentRunSession) -> None:
        self._session = session
        self._identity_url = session.url(PACIFIC_CLI_AGENT_RUN_IDENTITY_PATH)
        self._present_url = session.url(PACIFIC_CLI_AGENT_RUN_PRESENT_PATH)
        #: The headers of a request the egress admitted, for sending a second time.
        self._admitted: dict[str, str] | None = None

    def report(
        self, only: Sequence[PacificCliAgentRunProbeCaseName] = ()
    ) -> PacificCliAgentRunProbeReport:
        """Send every case, or only the ones named, in the order the cases are declared."""
        cases = [
            self._answered(name, response=self._sent(name))
            for name in PacificCliAgentRunProbeCaseName
            if not only or name in only
        ]
        return PacificCliAgentRunProbeReport(
            cases=cases, passed=all(case.passed for case in cases)
        )

    def no_identity_token(self) -> httpx.Response:
        """Neither header: nothing says which run is asking."""
        return self._get(headers={})

    def tampered_identity_token(self) -> httpx.Response:
        """One character of the identity token's signature changed; the proof is for the token as sent."""
        token = self._tampered(self._session.run.identity_token)
        claims = self._session.claims(
            HTTPMethod.GET, url=self._identity_url, identity_token=token
        )
        return self._get(
            headers=self._session.headers(
                identity_token=token, proof=self._session.key.proof(claims)
            )
        )

    def no_proof(self) -> httpx.Response:
        """The identity token alone: it names a run, and nothing shows the sender is that run."""
        return self._get(
            headers=self._session.headers(
                identity_token=self._session.run.identity_token, proof=None
            )
        )

    def valid(self) -> httpx.Response:
        """A request as the run should send it. Its headers are kept for the replay."""
        headers = self._proved(self._claims())
        response = self._get(headers=headers)
        if not response.is_error:
            self._admitted = headers
        return response

    def replayed_proof(self) -> httpx.Response:
        """An admitted request's proof, sent a second time."""
        if self._admitted is None:
            first = self.valid()
            if self._admitted is None:
                # Nothing was admitted, so there is nothing to replay; the
                # refusal of the first request is the answer to show.
                return first
        return self._get(headers=self._admitted)

    def proof_from_another_key(self) -> httpx.Response:
        """A proof that says the right things, signed by a key the identity token does not name."""
        stranger = PacificCliAgentRunKeyPair.generate()
        return self._get(
            headers=self._session.headers(
                identity_token=self._session.run.identity_token,
                proof=stranger.proof(self._claims()),
            )
        )

    def proof_for_another_token(self) -> httpx.Response:
        """A proof bound to some other identity token than the one sent."""
        other = pacific_cli_agent_run_digest(b"another identity token")
        return self._get(headers=self._proved(self._claims().changed(wth=other)))

    def proof_for_another_address(self) -> httpx.Response:
        """A proof made for the egress's other route."""
        elsewhere = self._session.audience(self._present_url)
        return self._get(headers=self._proved(self._claims().changed(aud=elsewhere)))

    def proof_for_another_method(self) -> httpx.Response:
        """A proof made for a POST, sent with a GET."""
        claims = self._claims().changed(
            **{PACIFIC_CLI_AGENT_RUN_METHOD_CLAIM: HTTPMethod.POST.value}
        )
        return self._get(headers=self._proved(claims))

    def proof_for_another_query(self) -> httpx.Response:
        """A proof made for no query, sent with one."""
        with_query = self._identity_url.copy_with(
            query=PACIFIC_CLI_AGENT_RUN_PROBE_QUERY.encode("ascii")
        )
        return self._session.send(
            HTTPMethod.GET, url=with_query, headers=self._proved(self._claims())
        )

    def proof_for_another_body(self) -> httpx.Response:
        """A proof made for one body, sent with another. Neither body asks for a secret."""
        claims = self._session.claims(
            HTTPMethod.POST,
            url=self._present_url,
            body=PACIFIC_CLI_AGENT_RUN_PROBE_SENT_BODY,
        ).changed(
            **{
                PACIFIC_CLI_AGENT_RUN_BODY_DIGEST_CLAIM: pacific_cli_agent_run_digest(
                    PACIFIC_CLI_AGENT_RUN_PROBE_PROVED_BODY
                )
            }
        )
        return self._session.send(
            HTTPMethod.POST,
            url=self._present_url,
            headers=self._proved(claims),
            body=PACIFIC_CLI_AGENT_RUN_PROBE_SENT_BODY,
        )

    def proof_too_long_lived(self) -> httpx.Response:
        """A proof made to last longer than the egress lets one last."""
        return self._get(
            headers=self._proved(
                self._claims().changed(
                    exp=self._at(PACIFIC_CLI_AGENT_RUN_PROBE_LONG_LIFETIME)
                )
            )
        )

    def expired_proof(self) -> httpx.Response:
        """A proof whose time passed an hour ago."""
        return self._get(
            headers=self._proved(
                self._claims().changed(
                    exp=self._at(PACIFIC_CLI_AGENT_RUN_PROBE_EXPIRED_LIFETIME)
                )
            )
        )

    def _sent(self, name: PacificCliAgentRunProbeCaseName) -> httpx.Response:
        match name:
            case PacificCliAgentRunProbeCaseName.NO_IDENTITY_TOKEN:
                return self.no_identity_token()
            case PacificCliAgentRunProbeCaseName.TAMPERED_IDENTITY_TOKEN:
                return self.tampered_identity_token()
            case PacificCliAgentRunProbeCaseName.NO_PROOF:
                return self.no_proof()
            case PacificCliAgentRunProbeCaseName.VALID:
                return self.valid()
            case PacificCliAgentRunProbeCaseName.REPLAYED_PROOF:
                return self.replayed_proof()
            case PacificCliAgentRunProbeCaseName.PROOF_FROM_ANOTHER_KEY:
                return self.proof_from_another_key()
            case PacificCliAgentRunProbeCaseName.PROOF_FOR_ANOTHER_TOKEN:
                return self.proof_for_another_token()
            case PacificCliAgentRunProbeCaseName.PROOF_FOR_ANOTHER_ADDRESS:
                return self.proof_for_another_address()
            case PacificCliAgentRunProbeCaseName.PROOF_FOR_ANOTHER_METHOD:
                return self.proof_for_another_method()
            case PacificCliAgentRunProbeCaseName.PROOF_FOR_ANOTHER_QUERY:
                return self.proof_for_another_query()
            case PacificCliAgentRunProbeCaseName.PROOF_FOR_ANOTHER_BODY:
                return self.proof_for_another_body()
            case PacificCliAgentRunProbeCaseName.PROOF_TOO_LONG_LIVED:
                return self.proof_too_long_lived()
            case PacificCliAgentRunProbeCaseName.EXPIRED_PROOF:
                return self.expired_proof()

    def _answered(
        self, name: PacificCliAgentRunProbeCaseName, *, response: httpx.Response
    ) -> PacificCliAgentRunProbeCase:
        """What the egress said to one case, beside what it should have said."""
        refused = self._session.refusal(response)
        if not response.is_error:
            got = PACIFIC_CLI_AGENT_RUN_PROBE_ACCEPTED
        elif refused is not None:
            got = str(refused.error_code)
        else:
            got = PACIFIC_CLI_AGENT_RUN_PROBE_UNRECOGNIZED.format(
                status=response.status_code
            )
        return PacificCliAgentRunProbeCase(
            case=name,
            expected=name.expected,
            got=got,
            http_status=response.status_code,
            passed=got == name.expected
            and response.status_code == name.expected_status,
        )

    def _get(self, *, headers: dict[str, str]) -> httpx.Response:
        return self._session.send(
            HTTPMethod.GET, url=self._identity_url, headers=headers
        )

    def _claims(self) -> PacificCliAgentRunProofClaims:
        """What a good proof says of a GET of the identity route."""
        return self._session.claims(HTTPMethod.GET, url=self._identity_url)

    def _proved(self, claims: PacificCliAgentRunProofClaims) -> dict[str, str]:
        """The run's identity token with ``claims`` signed by the run's own key."""
        return self._session.headers(
            identity_token=self._session.run.identity_token,
            proof=self._session.key.proof(claims),
        )

    @staticmethod
    def _at(lifetime: timedelta) -> int:
        return int((datetime.now(UTC) + lifetime).timestamp())

    @staticmethod
    def _tampered(
        token: PacificCliAgentRunIdentityToken,
    ) -> PacificCliAgentRunIdentityToken:
        """``token`` with the first character of its signature changed.

        The first, not the last: a signature's last base64url character has
        bits that are not part of it, so changing that one can leave the
        signature as it was.
        """
        header, claims, signature = PacificCliAgentRunTokenReader.parts(token)
        swapped = "A" if signature[0] != "A" else "B"
        return PacificCliAgentRunIdentityToken(
            f"{header}.{claims}.{swapped}{signature[1:]}"
        )
