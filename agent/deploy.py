"""Deploys the shop agent to Agent Runtime (Vertex AI Agent Engine).

Configuration comes from the environment (the same variables CI sets):

    GOOGLE_CLOUD_PROJECT    project id
    GOOGLE_CLOUD_LOCATION   region, default us-central1
    MCP_SHOP_URL            https://mcp-shop-<project_number>.<region>.run.app/mcp
    AGENT_GATEWAY           projects/<project>/locations/<region>/agentGateways/<name>, the
                            Agent Gateway the engine sends its egress through (terraform
                            output agent_gateway); mcp-shop is only reachable through it
    AGENT_INGRESS_GATEWAY   projects/<project>/locations/<region>/agentGateways/<name>, the
                            Agent Gateway in front of the engine that screens every query
                            and reply with Model Armor (terraform output
                            agent_ingress_gateway)
    AGENT_MODEL             optional, default gemini-3.8-flash (vertex_ai/<publisher>/<id>
                            selects a Vertex AI open model through LiteLLM)
    AGENT_MODEL_LOCATION    optional, default global (where the model is served)
    MCP_TIMEOUT_SECONDS     optional, default 30 (MCP session setup, covers cold starts)
    AGENT_STAGING_BUCKET    gs://... bucket where the SDK stages the build
    AGENT_RESOURCE_NAME     optional; updated in place if it runs as an Agent Identity
    PAYMENT_ALIAS, PAYMENT_CVU, PAYMENT_HOLDER
                            where customers transfer to (alias or CVU required)

    uv run python agent/deploy.py

The agent runs as its Agent Identity (identity_type AGENT_IDENTITY), never as a
service account. An engine's identity cannot be changed, so when AGENT_RESOURCE_NAME
is empty or names an engine that does not run as an Agent Identity, a new engine is
created and the old one is left untouched. Both a created and an updated engine are
attached to AGENT_GATEWAY (egress) and AGENT_INGRESS_GATEWAY (ingress).

The last line of stdout is the resource name `projects/.../reasoningEngines/...`.
"""

import os
import sys
from pathlib import Path
from typing import Any

# Agent Runtime unpickles the agent on Python 3.12. Closures are pickled by
# value as bytecode, which is not portable across minor versions: deploying
# from another version crashes the remote agent (segfault on first tool call).
RUNTIME_PYTHON = (3, 12)
if sys.version_info[:2] != RUNTIME_PYTHON:
    sys.exit(
        f"agent/deploy.py must run on Python {'.'.join(map(str, RUNTIME_PYTHON))} "
        f"(the Agent Runtime version), not {sys.version.split()[0]}."
    )

import cloudpickle
import pydantic
import vertexai
from vertexai.agent_engines import AdkApp

# Nothing from shop_agent is imported at module level: importing any of its modules
# runs shop_agent/__init__.py, which imports the agent, and the agent reads its
# environment at import. main() imports it only after setting the defaults below.

AGENT_DIR = Path(__file__).resolve().parent
PACKAGE = "shop_agent"
AGENT_IDENTITY = "AGENT_IDENTITY"
# Defaults for the variables the deployed agent reads at import time.
AGENT_ENV_DEFAULTS = {
    # Gemini on Vertex AI; a vertex_ai/<publisher>/<id> id selects an open model (MaaS).
    "AGENT_MODEL": "gemini-3.8-flash",
    "AGENT_MODEL_LOCATION": "global",
    "MCP_TIMEOUT_SECONDS": "30",
}
REQUIREMENTS = [
    "google-cloud-aiplatform[agent_engines,adk]>=2.11",
    "google-adk[mcp]>=2.15",
    # >=2.62: Agent Identity credentials. aiohttp: on Agent Runtime, ADK's MCP client
    # connects through google-auth's async session, which needs it.
    "google-auth[requests,aiohttp]>=2.62",
    "litellm>=1.84",
    # The agent is pickled locally and unpickled remotely: pin the same versions.
    f"cloudpickle=={cloudpickle.__version__}",
    f"pydantic=={pydantic.VERSION}",
]


def gateway_config(egress_gateway: str, ingress_gateway: str) -> dict[str, Any]:
    """Engine config that puts the agent between its two Agent Gateways.

    All of the agent's egress goes through ``egress_gateway``; every query to the engine
    (and its reply) goes through ``ingress_gateway``.
    """
    return {
        "agent_gateway_config": {
            "agent_to_anywhere_config": {"agent_gateway": egress_gateway},
            "client_to_agent_config": {"agent_gateway": ingress_gateway},
        }
    }


def runs_as_agent_identity(engine: Any) -> bool:
    """Whether a deployed engine runs as its Agent Identity (not a service account)."""
    spec = getattr(engine.api_resource, "spec", None)
    identity_type = getattr(spec, "identity_type", None)
    return getattr(identity_type, "value", identity_type) == AGENT_IDENTITY


def deploy(client: Any, app: Any, config: dict[str, Any], resource_name: str | None) -> Any:
    """Updates the Agent Identity engine ``resource_name``, or creates a new one.

    An engine that runs as a service account is never updated: its identity cannot
    be switched in place, so a new engine is created and the old one is left as is.
    """
    if resource_name:
        current = client.agent_engines.get(name=resource_name)
        if runs_as_agent_identity(current):
            _log(f"Updating {resource_name} in place (Agent Identity).")
            return client.agent_engines.update(name=resource_name, agent=app, config=config)
        _log(f"{resource_name} does not run as an Agent Identity; creating a new engine.")
    return client.agent_engines.create(
        agent=app, config={**config, "identity_type": AGENT_IDENTITY}
    )


def _log(message: str) -> None:
    # stdout is reserved for the resource name (last line).
    print(message, file=sys.stderr)


def main() -> None:
    project = os.environ["GOOGLE_CLOUD_PROJECT"]
    location = os.environ.get("GOOGLE_CLOUD_LOCATION", "us-central1")
    resource_name = os.environ.get("AGENT_RESOURCE_NAME")
    # mcp-shop takes only internal traffic: an engine outside the gateway cannot reach it.
    gateway = os.environ.get("AGENT_GATEWAY", "").strip()
    if not gateway:
        sys.exit(
            "AGENT_GATEWAY is required: the Agent Gateway resource name "
            "(terraform -chdir=infra/terraform output -raw agent_gateway)."
        )
    # Model Armor screens every customer turn at the ingress gateway.
    ingress_gateway = os.environ.get("AGENT_INGRESS_GATEWAY", "").strip()
    if not ingress_gateway:
        sys.exit(
            "AGENT_INGRESS_GATEWAY is required: the ingress Agent Gateway resource name "
            "(terraform -chdir=infra/terraform output -raw agent_ingress_gateway)."
        )
    # The deployed agent reads these at import time; the local import below needs them too.
    for name, default in AGENT_ENV_DEFAULTS.items():
        os.environ.setdefault(name, default)
    env_vars = {name: os.environ[name] for name in ("MCP_SHOP_URL", *AGENT_ENV_DEFAULTS)}
    # LiteLLM reads the project for Vertex AI open models from here.
    env_vars["VERTEXAI_PROJECT"] = project

    # extra_packages are archived relative to the working directory.
    os.chdir(AGENT_DIR)
    from shop_agent.agent import root_agent
    from shop_agent.tools import PAYMENT_ENV

    # Where customers pay; get_payment_details only repeats these values.
    env_vars |= {name: os.environ[name] for name in PAYMENT_ENV.values() if os.environ.get(name)}

    config = {
        "display_name": "shop-agent",
        "staging_bucket": os.environ["AGENT_STAGING_BUCKET"],
        "requirements": REQUIREMENTS,
        "extra_packages": [PACKAGE],
        "env_vars": env_vars,
        **gateway_config(gateway, ingress_gateway),
    }
    client = vertexai.Client(project=project, location=location)
    remote = deploy(client, AdkApp(agent=root_agent), config, resource_name)
    _log(f"Agent Identity: {getattr(remote.api_resource.spec, 'effective_identity', None)}")
    print(remote.api_resource.name)


if __name__ == "__main__":
    main()
