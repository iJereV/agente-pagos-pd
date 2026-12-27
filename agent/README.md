# shop agent

ADK agent (`shop_agent.agent.root_agent`) deployed to Agent Runtime (Vertex AI Agent
Engine). main-worker runs one turn per customer message or system event and sends
whatever text the agent returns. The agent never sends messages, moves money or reads
data directly: domain tools live in mcp-shop. Contracts:
[docs/contracts.md](../docs/contracts.md).

## Tools

| Tool | Where | Notes |
|---|---|---|
| `get_catalog()` | local | Static catalog (dog $1, penguin $3, capybara $5), cents plus a pesos label. |
| `request_sign_in()` | local | Sets `sign_in_requested=True` in session state; the reply may carry `{{SIGN_IN_LINK}}`, which main-worker removes; the link goes out as a WhatsApp button under the reply. |
| `get_balance`, `create_order`, `verify_receipt`, `get_order_status` | mcp-shop | `McpToolset` over streamable HTTP at `MCP_SHOP_URL`. |

Every MCP request carries `X-Turn-Token` (session state key `turn_token`, written by
main-worker before the turn), built per call by the toolset's `header_provider` (ADK calls
it with a `ReadonlyContext` before `tools/list` and every `tools/call`). mcp-shop takes the
customer's identity from it.

On Agent Runtime the agent runs as its Agent Identity, a per-engine principal
(`principal://agents.global.proj-<PROJECT_NUMBER>.system.id.goog/resources/aiplatform/<engine>`),
not a service account, and its engine is attached to an Agent Gateway. Every outbound call
goes through the gateway, which authorizes it against an IAM access policy: which MCP methods
and mcp-shop tools the project's agents may call, and which Google APIs they may reach
(`infra/terraform/agent_gateway.tf`). mcp-shop takes internal traffic only, so the gateway is
the only way in, and `MCP_SHOP_URL` is its plain deterministic URL
(`https://mcp-shop-<PROJECT_NUMBER>.<REGION>.run.app/mcp`). The agent sends no credential of
its own to mcp-shop.

Local runs and the evals call an mcp-shop on `localhost` with the same header and no gateway.

The instruction is served through an `InstructionProvider`, which makes ADK skip state
injection; otherwise `{{SIGN_IN_LINK}}` would be resolved as a state variable and fail.

## Environment

`MCP_SHOP_URL` (required at import), `AGENT_MODEL` (default `gemini-3.8-flash`, Gemini on Vertex AI; a
`vertex_ai/<publisher>/<model>` id selects an open model through LiteLLM instead),
`AGENT_MODEL_LOCATION` (default `global`: the Vertex AI location the model is called in,
independent of the region the agent runs in) and `MCP_TIMEOUT_SECONDS` (default `30`:
MCP session setup, long enough for an mcp-shop cold start).

## Deploy

### Scripted (used by CI)

```sh
export GOOGLE_CLOUD_PROJECT=my-project GOOGLE_CLOUD_LOCATION=us-central1
export MCP_SHOP_URL=https://mcp-shop-<PROJECT_NUMBER>.us-central1.run.app/mcp  # terraform output mcp_shop_url
export AGENT_STAGING_BUCKET=gs://my-project-agent-staging
export AGENT_GATEWAY=projects/my-project/locations/us-central1/agentGateways/shop-egress  # terraform output agent_gateway
export AGENT_INGRESS_GATEWAY=projects/my-project/locations/us-central1/agentGateways/shop-ingress  # terraform output agent_ingress_gateway
# export AGENT_RESOURCE_NAME=projects/.../locations/us-central1/reasoningEngines/...  # update in place
uv run python agent/deploy.py
```

`deploy.py` wraps the agent in `vertexai.agent_engines.AdkApp` and passes `env_vars`,
`requirements` and `extra_packages=["shop_agent"]`, and attaches the engine to
`AGENT_GATEWAY` (`agent_gateway_config.agent_to_anywhere_config`; required, since mcp-shop
is unreachable without it) and, in front of it, to `AGENT_INGRESS_GATEWAY`
(`agent_gateway_config.client_to_agent_config`; required, it screens every query and reply
with Model Armor, `infra/terraform/model_armor.tf`). Then:

- `AGENT_RESOURCE_NAME` names an engine whose `spec.identity_type` is `AGENT_IDENTITY`:
  `.update(name=...)` in place.
- Empty, or an engine that runs as a service account: `.create(...)` with
  `identity_type="AGENT_IDENTITY"`. An engine's identity cannot be changed, so the old
  engine is left untouched.

The last stdout line is the resource name, which main-worker needs as
`AGENT_RESOURCE_NAME`. A new engine needs no grant: the gateway's access policy covers every
agent identity of the project. See the cutover runbooks in
[docs/ci-cd.md](../docs/ci-cd.md#agent-gateway-cutover).

### Agents CLI (interactive alternative)

Google's [Agents CLI](https://google.github.io/agents-cli/) (`uv tool install
google-agents-cli`) can deploy ADK projects to Agent Runtime:

```sh
cd agent
agents-cli scaffold enhance --from-adk-project      # writes agents-cli-manifest.yaml only
agents-cli deploy --deployment-target agent_runtime \
  --project my-project --region us-central1 \
  --env-vars MCP_SHOP_URL=https://mcp-shop-<PROJECT_NUMBER>.us-central1.run.app/mcp,AGENT_MODEL=gemini-3.8-flash,AGENT_MODEL_LOCATION=global
```

Agents CLI deploys to Agent Runtime as a container that Agent Runtime builds from a
`Dockerfile` in the project directory (or from a prebuilt `--image`); `agent/` has no
`Dockerfile`, so one must be added first. A container-based agent is a different
resource from the source-based one `deploy.py` creates (an existing agent cannot switch
between the two), so set main-worker's `AGENT_RESOURCE_NAME` to whichever you deploy.
The tool is young and has not been exercised against this repository (nor with Agent
Identity or the Agent Gateway, which mcp-shop requires), so `deploy.py`
stays the reproducible path used by CI. See
[Deploy to Agent Runtime with Agents CLI](https://adk.dev/deploy/agent-runtime/agents-cli/).

## Test

```sh
uv run --package shop-agent pytest agent/tests
```
