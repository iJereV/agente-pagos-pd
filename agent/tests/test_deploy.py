import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest
from vertexai._genai.types import IdentityType

_spec = importlib.util.spec_from_file_location(
    "agent_deploy", Path(__file__).resolve().parents[1] / "deploy.py"
)
deploy_module = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(deploy_module)

LEGACY = "projects/1/locations/us-central1/reasoningEngines/111"
CURRENT = "projects/1/locations/us-central1/reasoningEngines/222"


def _engine(name: str, identity_type=None, service_account=None) -> SimpleNamespace:
    spec = SimpleNamespace(identity_type=identity_type, service_account=service_account)
    return SimpleNamespace(api_resource=SimpleNamespace(name=name, spec=spec))


class FakeAgentEngines:
    def __init__(self, engines: dict[str, SimpleNamespace]):
        self.engines = engines
        self.calls: list[tuple[str, dict]] = []

    def get(self, *, name):
        return self.engines[name]

    def update(self, *, name, agent, config):
        self.calls.append(("update", {"name": name, "config": config}))
        return self.engines[name]

    def create(self, *, agent, config):
        self.calls.append(("create", {"config": config}))
        return _engine("projects/1/locations/us-central1/reasoningEngines/new", "AGENT_IDENTITY")


def _client(engines: dict[str, SimpleNamespace]) -> SimpleNamespace:
    return SimpleNamespace(agent_engines=FakeAgentEngines(engines))


CONFIG = {"display_name": "shop-agent", "env_vars": {"MCP_SHOP_URL": "x"}}


@pytest.mark.parametrize(
    ("identity_type", "expected"),
    [
        (IdentityType.AGENT_IDENTITY, True),
        ("AGENT_IDENTITY", True),
        (IdentityType.SERVICE_ACCOUNT, False),
        (None, False),
    ],
)
def test_detects_agent_identity_engines(identity_type, expected: bool):
    assert deploy_module.runs_as_agent_identity(_engine(CURRENT, identity_type)) is expected


def test_engine_without_spec_is_not_agent_identity():
    engine = SimpleNamespace(api_resource=SimpleNamespace(name=CURRENT, spec=None))
    assert deploy_module.runs_as_agent_identity(engine) is False


def test_agent_identity_engine_is_updated_in_place():
    client = _client({CURRENT: _engine(CURRENT, IdentityType.AGENT_IDENTITY)})

    remote = deploy_module.deploy(client, object(), CONFIG, CURRENT)

    assert remote.api_resource.name == CURRENT
    assert client.agent_engines.calls == [("update", {"name": CURRENT, "config": CONFIG})]
    # The identity is fixed at creation; an update never sends it or a service account.
    assert "identity_type" not in CONFIG and "service_account" not in CONFIG


def test_service_account_engine_is_left_untouched_and_a_new_one_created():
    legacy = _engine(LEGACY, None, "sa-agent@p.iam.gserviceaccount.com")
    client = _client({LEGACY: legacy})

    remote = deploy_module.deploy(client, object(), CONFIG, LEGACY)

    assert remote.api_resource.name.endswith("/new")
    [(kind, call)] = client.agent_engines.calls
    assert kind == "create"
    assert call["config"] == {**CONFIG, "identity_type": "AGENT_IDENTITY"}
    assert "service_account" not in call["config"]


@pytest.mark.parametrize("resource_name", [None, ""])
def test_without_a_resource_name_a_new_agent_identity_engine_is_created(resource_name):
    client = _client({})

    deploy_module.deploy(client, object(), CONFIG, resource_name)

    assert client.agent_engines.calls == [
        ("create", {"config": {**CONFIG, "identity_type": "AGENT_IDENTITY"}})
    ]


GATEWAY = "projects/p/locations/us-central1/agentGateways/shop-egress"
INGRESS_GATEWAY = "projects/p/locations/us-central1/agentGateways/shop-ingress"
GATEWAY_CONFIG = {
    "agent_to_anywhere_config": {"agent_gateway": GATEWAY},
    "client_to_agent_config": {"agent_gateway": INGRESS_GATEWAY},
}


def test_gateway_config_attaches_the_engine_to_both_gateways():
    assert deploy_module.gateway_config(GATEWAY, INGRESS_GATEWAY) == {
        "agent_gateway_config": GATEWAY_CONFIG
    }


@pytest.mark.parametrize("resource_name", [CURRENT, None])
def test_both_update_and_create_keep_the_gateway(resource_name):
    config = {**CONFIG, **deploy_module.gateway_config(GATEWAY, INGRESS_GATEWAY)}
    client = _client({CURRENT: _engine(CURRENT, IdentityType.AGENT_IDENTITY)})

    deploy_module.deploy(client, object(), config, resource_name)

    [(_, call)] = client.agent_engines.calls
    assert call["config"]["agent_gateway_config"] == GATEWAY_CONFIG


@pytest.mark.parametrize("value", [None, "", "  "])
def test_main_requires_the_agent_gateway(monkeypatch, value):
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "p")
    monkeypatch.setenv("MCP_SHOP_URL", "https://mcp-shop-1.us-central1.run.app/mcp")
    if value is None:
        monkeypatch.delenv("AGENT_GATEWAY", raising=False)
    else:
        monkeypatch.setenv("AGENT_GATEWAY", value)

    with pytest.raises(SystemExit, match="AGENT_GATEWAY is required"):
        deploy_module.main()


@pytest.mark.parametrize("value", [None, "", "  "])
def test_main_requires_the_ingress_gateway(monkeypatch, value):
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "p")
    monkeypatch.setenv("MCP_SHOP_URL", "https://mcp-shop-1.us-central1.run.app/mcp")
    monkeypatch.setenv("AGENT_GATEWAY", GATEWAY)
    if value is None:
        monkeypatch.delenv("AGENT_INGRESS_GATEWAY", raising=False)
    else:
        monkeypatch.setenv("AGENT_INGRESS_GATEWAY", value)

    with pytest.raises(SystemExit, match="AGENT_INGRESS_GATEWAY is required"):
        deploy_module.main()


def test_runtime_requirements_support_agent_identity():
    requirements = " ".join(deploy_module.REQUIREMENTS)
    assert "google-cloud-aiplatform[agent_engines,adk]>=2.11" in requirements
    assert "google-auth[requests,aiohttp]>=2.62" in requirements


def test_importing_deploy_does_not_import_the_agent():
    """The agent reads its environment at import; deploy must set the defaults first.

    Importing any shop_agent module runs the package __init__, which imports the
    agent, so deploy.py must not import from shop_agent at module level.
    """
    import subprocess
    import sys

    script = (
        "import importlib.util, sys\n"
        f"spec = importlib.util.spec_from_file_location('d', {str(Path(__file__).resolve().parents[1] / 'deploy.py')!r})\n"
        "spec.loader.exec_module(importlib.util.module_from_spec(spec))\n"
        "assert not [m for m in sys.modules if m.split('.')[0] == 'shop_agent'], 'shop_agent imported'\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", script], check=False, capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr
