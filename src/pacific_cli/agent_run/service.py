"""An agent run from the command line: begin it, keep it identified, and act as it.

A run is a key pair made here. The agent's API key is spent once, to have the
API bind the public half to the agent in an identity token, and again only to
renew that token. Every request to the egress then carries the token and a
proof signed with the private half, and never the API key or a secret: the
egress holds the secrets and attaches them itself.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import UTC, datetime
from http import HTTPMethod

import httpx
from pydantic import BaseModel, JsonValue, TypeAdapter, ValidationError

from pacific_cli.admin.config import PACIFIC_CLI_INSUFFICIENT_SCOPE
from pacific_cli.admin.types import PacificCliToolRefusalResponse
from pacific_cli.agent_run.config import (
    PACIFIC_CLI_AGENT_RUN_APPROVAL_MIN_INTERVAL,
    PACIFIC_CLI_AGENT_RUN_APPROVAL_WAIT,
    PACIFIC_CLI_AGENT_RUN_APPROVAL_WAIT_PARAM,
    PACIFIC_CLI_AGENT_RUN_IDENTITY_PATH,
    PACIFIC_CLI_AGENT_RUN_IDENTITY_TOKEN_PATH,
    PACIFIC_CLI_AGENT_RUN_NEEDS_AGENT_KEY,
    PACIFIC_CLI_AGENT_RUN_NO_EGRESS,
    PACIFIC_CLI_AGENT_RUN_NOT_STARTED,
    PACIFIC_CLI_AGENT_RUN_OUTCOME_UNKNOWN,
    PACIFIC_CLI_AGENT_RUN_PRESENT_PATH,
    PACIFIC_CLI_AGENT_RUN_SERVER_ERROR_STATUS,
)
from pacific_cli.agent_run.keys import (
    PacificCliAgentRunKeyPair,
    PacificCliAgentRunTokenReader,
)
from pacific_cli.agent_run.session import PacificCliAgentRunSession
from pacific_cli.agent_run.store import PacificCliAgentRunStore
from pacific_cli.agent_run.types import (
    PacificCliAgentRunApproval,
    PacificCliAgentRunApprovalState,
    PacificCliAgentRunApprovalStatus,
    PacificCliAgentRunDescription,
    PacificCliAgentRunEgressIdentity,
    PacificCliAgentRunEnded,
    PacificCliAgentRunIdentityTokenClaims,
    PacificCliAgentRunIdentityTokenRequest,
    PacificCliAgentRunIssuedIdentity,
    PacificCliAgentRunPresentedReply,
    PacificCliAgentRunPresentRequest,
    PacificCliAgentRunProof,
    PacificCliAgentRunPublicJwk,
    PacificCliAgentRunRefusalCode,
    PacificCliAgentRunRefusalResponse,
    PacificCliAgentRunRefusedError,
    PacificCliAgentRunSavedRun,
    PacificCliAgentRunTokenHeader,
    PacificCliAgentRunTokenRefusalCode,
    PacificCliAgentRunUnexpectedAnswerError,
    PacificCliAgentRunWorkload,
)
from pacific_cli.auth.client import PacificCliApiClient
from pacific_cli.auth.config import PacificCliSettings
from pacific_cli.auth.types import (
    PacificCliApiError,
    PacificCliApiKeyCredential,
    PacificCliError,
    PacificCliReply,
)
from pacific_cli.refusals import PacificCliRefusalService

_JSON = TypeAdapter(JsonValue)


class PacificCliAgentRunService:
    """Starts, renews, uses and ends the one run a run file holds."""

    def __init__(
        self,
        client: PacificCliApiClient,
        *,
        http: httpx.Client,
        store: PacificCliAgentRunStore,
        settings: PacificCliSettings,
        egress_url: str | None,
        notify: Callable[[str], None],
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        """``egress_url`` is the egress named for this command (``--egress-url`` or
        PACIFIC_EGRESS_URL). None leaves a saved run talking to the egress it was
        started for, and starts a new one against the profile's."""
        self._client = client
        self._http = http
        self._store = store
        self._settings = settings
        self._egress_url = egress_url
        self._notify = notify
        self._sleep = sleep

    def start(self, *, ephemeral: bool) -> PacificCliAgentRunDescription:
        """Make a key pair, have the API identify it as a run of the agent, and save the run.

        A run already saved is replaced: its key is gone, and its identity
        token is of no use without it. With ``ephemeral`` nothing is written
        and the key pair is dropped, so all it shows is that the agent's key
        can begin a run.
        """
        egress_url = self._egress_url or self._client.profile.egress_url
        if egress_url is None:
            raise PacificCliError(PACIFIC_CLI_AGENT_RUN_NO_EGRESS)
        key = PacificCliAgentRunKeyPair.generate()
        issued = self._issued(key.public_jwk())
        run = PacificCliAgentRunSavedRun(
            private_key=key.seed(),
            public_key=key.public_jwk(),
            identity_token=issued.identity_token,
            workload=issued.workload,
            expires_at=issued.expires_at,
            api_url=self._client.profile.base_url,
            egress_url=egress_url,
        )
        # Read before it is kept: a token for another key is not this run's.
        description = self.described(run, saved=not ephemeral)
        if not ephemeral:
            self._store.save(run)
        return description

    def saved(self) -> PacificCliAgentRunSavedRun:
        """The saved run as it is on disk. Raises ``PacificCliError`` when there is none."""
        run = self._store.load()
        if run is None:
            raise PacificCliError(PACIFIC_CLI_AGENT_RUN_NOT_STARTED)
        return run

    def renewed(self) -> PacificCliAgentRunSavedRun:
        """The saved run with an identity token that is not about to lapse.

        A token within the refresh window is asked for again with the same
        public key, so the run stays the run it was, and the new one is saved.
        """
        run = self.saved()
        if not self._lapsing(run):
            return run
        with self._store.locked():
            # Another command may have renewed it while this one waited.
            run = self.saved()
            if not self._lapsing(run):
                return run
            if run.api_url != self._client.profile.base_url:
                raise PacificCliError(
                    f"This run's identity token has lapsed, and it was issued by "
                    f"{run.api_url}, not {self._client.profile.base_url}. Renew it "
                    "under the profile it began with (`pacific -p NAME agent-run "
                    "...`), or `pacific agent-run end` and start again."
                )
            issued = self._issued(run.public_key)
            if issued.workload != run.workload:
                raise PacificCliError(
                    "The agent key no longer names the agent this run began as "
                    f"(it began as {run.workload}). `pacific agent-run end` and "
                    "start again."
                )
            renewed = run.renewed(issued)
            self._store.save(renewed)
            return renewed

    def session(self) -> PacificCliAgentRunSession:
        """The saved run, renewed if need be, ready to send requests to its egress."""
        run = self.renewed()
        return PacificCliAgentRunSession(
            run,
            key=self._key_of(run),
            egress_url=self._egress_url or run.egress_url,
            http=self._http,
        )

    def proof(
        self, method: str, *, target: str, body: bytes = b""
    ) -> PacificCliAgentRunProof:
        """A fresh proof for one request to the egress, sent by whoever is handed it."""
        session = self.session()
        return session.proved(method, url=session.url(target), body=body)

    def whoami(self) -> PacificCliReply[PacificCliAgentRunEgressIdentity]:
        """Who the egress takes this run to be, having checked its token and a proof."""
        response = self.session().request(
            HTTPMethod.GET, path=PACIFIC_CLI_AGENT_RUN_IDENTITY_PATH
        )
        return self._read(response, model=PacificCliAgentRunEgressIdentity)

    def present(
        self, request: PacificCliAgentRunPresentRequest
    ) -> PacificCliAgentRunPresentedReply:
        """Have the egress make ``request`` with the secret it names, and hand back the outside reply.

        The request is turned into bytes once: the bytes the proof hashes are
        the bytes that are sent.
        """
        try:
            response = self.session().request(
                HTTPMethod.POST,
                path=PACIFIC_CLI_AGENT_RUN_PRESENT_PATH,
                body=request.body(),
            )
        except PacificCliAgentRunUnexpectedAnswerError as unexpected:
            if unexpected.http_status < PACIFIC_CLI_AGENT_RUN_SERVER_ERROR_STATUS:
                raise
            # The egress may have sent the request and had its own answer
            # replaced on the way back: the person has to be told it may have.
            raise PacificCliError(
                f"{unexpected.format_message()}. {PACIFIC_CLI_AGENT_RUN_OUTCOME_UNKNOWN}"
            ) from unexpected
        return self._read(response, model=PacificCliAgentRunPresentedReply).parsed

    def present_once_approved(
        self, request: PacificCliAgentRunPresentRequest
    ) -> PacificCliAgentRunPresentedReply:
        """As :meth:`present`, and when a policy holds the use for approval: show
        where it is decided, wait for the decision, and ask again with a new proof."""
        try:
            return self.present(request)
        except PacificCliAgentRunRefusedError as held:
            approval = held.refused.approval
            if (
                held.refused.error_code != PacificCliAgentRunRefusalCode.NEEDS_APPROVAL
                or approval is None
            ):
                raise
            self._notify(
                f"{held.refused.error_code}: {held.refused.message}\n"
                "The person who answers for this run decides at:\n\n"
                f"  {approval.approval_url}\n"
            )
            state = self.wait_for_approval(approval)
            if state != PacificCliAgentRunApprovalState.APPROVED:
                outcome = (
                    f"Nobody decided it within {self._settings.agent_approval_timeout}."
                    if state == PacificCliAgentRunApprovalState.PENDING
                    else f"The approval request is {state}."
                )
                raise PacificCliAgentRunRefusedError(
                    held.refused, note=outcome
                ) from held
        self._notify("Approved; sending the request again.")
        return self.present(request)

    def wait_for_approval(
        self, approval: PacificCliAgentRunApproval
    ) -> PacificCliAgentRunApprovalState | str:
        """Where a held use stands once it is decided, or ``pending`` when the CLI's patience runs out.

        The status link is read with no credential: holding it is what lets
        anyone read it, and all it says is the state.
        """
        deadline = (
            time.monotonic() + self._settings.agent_approval_timeout.total_seconds()
        )
        hold = int(PACIFIC_CLI_AGENT_RUN_APPROVAL_WAIT.total_seconds())
        try:
            url = httpx.URL(approval.status_url).copy_merge_params(
                {PACIFIC_CLI_AGENT_RUN_APPROVAL_WAIT_PARAM: str(hold)}
            )
        except httpx.InvalidURL as exc:
            raise PacificCliError(
                f"The egress named a status link that is not a URL: {exc}"
            ) from exc
        while True:
            asked = time.monotonic()
            response = self._http.get(url)
            if response.is_error:
                raise PacificCliError(
                    f"{response.status_code} from the approval's status link "
                    f"({approval.status_url})"
                )
            try:
                state = PacificCliAgentRunApprovalStatus.model_validate_json(
                    response.content
                ).state
            except ValidationError as exc:
                raise PacificCliError(
                    "The approval's status link answered something that is not "
                    f"an approval's state ({approval.status_url})"
                ) from exc
            if state != PacificCliAgentRunApprovalState.PENDING:
                return state
            if time.monotonic() >= deadline:
                return state
            self._notify("Still waiting for approval...")
            # A server that holds the read has already waited; one that answers
            # at once is not asked again straight away.
            spare = PACIFIC_CLI_AGENT_RUN_APPROVAL_MIN_INTERVAL.total_seconds() - (
                time.monotonic() - asked
            )
            if spare > 0:
                self._sleep(spare)

    def end(self) -> PacificCliAgentRunEnded:
        """Delete the saved run, its private key with it.

        Nothing is told to the server: the identity token lapses on its own,
        and without the key nobody can make a proof for it.
        """
        return PacificCliAgentRunEnded(
            ended=self._store.delete(), run_file=self._store.path
        )

    def described(
        self,
        run: PacificCliAgentRunSavedRun,
        *,
        saved: bool = True,
        with_token: bool = False,
    ) -> PacificCliAgentRunDescription:
        """A run as it is shown: what its identity token says of it, and where it is kept.

        Raises ``PacificCliError`` for a token that cannot be read or that names
        another key than the run's.
        """
        decoded = PacificCliAgentRunTokenReader.decoded(run.identity_token)
        try:
            header = PacificCliAgentRunTokenHeader.model_validate(decoded.header)
            claims = PacificCliAgentRunIdentityTokenClaims.model_validate(
                decoded.claims
            )
            workload = PacificCliAgentRunWorkload.parse(run.workload)
        except (ValidationError, ValueError) as exc:
            raise PacificCliError(
                f"The identity token is not one this CLI can read: {exc}"
            ) from exc
        run_id = run.public_key.thumbprint()
        if (
            workload.run_key != run_id
            or claims.cnf.jwk.thumbprint() != run_id
            or claims.sub != run.workload
        ):
            raise PacificCliError(
                "The identity token names another key than this run's, so the "
                "run cannot prove it holds it"
            )
        return PacificCliAgentRunDescription(
            workload=run.workload,
            run_id=run_id,
            organization_id=workload.organization_id,
            agent_identity_id=workload.agent_identity_id,
            accountable_user=claims.accountable_user,
            acting_user=claims.acting_user,
            issuer=claims.iss,
            key_id=header.kid,
            issued_at=datetime.fromtimestamp(claims.iat, tz=UTC),
            expires_at=run.expires_at,
            api_url=run.api_url,
            egress_url=self._egress_url or run.egress_url,
            run_file=self._store.path if saved else None,
            identity_token=run.identity_token if with_token else None,
        )

    def _lapsing(self, run: PacificCliAgentRunSavedRun) -> bool:
        return run.expires_within(
            self._settings.token_refresh_window, now=datetime.now(UTC)
        )

    @staticmethod
    def _key_of(run: PacificCliAgentRunSavedRun) -> PacificCliAgentRunKeyPair:
        """The run's key pair. Raises ``PacificCliError`` when the run file's two halves disagree."""
        try:
            key = PacificCliAgentRunKeyPair.from_seed(run.private_key)
        except ValueError as exc:
            raise PacificCliError(
                f"The saved run's private key is not usable ({exc}). `pacific "
                "agent-run end` and start again."
            ) from None
        if key.public_jwk() != run.public_key:
            raise PacificCliError(
                "The saved run's private key is not the one its public key and "
                "identity token name. `pacific agent-run end` and start again."
            )
        return key

    def _issued(
        self, public_key: PacificCliAgentRunPublicJwk
    ) -> PacificCliAgentRunIssuedIdentity:
        """An identity token for ``public_key``, asked for with the agent's own API key."""
        if not isinstance(self._client.profile.credential, PacificCliApiKeyCredential):
            # A browser sign-in is a person, and no credential is nobody: neither
            # names an agent, so nothing is sent.
            raise PacificCliError(PACIFIC_CLI_AGENT_RUN_NEEDS_AGENT_KEY)
        try:
            return self._client.parsed(
                PacificCliAgentRunIssuedIdentity,
                method=HTTPMethod.POST,
                path=PACIFIC_CLI_AGENT_RUN_IDENTITY_TOKEN_PATH,
                json_body=PacificCliAgentRunIdentityTokenRequest(
                    public_key=public_key
                ).model_dump(mode="json"),
            )
        except PacificCliApiError as exc:
            refusal = self._token_refusal(exc)
            if refusal is exc:
                raise
            raise refusal from exc
        except ValidationError as exc:
            raise PacificCliError(
                "The server answered something that is not an identity token "
                f"({exc.error_count()} members missing or of another type)"
            ) from exc

    @staticmethod
    def _token_refusal(exc: PacificCliApiError) -> PacificCliError:
        """Why the API issued no identity token, in terms of what to do about it."""
        try:
            code = PacificCliAgentRunTokenRefusalCode(
                PacificCliAgentRunRefusalResponse.model_validate_json(
                    exc.body
                ).detail.error_code
            )
        except (ValidationError, ValueError):
            code = None
        if code is not None:
            return PacificCliError(f"{code.sentence} ({exc.status_code} {code})")
        if exc.status_code == httpx.codes.NOT_FOUND:
            return PacificCliError(
                f"{exc.format_message()}\n  This server has no route that issues "
                "run identity tokens; it may predate agent run identity."
            )
        try:
            scope = PacificCliToolRefusalResponse.model_validate_json(exc.body).detail
        except ValidationError:
            return exc
        if scope.reason == PACIFIC_CLI_INSUFFICIENT_SCOPE and scope.required:
            head = f"{exc.status_code} {scope.reason}"
            return PacificCliError(
                f"{f'{head}: {scope.message}' if scope.message else head}\n"
                f"  This API key does not hold {scope.required}, the scope a run's "
                "identity token is issued under; the agent needs a key that does."
            )
        return PacificCliRefusalService.rendered(exc)

    @staticmethod
    def _read[ModelT: BaseModel](
        response: httpx.Response, *, model: type[ModelT]
    ) -> PacificCliReply[ModelT]:
        """The egress's answer as ``model``, beside the body as it was served."""
        try:
            return PacificCliReply[ModelT](
                parsed=model.model_validate_json(response.content),
                raw=_JSON.validate_json(response.content),
            )
        except ValidationError as exc:
            raise PacificCliError(
                PacificCliAgentRunSession.unexpected(response)
            ) from exc
