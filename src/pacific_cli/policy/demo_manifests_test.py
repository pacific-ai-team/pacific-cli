"""Every demo's manifests, through the CLI's own parse and ``apply --dry-run``.

A demo is the first policy file most people copy, so each one must be a kind
the pinned server API has, in its ``api_version``, and must reach the route
``pacific policy ls`` lists by default when it is a permission policy. The
dry run goes to a fake that answers as the server's ``PolicyDryRunResponse``
and writes nothing; ``e2e/`` runs the same files against a real server.
"""

from pathlib import Path

import httpx
import pytest
import yaml
from click.testing import CliRunner
from pydantic import SecretStr

from pacific_cli.auth.config import PacificCliEnvironment, PacificCliSettings
from pacific_cli.auth.runtime import PacificCliRuntime
from pacific_cli.auth.types import PacificCliApiKeyCredential
from pacific_cli.policy.commands import policy_group
from pacific_cli.policy.config import PACIFIC_CLI_POLICY_API_VERSION
from pacific_cli.policy.service import PacificCliPolicyService
from pacific_cli.policy.service_test import FakePolicyApi
from pacific_cli.policy.types import PacificCliPolicyKind, PacificCliPolicyObjectKind

DEMOS = Path(__file__).resolve().parents[3] / "demos"
MANIFESTS = sorted(
    path
    for folder in ("policies", "agents")
    for path in DEMOS.glob(f"*/{folder}/*.yaml")
)
#: The manifest the review named: the agent-run demo's grant on the stored key.
SUPPORT_BOT_POLICY = DEMOS / "agent_run_claude/policies/support-bot-pacific-api.yaml"


def _runtime(tmp_path: Path, api: FakePolicyApi) -> PacificCliRuntime:
    runtime = PacificCliRuntime(
        PacificCliSettings(config_dir=tmp_path / "config"),
        environment=PacificCliEnvironment(profile=None, api_key=None, base_url=None),
        http=httpx.Client(transport=httpx.MockTransport(api.handle)),
        requested_profile=None,
    )
    runtime.profiles.add("demo", base_url="http://pacific.test", make_current=True)
    runtime.profiles.save_credential(
        "demo", credential=PacificCliApiKeyCredential(api_key=SecretStr("sk_admin"))
    )
    return runtime


def test_the_demos_have_manifests_to_check() -> None:
    assert SUPPORT_BOT_POLICY in MANIFESTS
    assert len(MANIFESTS) >= 5


@pytest.mark.parametrize(
    "manifest", MANIFESTS, ids=[str(path.relative_to(DEMOS)) for path in MANIFESTS]
)
def test_each_demo_manifest_parses_and_dry_runs_on_its_kinds_route(
    tmp_path: Path, manifest: Path
) -> None:
    raw = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    document = PacificCliPolicyService.read_document(manifest)
    api = FakePolicyApi()

    result = CliRunner().invoke(
        policy_group,
        ["apply", "-f", str(manifest), "--dry-run", "--accept-mcp-terms"],
        obj=_runtime(tmp_path, api),
    )

    assert raw["api_version"] == PACIFIC_CLI_POLICY_API_VERSION
    assert result.exit_code == 0, result.output
    (write,) = api.writes
    assert write.url.path == (
        f"/public/v1/policy/{document.kind.route.value}/{document.metadata.name}"
    )
    assert write.url.params["dry_run"] == "true"
    assert api.versions == {}, "a dry run writes nothing"


def test_the_agent_run_demo_policy_is_the_kind_policy_ls_lists_by_default(
    tmp_path: Path,
) -> None:
    document = PacificCliPolicyService.read_document(SUPPORT_BOT_POLICY)
    api = FakePolicyApi()
    runtime = _runtime(tmp_path, api)

    applied = CliRunner().invoke(
        policy_group, ["apply", "-f", str(SUPPORT_BOT_POLICY)], obj=runtime
    )
    listed = CliRunner().invoke(
        policy_group, ["ls"], obj=runtime, env={"COLUMNS": "200"}
    )

    assert document.kind is PacificCliPolicyObjectKind.PERMISSION_POLICY
    assert document.kind.route is PacificCliPolicyKind.PERMISSION_POLICIES
    assert applied.exit_code == 0, applied.output
    assert listed.exit_code == 0, listed.output
    assert "support-bot-pacific-api" in listed.output
