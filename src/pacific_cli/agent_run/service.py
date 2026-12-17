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

from pacific_cli.agent_run.config import (
    PACIFIC_CLI_AGENT_RUN_APPROVAL_MIN_INTERVAL,
    PACIFIC_CLI_AGENT_RUN_APPROVAL_WAIT,
    PACIFIC_CLI_AGENT_RUN_APPROVAL_WAIT_PARAM,
    PACIFIC_CLI_AGENT_RUN_CHECK_PATH,
    PACIFIC_CLI_AGENT_RUN_IDENTITY_PATH,
    PACIFIC_CLI_AGENT_RUN_IDENTITY_TOKEN_PATH,
    PACIFIC_CLI_AGENT_RUN_NEEDS_AGENT_KEY,
    PACIFIC_CLI_AGENT_RUN_NO_ANSWER,
    PACIFIC_CLI_AGENT_RUN_NO_EGRESS,
    PACIFIC_CLI_AGENT_RUN_NOT_STARTED,
    PACIFIC_CLI_AGENT_RUN_OUTCOME_UNKNOWN,
    PACIFIC_CLI_AGENT_RUN_PRESENT_PATH,
    PACIFIC_CLI_AGENT_RUN_ROUTE_MISSING,
    PACIFIC_CLI_AGENT_RUN_SCOPE_HINT,
    PACIFIC_CLI_AGENT_RUN_SECRETS_PATH,
    PACIFIC_CLI_AGENT_RUN_SERVER_ERROR_STATUS,
)
from pacific_cli.agent_run.keys import (
    PacificCliAgentRunKeyPair,
    PacificCliAgentRunTokenReader,
)
from pacific_cli.agent_run.session import PacificCliAgentRunSession
from pacific_cli.agent_run.store import PacificCliAgentRunStore
from pacific_cli.agent_run.types import (
    PacificCliAgentRunAgentChangedError,
    PacificCliAgentRunApproval,
    PacificCliAgentRunApprovalState,
    PacificCliAgentRunApprovalStatus,
    PacificCliAgentRunCatalog,
    PacificCliAgentRunCheckedUse,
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
    PacificCliAgentRunRenewal,
    PacificCliAgentRunSavedRun,
    PacificCliAgentRunStart,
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

#: The ways a request can fail before any of it has left: no connection was
#: made, or none could be had. Every other failure of the transport comes
#: after the egress may have read the request.
_NOTHING_SENT: tuple[type[httpx.TransportError], ...] = (
    httpx.ConnectError,
    httpx.ConnectTimeout,
    httpx.PoolTimeout,
    httpx.ProxyError,
    httpx.UnsupportedProtocol,
    httpx.LocalProtocolError,
)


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
        """``egress_url`` is what ``--egress-url`` named for this command, or None.
        :meth:`egress_for` is where it is weighed against everything else."""
        self._client = client
        self._http = http
        self._store = store
        self._settings = settings
        self._egress_url = egress_url
        self._notify = notify
        self._sleep = sleep

    def start(self, *, ephemeral: bool, new: bool = False) -> PacificCliAgentRunStart:
        """Begin a run, or carry on the one saved for this profile.

        A saved run that is this profile's is resumed: it keeps its key, so
        its run id and workload stay the same, and its identity token is
        renewed now, which asks the API again whether the agent's key may run
        it. With ``new``, or when the agent's key now names another agent, a
        new run replaces it: a new key pair, a new run id. With ``ephemeral``
        nothing is written and the key pair is dropped, so all it shows is
        that the agent's key can begin a run.
        """
        if not ephemeral and not new:
            saved = self._store.load()
            if saved is not None and self._mismatch(saved) is None:
                try:
                    run = self.renewed(force=True)
                except PacificCliAgentRunAgentChangedError as changed:
                    self._notify(f"{changed.format_message()} Starting a new run.")
                else:
                    return PacificCliAgentRunStart(
                        description=self.described(run), resumed=True
                    )
        return PacificCliAgentRunStart(
            description=self._begun(ephemeral=ephemeral), resumed=False
        )

    def renew(self, *, only_if_due: bool) -> PacificCliAgentRunRenewal:
        """A new identity token for the saved run, for the same key.

        The run id and workload stay the same, and so does whatever a person
        approved for the run. With ``only_if_due`` the token is renewed only
        when it lapses within the refresh window, as every command does
        before it sends anything.
        """
        before = self.usable()
        run = self.renewed(force=not only_if_due)
        return PacificCliAgentRunRenewal(
            description=self.described(run),
            renewed=run.identity_token != before.identity_token,
        )

    def _begun(self, *, ephemeral: bool) -> PacificCliAgentRunDescription:
        """A new key pair, identified by the API as a run of the agent, and saved unless ``ephemeral``."""
        egress_url = self.egress_for(None)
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
            profile=self._client.profile.name,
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

    def egress_for(self, run: PacificCliAgentRunSavedRun | None) -> str:
        """The egress a command talks to. This is the one place that decides it.

        What was named for this command comes first (``--egress-url``, then
        PACIFIC_EGRESS_URL), then the egress ``run`` was started for, then the
        profile's own. A saved run comes before the profile so that editing a
        profile's egress does not quietly send a live run somewhere else.
        Raises ``PacificCliError`` when nothing names one.
        """
        profile = self._client.profile
        from_environment = (
            profile.egress_url if profile.egress_from_environment else None
        )
        chosen = (
            self._egress_url
            or from_environment
            or (run.egress_url if run is not None else None)
            or profile.egress_url
        )
        if chosen is None:
            raise PacificCliError(PACIFIC_CLI_AGENT_RUN_NO_EGRESS)
        return chosen

    def usable(self) -> PacificCliAgentRunSavedRun:
        """The saved run, once it is this profile's to act as.

        Checked on every use, not only when the token is renewed: a run is
        for the server and the profile it was started under, and a profile
        that has since been pointed elsewhere must not go on acting as it for
        as long as the token lasts. Raises ``PacificCliError`` otherwise,
        before anything is sent.
        """
        run = self.saved()
        mismatch = self._mismatch(run)
        if mismatch is not None:
            raise PacificCliError(mismatch)
        return run

    def _mismatch(self, run: PacificCliAgentRunSavedRun) -> str | None:
        """Why ``run`` is not this profile's to act as, or None when it is."""
        profile = self._client.profile
        if run.api_url != profile.base_url:
            return (
                f"The run in {self._store.path} was started against "
                f"{run.api_url}, and this profile points at {profile.base_url}, "
                "so nothing was sent. `pacific agent-run start` begins a run "
                "here, in place of that one."
            )
        if (
            run.profile is not None
            and profile.name is not None
            and run.profile != profile.name
        ):
            return (
                f"The run in {self._store.path} was started under the profile "
                f"{run.profile!r}, not {profile.name!r}, so nothing was sent. "
                f"Use it as that profile (`pacific -p {run.profile} agent-run "
                "...`), or `pacific agent-run start` to begin one for this "
                "profile in its place."
            )
        return None

    def renewed(self, *, force: bool = False) -> PacificCliAgentRunSavedRun:
        """The usable run with an identity token that is not about to lapse.

        A token within the refresh window, or any token with ``force``, is
        asked for again with the same public key, so the run stays the run it
        was, and the new one is saved.
        """
        run = self.usable()
        if not force and not self._lapsing(run):
            return run
        with self._store.locked():
            # Another command may have renewed it while this one waited.
            run = self.usable()
            if not force and not self._lapsing(run):
                return run
            issued = self._issued(run.public_key)
            if issued.workload != run.workload:
                raise PacificCliAgentRunAgentChangedError(
                    "The agent key no longer names the agent this run began as "
                    f"(it began as {run.workload}). `pacific agent-run start "
                    "--new` begins a run for the agent it names."
                )
            renewed = run.renewed(issued)
            # Read before it is kept, as a first token is: one for another key
            # is not this run's, whatever workload the answer names beside it.
            self.described(renewed)
            self._store.save(renewed)
            return renewed

    def session(self) -> PacificCliAgentRunSession:
        """The saved run, renewed if need be, ready to send requests to its egress."""
        run = self.renewed()
        return PacificCliAgentRunSession(
            run,
            key=self._key_of(run),
            egress_url=self.egress_for(run),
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
        response = self._sent(
            self.session(), HTTPMethod.GET, path=PACIFIC_CLI_AGENT_RUN_IDENTITY_PATH
        )
        return self._read(response, model=PacificCliAgentRunEgressIdentity)

    def _sent(
        self,
        session: PacificCliAgentRunSession,
        method: HTTPMethod,
        *,
        path: str,
        body: bytes = b"",
    ) -> httpx.Response:
        """One proved request to the egress, sent again once if the egress
        finds the identity token lapsed.

        That happens when the egress's clock is ahead of this one, or the
        token lapses between the check here and its arrival there. The
        egress refuses at its door, before any route runs, so nothing went
        on to an outside system: the token is renewed, for the same key, and
        the request is sent with a new proof. Asked a second time, the answer
        stands.
        """
        try:
            return session.request(method, path=path, body=body)
        except PacificCliAgentRunRefusedError as refused:
            if (
                refused.refused.error_code
                != PacificCliAgentRunRefusalCode.IDENTITY_TOKEN_EXPIRED
            ):
                raise
        self._notify("The egress found the run's identity token lapsed; renewing it.")
        self.renewed(force=True)
        return self.session().request(method, path=path, body=body)

    def secrets(self) -> PacificCliReply[PacificCliAgentRunCatalog]:
        """The stored secrets the egress says this run may use, and for what.

        The egress asks the organization's policy as this run, so the answer
        is the run's own: a secret another agent may use is not in it, and no
        value ever is. Nothing is sent outside the egress.
        """
        return self._read(
            self._asked(HTTPMethod.GET, path=PACIFIC_CLI_AGENT_RUN_SECRETS_PATH),
            model=PacificCliAgentRunCatalog,
        )

    def check(
        self, request: PacificCliAgentRunPresentRequest
    ) -> PacificCliReply[PacificCliAgentRunCheckedUse]:
        """What the egress would do with ``request``, having sent nothing.

        Raises :class:`PacificCliAgentRunRefusedError` with the refusal the
        request itself would meet. A request held for approval is not a
        refusal here: nobody is asked until it is sent.
        """
        return self._read(
            self._asked(
                HTTPMethod.POST,
                path=PACIFIC_CLI_AGENT_RUN_CHECK_PATH,
                body=request.body(),
            ),
            model=PacificCliAgentRunCheckedUse,
        )

    def _asked(
        self, method: HTTPMethod, *, path: str, body: bytes = b""
    ) -> httpx.Response:
        """One request to a route an older egress may not have, which then says so."""
        try:
            return self._sent(self.session(), method, path=path, body=body)
        except PacificCliAgentRunUnexpectedAnswerError as unexpected:
            if unexpected.http_status != httpx.codes.NOT_FOUND:
                raise
            raise PacificCliError(
                f"{unexpected.format_message()}\n  "
                + PACIFIC_CLI_AGENT_RUN_ROUTE_MISSING.format(method=method, path=path)
            ) from unexpected

    def present(
        self, request: PacificCliAgentRunPresentRequest
    ) -> PacificCliAgentRunPresentedReply:
        """Have the egress make ``request`` with the secret it names, and hand back the outside reply.

        The request is turned into bytes once: the bytes the proof hashes are
        the bytes that are sent. Whenever the egress may have sent the request
        and its own answer did not arrive, the error says the outcome is not
        known.
        """
        # Outside the block below: a failure to renew the token is a failure
        # to reach the API, before the egress has been asked anything.
        session = self.session()
        try:
            response = self._sent(
                session,
                HTTPMethod.POST,
                path=PACIFIC_CLI_AGENT_RUN_PRESENT_PATH,
                body=request.body(),
            )
        except PacificCliAgentRunUnexpectedAnswerError as unexpected:
            if unexpected.http_status < PACIFIC_CLI_AGENT_RUN_SERVER_ERROR_STATUS:
                raise
            # The egress may have sent the request and had its own answer
            # replaced on the way back.
            raise PacificCliError(
                f"{unexpected.format_message()}. {PACIFIC_CLI_AGENT_RUN_OUTCOME_UNKNOWN}"
            ) from unexpected
        except httpx.TransportError as broken:
            if isinstance(broken, _NOTHING_SENT):
                raise
            # A read that timed out, or a connection that dropped, after the
            # egress had the request: it may have gone out all the same.
            raise PacificCliError(
                PACIFIC_CLI_AGENT_RUN_NO_ANSWER.format(
                    method=HTTPMethod.POST,
                    url=session.url(PACIFIC_CLI_AGENT_RUN_PRESENT_PATH),
                    error=str(broken) or type(broken).__name__,
                )
            ) from broken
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
            egress_url=self.egress_for(run),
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
        return PacificCliRefusalService.rendered(
            exc, scope_hint=PACIFIC_CLI_AGENT_RUN_SCOPE_HINT
        )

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
