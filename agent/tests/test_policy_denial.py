import httpx2
import pytest
from google.adk.tools.mcp_tool import mcp_session_manager
from mcp.types import JSONRPCError
from shop_agent.agent import root_agent, shop_tools
from shop_agent.policy_denial import (
    POLICY_DENIED_CODE,
    PolicyDenialTransport,
    create_policy_aware_client,
    replace_policy_denial,
    wrap_adk_mtls_transport,
)

URL = "https://gateway.example/mcp"


def client_answering(status: int, body: bytes, content_type: str) -> httpx2.AsyncClient:
    inner = httpx2.MockTransport(
        lambda request: httpx2.Response(
            status, headers={"content-type": content_type}, content=body
        )
    )
    return httpx2.AsyncClient(transport=PolicyDenialTransport(inner))


async def test_a_gateway_403_becomes_a_json_rpc_policy_denial() -> None:
    async with client_answering(403, b"RBAC: access denied", "text/plain") as client:
        response = await client.post(URL, json={})

    assert response.status_code == 403
    assert response.headers["content-type"] == "application/json"
    error = JSONRPCError.model_validate_json(response.content)
    assert (error.id, error.error.code, error.error.message) == (
        None,
        POLICY_DENIED_CODE,
        "policy_denied",
    )


@pytest.mark.parametrize(
    ("status", "body", "content_type"),
    [
        (200, b'{"jsonrpc":"2.0","id":1,"result":{}}', "application/json"),
        (500, b"upstream failed", "text/plain"),
    ],
)
async def test_other_responses_pass_through(status: int, body: bytes, content_type: str) -> None:
    async with client_answering(status, body, content_type) as client:
        response = await client.post(URL, json={})

    assert (response.status_code, response.content) == (status, body)
    assert response.headers["content-type"] == content_type


async def test_factory_keeps_the_mcp_client_defaults() -> None:
    async with create_policy_aware_client(headers={"X-Turn-Token": "t"}) as client:
        assert client.headers["X-Turn-Token"] == "t"
        assert (client.timeout.connect, client.timeout.read) == (30.0, 300.0)
        assert client.follow_redirects is False


def test_policy_denial_becomes_not_allowed() -> None:
    denied = {"error": "MCP tool execution failed: policy_denied"}

    assert replace_policy_denial(None, {}, None, denied) == {"status": "not_allowed"}


@pytest.mark.parametrize(
    "result",
    [
        {"error": "MCP tool execution failed: Server returned an error response"},
        {"status": "ok", "balance_cents": 500},
        "plain text",
    ],
)
def test_other_results_are_unchanged(result) -> None:
    assert replace_policy_denial(None, {}, None, result) is None


def test_agent_wires_the_transport_and_the_callback() -> None:
    params = shop_tools.connection_params
    assert params.httpx_client_factory is create_policy_aware_client
    assert root_agent.after_tool_callback is replace_policy_denial


async def test_adk_mtls_client_gets_the_policy_denial_transport() -> None:
    # ADK's private hook must still exist; this fails loudly if an upgrade drops it.
    assert callable(mcp_session_manager._create_mtls_client_factory)
    wrap_adk_mtls_transport()
    wrap_adk_mtls_transport()  # idempotent
    mtls = httpx2.MockTransport(
        lambda request: httpx2.Response(
            403, headers={"content-type": "text/plain"}, content=b"denied"
        )
    )
    factory = mcp_session_manager._create_mtls_client_factory(mtls)

    async with factory() as client:
        response = await client.post(URL, json={})

    assert response.headers["content-type"] == "application/json"
    assert JSONRPCError.model_validate_json(response.content).error.code == POLICY_DENIED_CODE
