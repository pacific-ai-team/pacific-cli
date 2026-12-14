"""The run file: owner-only, replaced whole, gone after ``end``, and never quoted in an error."""

import os
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import SecretStr

from pacific_cli.agent_run.keys import PacificCliAgentRunKeyPair
from pacific_cli.agent_run.store import PacificCliAgentRunStore
from pacific_cli.agent_run.types import (
    PacificCliAgentRunIdentityToken,
    PacificCliAgentRunSavedRun,
)
from pacific_cli.auth.config import PacificCliSettings
from pacific_cli.auth.types import PacificCliError

LOCK_TIMEOUT = timedelta(seconds=5)


def _run(key: PacificCliAgentRunKeyPair) -> PacificCliAgentRunSavedRun:
    return PacificCliAgentRunSavedRun(
        private_key=key.seed(),
        public_key=key.public_jwk(),
        identity_token=PacificCliAgentRunIdentityToken("aGVhZGVy.Y2xhaW1z.c2ln"),
        workload=(
            "wimse://pacific.test/organizations/019b0000-0000-7000-8000-000000000001"
            f"/agents/019b0000-0000-7000-8000-000000000002/runs/{key.run_id()}"
        ),
        expires_at=datetime(2026, 12, 10, 12, 15, tzinfo=UTC),
        api_url="https://api.pacific.test",
        egress_url="https://egress.pacific.test",
    )


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def test_a_saved_run_is_owner_only_in_owner_only_directories(tmp_path: Path) -> None:
    path = tmp_path / "config" / "agent-runs" / "agent.json"
    store = PacificCliAgentRunStore(path, lock_timeout=LOCK_TIMEOUT)
    key = PacificCliAgentRunKeyPair.generate()

    store.save(_run(key))

    assert _mode(path) == 0o600
    assert _mode(path.parent) == 0o700
    assert _mode(path.parent.parent) == 0o700
    assert store.load() == _run(key)
    assert not list(path.parent.glob("*.tmp"))


def test_a_directory_that_was_already_there_is_left_as_it_was(tmp_path: Path) -> None:
    shared = tmp_path / "shared"
    shared.mkdir(mode=0o755)
    store = PacificCliAgentRunStore(shared / "run.json", lock_timeout=LOCK_TIMEOUT)

    store.save(_run(PacificCliAgentRunKeyPair.generate()))

    assert _mode(shared) == 0o755
    assert _mode(shared / "run.json") == 0o600


def test_saving_again_replaces_the_run_and_keeps_the_file_owner_only(
    tmp_path: Path,
) -> None:
    store = PacificCliAgentRunStore(tmp_path / "run.json", lock_timeout=LOCK_TIMEOUT)
    first, second = (
        PacificCliAgentRunKeyPair.generate(),
        PacificCliAgentRunKeyPair.generate(),
    )
    store.save(_run(first))
    store.path.chmod(0o644)

    store.save(_run(second))

    loaded = store.load()
    assert loaded is not None
    assert loaded.public_key == second.public_jwk()
    assert first.seed().get_secret_value() not in store.path.read_text(encoding="utf-8")
    assert _mode(store.path) == 0o600


def test_a_save_leaves_only_the_run_file_and_its_lock(tmp_path: Path) -> None:
    store = PacificCliAgentRunStore(
        tmp_path / "run.json", lock_timeout=timedelta(seconds=1)
    )

    store.save(_run(PacificCliAgentRunKeyPair.generate()))
    store.save(_run(PacificCliAgentRunKeyPair.generate()))

    assert sorted(path.name for path in tmp_path.iterdir()) == [
        "run.json",
        "run.json.lock",
    ]


def test_a_save_that_fails_leaves_no_copy_of_the_key_and_the_old_run_in_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = PacificCliAgentRunStore(
        tmp_path / "run.json", lock_timeout=timedelta(seconds=1)
    )
    first = _run(PacificCliAgentRunKeyPair.generate())
    store.save(first)

    def refuse(source: Path, target: Path) -> None:
        raise OSError("the disk is full")

    second = PacificCliAgentRunKeyPair.generate()
    monkeypatch.setattr(os, "replace", refuse)
    with pytest.raises(PacificCliError) as raised:
        store.save(_run(second))
    monkeypatch.undo()

    message = raised.value.format_message()
    assert message == (
        f"Could not write the run file {tmp_path / 'run.json'}: the disk is full"
    )
    assert second.seed().get_secret_value() not in message

    assert sorted(path.name for path in tmp_path.iterdir()) == [
        "run.json",
        "run.json.lock",
    ]
    assert store.load() == first


def test_the_key_is_never_written_into_a_file_someone_left_ready(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``--run-file`` can point into a directory others write to. A file or a
    link already under the name the key is first written to is not written
    into: the save fails and the key reaches nobody's file."""
    monkeypatch.setattr("secrets.token_hex", lambda size: "00" * size)
    elsewhere = tmp_path / "somebody-elses.txt"
    elsewhere.write_text("", encoding="utf-8")
    (tmp_path / ".run.json.0000000000000000.tmp").symlink_to(elsewhere)
    store = PacificCliAgentRunStore(
        tmp_path / "run.json", lock_timeout=timedelta(seconds=1)
    )

    with pytest.raises(PacificCliError, match="Could not write the run file"):
        store.save(_run(PacificCliAgentRunKeyPair.generate()))

    assert elsewhere.read_text(encoding="utf-8") == ""
    assert not (tmp_path / "run.json").exists()


def test_a_link_left_where_the_lock_goes_is_a_one_line_error_and_is_not_followed(
    tmp_path: Path,
) -> None:
    """Nothing is read or written through it, and the command does not end in a traceback."""
    elsewhere = tmp_path / "somebody-elses.txt"
    elsewhere.write_text("theirs", encoding="utf-8")
    (tmp_path / "run.json.lock").symlink_to(elsewhere)
    store = PacificCliAgentRunStore(
        tmp_path / "run.json", lock_timeout=timedelta(seconds=1)
    )
    key = PacificCliAgentRunKeyPair.generate()

    with pytest.raises(PacificCliError) as saved:
        store.save(_run(key))
    with pytest.raises(PacificCliError) as deleted:
        store.delete()

    for raised in (saved, deleted):
        message = raised.value.format_message()
        assert message.startswith(
            f"Could not lock the run file with {tmp_path / 'run.json.lock'}: "
        )
        assert key.seed().get_secret_value() not in message
    assert elsewhere.read_text(encoding="utf-8") == "theirs"
    assert not (tmp_path / "run.json").exists()


def test_a_command_that_waited_on_the_lock_and_a_later_one_take_turns(
    tmp_path: Path,
) -> None:
    """``delete`` leaves the lock file, so every store for a path locks the one file.

    Were it deleted, a store that already held the old file open and a store
    that made a new one would each hold a lock, and neither would wait.
    """
    path = tmp_path / "run.json"
    ending = PacificCliAgentRunStore(path, lock_timeout=timedelta(seconds=1))
    later = PacificCliAgentRunStore(path, lock_timeout=timedelta(milliseconds=50))
    ending.save(_run(PacificCliAgentRunKeyPair.generate()))
    lock_file = tmp_path / "run.json.lock"
    before = lock_file.stat().st_ino

    assert ending.delete()

    assert lock_file.stat().st_ino == before
    with ending.locked():
        with pytest.raises(PacificCliError, match="Another pacific command has held"):
            later.save(_run(PacificCliAgentRunKeyPair.generate()))
    later.save(_run(PacificCliAgentRunKeyPair.generate()))
    assert later.load() is not None


def test_the_file_holds_the_key_and_the_model_does_not_show_it(tmp_path: Path) -> None:
    store = PacificCliAgentRunStore(tmp_path / "run.json", lock_timeout=LOCK_TIMEOUT)
    key = PacificCliAgentRunKeyPair.generate()
    seed = key.seed().get_secret_value()

    store.save(_run(key))

    loaded = store.load()
    assert loaded is not None
    assert seed in store.path.read_text(encoding="utf-8")
    assert seed not in f"{loaded!r} {loaded} {loaded.model_dump()}"
    assert loaded.private_key.get_secret_value() == seed


def test_ending_deletes_the_file_keeps_its_lock_and_says_whether_there_was_one(
    tmp_path: Path,
) -> None:
    store = PacificCliAgentRunStore(
        tmp_path / "runs" / "run.json", lock_timeout=LOCK_TIMEOUT
    )
    nothing_yet = store.delete()
    store.save(_run(PacificCliAgentRunKeyPair.generate()))

    deleted = store.delete()
    again = store.delete()

    assert (nothing_yet, deleted, again) == (False, True, False)
    assert store.load() is None
    # The lock is never deleted: a command that waited on it holds the file it
    # opened, and one made anew in its place would be a second lock.
    assert [path.name for path in (tmp_path / "runs").iterdir()] == ["run.json.lock"]
    assert not (tmp_path / "nowhere").exists()


def test_no_run_is_none_and_a_missing_directory_is_not_made_to_find_out(
    tmp_path: Path,
) -> None:
    store = PacificCliAgentRunStore(
        tmp_path / "not-yet" / "run.json", lock_timeout=LOCK_TIMEOUT
    )

    assert store.load() is None
    assert store.delete() is False
    assert not (tmp_path / "not-yet").exists()


@pytest.mark.parametrize(
    "damage",
    [
        lambda text, seed: text.replace(seed, seed + "x", 1).replace(
            '"egress_url"', '"egress"'
        ),
        lambda text, seed: text[: len(text) // 2],
        lambda text, seed: text.replace(
            '"https://api.pacific.test"', '"not a url ' + seed + '"'
        ),
    ],
)
def test_a_damaged_run_file_is_named_and_never_quoted(tmp_path: Path, damage) -> None:
    store = PacificCliAgentRunStore(tmp_path / "run.json", lock_timeout=LOCK_TIMEOUT)
    key = PacificCliAgentRunKeyPair.generate()
    seed = key.seed().get_secret_value()
    store.save(_run(key))
    store.path.write_text(
        damage(store.path.read_text(encoding="utf-8"), seed), encoding="utf-8"
    )

    with pytest.raises(PacificCliError) as raised:
        store.load()

    message = raised.value.format_message()
    assert str(store.path) in message
    assert "pacific agent-run end" in message
    # Not the key, not any part of it long enough to matter, and no chained
    # exception that would print the file's contents under a traceback.
    assert seed not in message
    assert seed[:16] not in message
    assert raised.value.__cause__ is None
    assert raised.value.__suppress_context__


def test_a_profiles_run_is_kept_under_the_configuration_directory(
    tmp_path: Path,
) -> None:
    settings = PacificCliSettings(config_dir=tmp_path / "config")

    named = PacificCliAgentRunStore.for_profile("staging", settings=settings)
    unnamed = PacificCliAgentRunStore.for_profile(None, settings=settings)

    assert named.path == tmp_path / "config" / "agent-runs" / "staging.json"
    assert unnamed.path == tmp_path / "config" / "agent-runs" / "_environment.json"


def test_a_second_command_waits_for_the_lock_and_then_says_who_holds_it(
    tmp_path: Path,
) -> None:
    path = tmp_path / "run.json"
    holder = PacificCliAgentRunStore(path, lock_timeout=LOCK_TIMEOUT)
    waiter = PacificCliAgentRunStore(path, lock_timeout=timedelta(seconds=0.2))

    with (
        holder.locked(),
        pytest.raises(PacificCliError, match="Another pacific command"),
    ):
        waiter.save(_run(PacificCliAgentRunKeyPair.generate()))

    assert waiter.load() is None


def test_a_private_key_field_is_a_secret_in_the_model() -> None:
    run = _run(PacificCliAgentRunKeyPair.generate())

    assert isinstance(run.private_key, SecretStr)
    assert "**********" in repr(run)
