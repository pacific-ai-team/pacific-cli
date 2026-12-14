import os
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import SecretStr, ValidationError

from pacific_cli.auth.config import (
    PACIFIC_CLI_CONFIG_FILE_NAME,
    PACIFIC_CLI_CREDENTIALS_FILE_NAME,
    PacificCliEnvironment,
    PacificCliSettings,
)
from pacific_cli.auth.profiles import PacificCliProfileService
from pacific_cli.auth.types import (
    PacificCliApiKeyCredential,
    PacificCliError,
    PacificCliOAuthClientId,
    PacificCliOAuthCredential,
    PacificCliProfileSource,
    PacificCliSessionSlot,
)

LOCAL = "http://localhost:5001"
PROD = "https://api.pacific.app"


def _service(
    directory: Path,
    *,
    profile: str | None = None,
    api_key: str | None = None,
    base_url: str | None = None,
    egress_url: str | None = None,
) -> PacificCliProfileService:
    return PacificCliProfileService(
        PacificCliSettings(config_dir=directory),
        environment=PacificCliEnvironment(
            profile=profile,
            api_key=SecretStr(api_key) if api_key is not None else None,
            base_url=base_url,
            egress_url=egress_url,
        ),
    )


def _session() -> PacificCliOAuthCredential:
    return PacificCliOAuthCredential(
        access_token=SecretStr("pacific_oat_access"),
        refresh_token=SecretStr("refresh"),
        expires_at=datetime.now(UTC) + timedelta(hours=1),
        client_id=PacificCliOAuthClientId("client"),
        issuer=LOCAL,
        token_endpoint=f"{LOCAL}/v1/mcp/oauth/token",
        revocation_endpoint=f"{LOCAL}/v1/mcp/oauth/revoke",
        resource=f"{LOCAL}/public/v1",
    )


def test_with_nothing_chosen_a_command_runs_as_the_built_in_prod(
    tmp_path: Path,
) -> None:
    profiles = _service(tmp_path)
    profiles.save_credential("prod", credential=_session())

    resolved = profiles.resolve(None)

    assert resolved.name == "prod"
    assert resolved.source is PacificCliProfileSource.DEFAULT
    assert resolved.base_url == PROD
    assert resolved.mcp_url == "https://mcp.pacific.app"
    assert resolved.credential is not None, "a sign-in is kept on the built-in name"
    assert not (tmp_path / PACIFIC_CLI_CONFIG_FILE_NAME).exists(), (
        "the default lives in code, not config.json"
    )


def test_adding_a_profile_without_use_keeps_the_default(tmp_path: Path) -> None:
    profiles = _service(tmp_path)
    profiles.add("local", base_url=f"{LOCAL}/", make_current=False)

    assert profiles.resolve(None).name == "prod"

    profiles.add("local", base_url=f"{LOCAL}/", make_current=True)
    resolved = profiles.resolve(None)

    assert (resolved.name, resolved.source) == (
        "local",
        PacificCliProfileSource.CURRENT,
    )
    assert resolved.base_url == LOCAL, "the trailing slash is normalized away"
    assert resolved.credential is None


def test_the_built_in_prod_can_be_used_by_name_and_replaced(tmp_path: Path) -> None:
    profiles = _service(tmp_path)
    profiles.add("local", base_url=LOCAL, make_current=True)

    profiles.use("prod")
    assert profiles.resolve(None).source is PacificCliProfileSource.CURRENT
    assert profiles.resolve(None).base_url == PROD

    profiles.add("prod", base_url=LOCAL, make_current=False)
    assert profiles.resolve(None).base_url == LOCAL, "a stored prod wins"


def test_the_built_in_local_points_at_a_server_on_this_machine(tmp_path: Path) -> None:
    profiles = _service(tmp_path)
    assert profiles.resolve(None).name == "prod", "local is offered, never the default"

    profiles.use("local")
    resolved = profiles.resolve(None)
    assert (resolved.name, resolved.base_url, resolved.mcp_url) == (
        "local",
        LOCAL,
        "http://localhost:8001",
    )
    with pytest.raises(PacificCliError, match="built in"):
        profiles.remove("local")


def test_flag_beats_environment_beats_current(tmp_path: Path) -> None:
    _service(tmp_path).add("local", base_url=LOCAL, make_current=True)
    _service(tmp_path).add("prod", base_url=PROD, make_current=False)

    from_env = _service(tmp_path, profile="prod").resolve(None)
    from_flag = _service(tmp_path, profile="prod").resolve("local")

    assert (from_env.name, from_env.source) == (
        "prod",
        PacificCliProfileSource.ENVIRONMENT,
    )
    assert (from_flag.name, from_flag.source) == ("local", PacificCliProfileSource.FLAG)


def test_credentials_are_owner_only_and_kept_out_of_the_config(tmp_path: Path) -> None:
    profiles = _service(tmp_path)
    profiles.add("local", base_url=LOCAL, make_current=True)
    profiles.save_credential("local", credential=_session())

    credentials_file = tmp_path / PACIFIC_CLI_CREDENTIALS_FILE_NAME
    assert credentials_file.stat().st_mode & 0o777 == 0o600
    assert "pacific_oat_access" in credentials_file.read_text(encoding="utf-8")
    assert "pacific_oat_access" not in (
        tmp_path / PACIFIC_CLI_CONFIG_FILE_NAME
    ).read_text(encoding="utf-8")
    resolved = profiles.resolve(None).credential
    assert isinstance(resolved, PacificCliOAuthCredential)
    assert resolved.access_token.get_secret_value() == "pacific_oat_access"


def test_api_key_variable_replaces_the_stored_credential(tmp_path: Path) -> None:
    _service(tmp_path).add("local", base_url=LOCAL, make_current=True)
    _service(tmp_path).save_credential("local", credential=_session())

    resolved = _service(tmp_path, api_key="sk_live_env").resolve(None)

    assert resolved.credential_from_environment
    assert isinstance(resolved.credential, PacificCliApiKeyCredential)
    assert resolved.credential.api_key.get_secret_value() == "sk_live_env"


def test_base_url_variable_stands_in_for_a_profile_when_none_exists(
    tmp_path: Path,
) -> None:
    resolved = _service(tmp_path, api_key="sk_live_ci", base_url=PROD).resolve(None)

    assert resolved.name is None
    assert resolved.source is PacificCliProfileSource.ENVIRONMENT_ONLY
    assert resolved.base_url == PROD
    assert resolved.credential_from_environment


def test_replacing_the_built_in_prod_with_another_server_signs_it_out(
    tmp_path: Path,
) -> None:
    profiles = _service(tmp_path)
    profiles.save_credential("prod", credential=_session())
    profiles.save_session("prod", slot=PacificCliSessionSlot.MCP, session=_session())

    profiles.add("prod", base_url=LOCAL, make_current=False)
    resolved = profiles.resolve(None)

    assert resolved.base_url == LOCAL
    assert resolved.credential is None, "prod's sign-in must not go to another server"
    assert resolved.mcp_session is None
    assert resolved.mcp_url is None, "prod's MCP endpoint is not carried over"


def test_replacing_the_built_in_prod_on_its_server_keeps_its_mcp_and_sign_in(
    tmp_path: Path,
) -> None:
    profiles = _service(tmp_path)
    profiles.save_credential("prod", credential=_session())

    profiles.add("prod", base_url=PROD, make_current=False)
    resolved = profiles.resolve(None)

    assert resolved.mcp_url == "https://mcp.pacific.app"
    assert resolved.credential is not None


def test_the_built_in_prod_cannot_be_removed(tmp_path: Path) -> None:
    profiles = _service(tmp_path)
    profiles.save_credential("prod", credential=_session())

    with pytest.raises(PacificCliError, match="built in.*pacific -p prod logout"):
        profiles.remove("prod")
    assert profiles.credentials().profiles, "nothing was signed out"


def test_a_current_profile_beats_the_base_url_variable(tmp_path: Path) -> None:
    _service(tmp_path).add("local", base_url=LOCAL, make_current=True)

    resolved = _service(tmp_path, base_url=PROD).resolve(None)

    assert (resolved.name, resolved.base_url) == ("local", LOCAL)


def test_an_unknown_profile_names_what_chose_it(tmp_path: Path) -> None:
    with pytest.raises(PacificCliError, match="PACIFIC_PROFILE"):
        _service(tmp_path, profile="staging").resolve(None)


def test_repointing_a_profile_signs_it_out(tmp_path: Path) -> None:
    profiles = _service(tmp_path)
    profiles.add("work", base_url=LOCAL, make_current=True)
    profiles.save_credential("work", credential=_session())

    profiles.add("work", base_url=LOCAL, make_current=True)
    assert profiles.resolve(None).credential is not None, (
        "same server keeps the session"
    )

    profiles.add("work", base_url=PROD, make_current=True)
    assert profiles.resolve(None).credential is None


def test_removing_the_current_profile_clears_it_and_its_credential(
    tmp_path: Path,
) -> None:
    profiles = _service(tmp_path)
    profiles.add("local", base_url=LOCAL, make_current=True)
    profiles.save_credential("local", credential=_session())

    profiles.remove("local")

    assert profiles.config().current_profile is None
    assert profiles.credentials().profiles == {}


def test_a_base_url_must_be_an_origin(tmp_path: Path) -> None:
    with pytest.raises(ValidationError):
        _service(tmp_path).add("bad", base_url="api.pacific.app", make_current=True)
    with pytest.raises(ValidationError):
        _service(tmp_path).add("bad", base_url=f"{PROD}?x=1", make_current=True)


def test_a_credentials_file_from_before_mcp_sign_ins_still_reads(
    tmp_path: Path,
) -> None:
    (tmp_path / PACIFIC_CLI_CREDENTIALS_FILE_NAME).write_text(
        '{"profiles": {"prod": {"kind": "api_key", "api_key": "sk_live_x"}}}',
        encoding="utf-8",
    )

    stored = _service(tmp_path).credentials()

    assert stored.mcp_sessions == {}
    assert isinstance(stored.profiles["prod"], PacificCliApiKeyCredential)


def test_changing_the_api_credential_keeps_the_mcp_sign_in_and_removing_drops_both(
    tmp_path: Path,
) -> None:
    profiles = _service(tmp_path)
    profiles.add(
        "prod", base_url=PROD, mcp_url="https://mcp.pacific.app/", make_current=True
    )
    profiles.save_session("prod", slot=PacificCliSessionSlot.MCP, session=_session())

    profiles.save_credential(
        "prod", credential=PacificCliApiKeyCredential(api_key=SecretStr("sk_live_x"))
    )
    profiles.clear_credential("prod")
    kept = profiles.session("prod", slot=PacificCliSessionSlot.MCP)
    resolved = profiles.resolve(None)
    profiles.remove("prod")

    assert kept == _session().model_copy(update={"expires_at": kept.expires_at})
    assert resolved.mcp_url == "https://mcp.pacific.app", "normalized as a base URL"
    assert resolved.mcp_session is not None
    assert profiles.credentials().mcp_sessions == {}


EGRESS = "https://agent-egress.pacific.app"


def test_the_built_in_profiles_name_their_agent_egress(tmp_path: Path) -> None:
    profiles = _service(tmp_path)

    prod = profiles.resolve("prod")
    local = profiles.resolve("local")

    assert prod.egress_url == EGRESS
    assert local.egress_url == "http://localhost:5003"


def test_a_profiles_egress_is_kept_when_left_out_and_replaced_when_given(
    tmp_path: Path,
) -> None:
    profiles = _service(tmp_path)
    profiles.add(
        "staging",
        base_url="https://api.stag.pacific.app",
        egress_url="https://agent-egress.stag.pacific.app/",
        make_current=True,
    )
    profiles.save_credential(
        "staging", credential=PacificCliApiKeyCredential(api_key=SecretStr("sk_agent"))
    )

    profiles.add(
        "staging",
        base_url="https://api.stag.pacific.app",
        mcp_url="https://mcp.stag.pacific.app",
        make_current=True,
    )
    kept = profiles.resolve(None)
    profiles.add(
        "staging",
        base_url="https://api.stag.pacific.app",
        egress_url="https://egress.elsewhere.test",
        make_current=True,
    )
    replaced = profiles.resolve(None)

    assert kept.egress_url == "https://agent-egress.stag.pacific.app", (
        "normalized, kept"
    )
    assert kept.mcp_url == "https://mcp.stag.pacific.app"
    assert replaced.egress_url == "https://egress.elsewhere.test"
    assert replaced.mcp_url == "https://mcp.stag.pacific.app", "the MCP endpoint too"
    assert replaced.credential is not None, "an egress is no reason to sign out"


def test_a_built_ins_egress_follows_its_server_and_no_other(tmp_path: Path) -> None:
    profiles = _service(tmp_path)

    profiles.add("prod", base_url=PROD, make_current=False)
    on_its_server = profiles.resolve("prod")
    profiles.add("local", base_url="http://localhost:9999", make_current=False)
    elsewhere = profiles.resolve("local")

    assert on_its_server.egress_url == EGRESS
    assert elsewhere.egress_url is None, (
        "local's egress is not carried to another server"
    )


def test_repointing_a_stored_profile_drops_its_egress_unless_one_is_named(
    tmp_path: Path,
) -> None:
    """An egress is one server's: the old server's is not carried to the new one."""
    profiles = _service(tmp_path)
    one = {
        "base_url": "https://api.one.example",
        "egress_url": "https://egress.one.example",
    }
    profiles.add("foo", **one, make_current=True)
    profiles.add("bar", **one, mcp_url="https://mcp.one.example", make_current=False)

    profiles.add("foo", base_url="https://api.two.example", make_current=True)
    moved = profiles.resolve("foo")
    profiles.add(
        "bar",
        base_url="https://api.two.example",
        egress_url="https://egress.two.example",
        make_current=False,
    )
    named = profiles.resolve("bar")

    assert (moved.base_url, moved.egress_url) == ("https://api.two.example", None)
    assert moved.egress_from_environment is False
    assert named.egress_url == "https://egress.two.example"
    assert named.mcp_url == "https://mcp.one.example", (
        "the MCP endpoint is kept when left out, as it was before agent runs"
    )


def test_what_names_the_egress_is_known_so_a_saved_run_can_be_ranked_against_it(
    tmp_path: Path,
) -> None:
    """PACIFIC_EGRESS_URL is read here and nowhere else."""
    stored = _service(tmp_path).resolve("prod")
    named = _service(tmp_path, egress_url="https://egress.ci.test").resolve("prod")
    alone = _service(
        tmp_path, base_url=PROD, egress_url="https://egress.ci.test"
    ).resolve(None)

    assert (stored.egress_url, stored.egress_from_environment) == (EGRESS, False)
    assert (named.egress_url, named.egress_from_environment) == (
        "https://egress.ci.test",
        True,
    )
    assert (alone.egress_url, alone.egress_from_environment) == (
        "https://egress.ci.test",
        True,
    )


def test_removing_or_repointing_a_profile_tells_whoever_keeps_something_for_it(
    tmp_path: Path,
) -> None:
    """One step, for both: what another area kept under the name was for the old server."""
    forgotten: list[str] = []
    profiles = PacificCliProfileService(
        PacificCliSettings(config_dir=tmp_path),
        environment=PacificCliEnvironment(
            profile=None, api_key=None, base_url=None, egress_url=None
        ),
        forgetters=(forgotten.append, lambda name: forgotten.append(f"{name}!")),
    )

    profiles.add("work", base_url=LOCAL, make_current=True)
    profiles.add(
        "work", base_url=LOCAL, mcp_url="http://localhost:8001", make_current=True
    )
    profiles.use("work")
    assert forgotten == [], (
        "a new profile, a re-add on the same server and a switch keep it"
    )

    profiles.add("work", base_url=PROD, make_current=True)
    assert forgotten == ["work", "work!"]

    profiles.add("local", base_url="http://localhost:9999", make_current=False)
    assert forgotten[2:] == ["local", "local!"], "a built-in pointed elsewhere too"

    profiles.remove("work")
    assert forgotten[4:] == ["work", "work!"]
    with pytest.raises(PacificCliError):
        profiles.remove("prod")
    assert len(forgotten) == 6, "a refused removal forgets nothing"


def test_credentials_are_never_written_into_something_left_under_a_guessable_name(
    tmp_path: Path,
) -> None:
    """The file that holds API keys was once staged as ``.credentials.json.<pid>.tmp``,
    opened to truncate: a link left there was written through."""
    profiles = _service(tmp_path)
    profiles.add("work", base_url=LOCAL, make_current=True)
    elsewhere = tmp_path / "somebody-elses.txt"
    elsewhere.write_text("theirs", encoding="utf-8")
    for name in (PACIFIC_CLI_CREDENTIALS_FILE_NAME, PACIFIC_CLI_CONFIG_FILE_NAME):
        (tmp_path / f".{name}.{os.getpid()}.tmp").symlink_to(elsewhere)

    profiles.save_credential(
        "work", credential=PacificCliApiKeyCredential(api_key=SecretStr("sk_secret"))
    )
    profiles.use("work")

    credentials = tmp_path / PACIFIC_CLI_CREDENTIALS_FILE_NAME
    assert elsewhere.read_text(encoding="utf-8") == "theirs"
    assert "sk_secret" in credentials.read_text(encoding="utf-8")
    assert stat.S_IMODE(credentials.stat().st_mode) == 0o600
    assert not credentials.is_symlink()


def test_the_egress_variable_replaces_the_profiles_and_serves_when_there_is_no_profile(
    tmp_path: Path,
) -> None:
    named = _service(tmp_path, egress_url="https://egress.ci.test/").resolve("prod")
    unnamed = _service(
        tmp_path, base_url=PROD, api_key="sk_agent", egress_url="https://egress.ci.test"
    ).resolve(None)
    neither = _service(tmp_path, base_url=PROD).resolve(None)

    assert named.egress_url == "https://egress.ci.test"
    assert unnamed.egress_url == "https://egress.ci.test"
    assert unnamed.name is None
    assert neither.egress_url is None


def test_a_config_file_from_before_agent_runs_still_reads(tmp_path: Path) -> None:
    (tmp_path / PACIFIC_CLI_CONFIG_FILE_NAME).write_text(
        '{"current_profile": "work", "profiles": {"work": {"base_url": '
        '"https://api.acme.test", "mcp_url": "https://mcp.acme.test"}, '
        '"old": {"base_url": "https://old.acme.test"}}}',
        encoding="utf-8",
    )

    profiles = _service(tmp_path)
    resolved = profiles.resolve(None)
    profiles.add(
        "work",
        base_url="https://api.acme.test",
        egress_url="https://egress.acme.test",
        make_current=True,
    )

    assert (resolved.name, resolved.egress_url) == ("work", None)
    assert resolved.mcp_url == "https://mcp.acme.test"
    assert profiles.resolve(None).egress_url == "https://egress.acme.test"
    assert profiles.resolve("old").egress_url is None


def test_an_egress_url_must_be_an_origin(tmp_path: Path) -> None:
    with pytest.raises(ValidationError):
        _service(tmp_path).add(
            "bad",
            base_url=PROD,
            egress_url="agent-egress.pacific.app",
            make_current=True,
        )
    assert "bad" not in _service(tmp_path).profiles()
