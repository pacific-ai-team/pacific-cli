"""``pacific samples``: what ``list`` prints, and what ``copy`` writes and tells you to run next."""

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from pacific_cli.main import pacific_cli


def test_list_json_names_every_sample() -> None:
    result = CliRunner().invoke(pacific_cli, ["samples", "list", "--json"])
    assert result.exit_code == 0, result.output
    names = [sample["file_name"] for sample in json.loads(result.stdout)]
    assert "helios-ridge-q3-2026-update.pdf" in names
    assert len(names) == 4


def test_copy_defaults_to_pacific_samples_and_prints_the_upload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(pacific_cli, ["samples", "copy"])
    assert result.exit_code == 0, result.output
    written = result.stdout.split()
    assert written[0] == "pacific-samples/helios-ridge-q3-2026-update.pdf"
    assert all((tmp_path / path).is_file() for path in written)
    assert (
        "pacific documents upload pacific-samples/*.pdf "
        "-l board -a deal_stage=diligence --wait"
    ) in result.stderr


def test_copy_twice_refuses_without_overwrite(tmp_path: Path) -> None:
    runner = CliRunner()
    target = str(tmp_path / "my samples")
    assert runner.invoke(pacific_cli, ["samples", "copy", target]).exit_code == 0
    again = runner.invoke(pacific_cli, ["samples", "copy", target])
    assert again.exit_code == 1
    assert "--overwrite" in again.stderr
    replaced = runner.invoke(pacific_cli, ["samples", "copy", target, "--overwrite"])
    assert replaced.exit_code == 0
    assert f"'{target}'/*.pdf" in replaced.stderr
