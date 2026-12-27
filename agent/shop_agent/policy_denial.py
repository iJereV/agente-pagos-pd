"""Tells a call the Agent Gateway's access policy denied apart from a failing mcp-shop.

When the policy denies a call, the gateway answers HTTP 403 with a short body that is
not JSON-RPC. The MCP client turns any such status into the same generic error it uses
when mcp-shop is down, so the model would tell the customer to try again later, which
never helps for a denial. mcp-shop itself never answers 403, so on this connection a 403
always means the policy said no.

The transport below rewrites that 403 into a JSON-RPC error with a fixed message, which
the MCP client passes through and ADK hands to the agent as the tool result
``{"error": "MCP tool execution failed: policy_denied"}``. `replace_policy_denial`, an
after_tool_callback, turns that into the outcome ``{"status": "not_allowed"}`` the
instruction explains to the model.
"""

import json
from typing import Any

import httpx2
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.mcp_tool import mcp_session_manager
from google.adk.tools.tool_context import ToolContext
from mcp.shared._httpx_utils import MCP_DEFAULT_SSE_READ_TIMEOUT, MCP_DEFAULT_TIMEOUT

POLICY_DENIED = "policy_denied"
# Application-defined JSON-RPC error code (the -32000 to -32099 server range).
POLICY_DENIED_CODE = -32001
NOT_ALLOWED: dict[str, Any] = {"status": "not_allowed"}

_DENIAL_BODY = json.dumps(
    {"jsonrpc": "2.0", "id": None, "error": {"code": POLICY_DENIED_CODE, "message": POLICY_DENIED}}
).encode()


class PolicyDenialTransport(httpx2.AsyncBaseTransport):
    """Rewrites a gateway 403 into a JSON-RPC error; every other response passes as is."""

    def __init__(self, inner: httpx2.AsyncBaseTransport) -> None:
        self._inner = inner

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        response = await self._inner.handle_async_request(request)
        if response.status_code != 403:
            return response
        # Release the original connection before replacing its response.
        await response.aclose()
        return httpx2.Response(
            403,
            headers={"content-type": "application/json"},
            content=_DENIAL_BODY,
            request=request,
        )

    async def aclose(self) -> None:
        await self._inner.aclose()


def create_policy_aware_client(
    headers: dict[str, str] | None = None,
    timeout: httpx2.Timeout | None = None,
    auth: httpx2.Auth | None = None,
) -> httpx2.AsyncClient:
    """`mcp.shared._httpx_utils.create_mcp_http_client` with `PolicyDenialTransport`.

    Same defaults (30 s, 300 s read, no redirect following). With an explicit transport
    httpx2 ignores proxy environment variables; nothing on this connection sets them.
    """
    if timeout is None:
        timeout = httpx2.Timeout(MCP_DEFAULT_TIMEOUT, read=MCP_DEFAULT_SSE_READ_TIMEOUT)
    return httpx2.AsyncClient(
        headers=headers,
        timeout=timeout,
        auth=auth,
        transport=PolicyDenialTransport(httpx2.AsyncHTTPTransport()),
    )


def wrap_adk_mtls_transport() -> None:
    """Puts `PolicyDenialTransport` under ADK's mTLS client too.

    On Agent Runtime the engine has a workload certificate, and ADK then ignores
    ``httpx_client_factory`` and builds the MCP client with its private
    ``_create_mtls_client_factory``. Wrapping that function's transport is the only
    hook ADK leaves; `test_policy_denial` fails if ADK renames or drops it. Idempotent.
    """
    original = mcp_session_manager._create_mtls_client_factory
    if getattr(original, "_wraps_policy_denial", False):
        return

    def factory_with_policy_denial(mtls_transport):  # type: ignore[no-untyped-def]
        return original(PolicyDenialTransport(mtls_transport))

    factory_with_policy_denial._wraps_policy_denial = True  # type: ignore[attr-defined]
    mcp_session_manager._create_mtls_client_factory = factory_with_policy_denial


def replace_policy_denial(
    tool: BaseTool, args: dict[str, Any], tool_context: ToolContext, tool_response: Any
) -> dict[str, Any] | None:
    """ADK after_tool_callback: a policy denial becomes ``not_allowed``; None keeps the rest."""
    if isinstance(tool_response, dict) and POLICY_DENIED in str(tool_response.get("error", "")):
        return dict(NOT_ALLOWED)
    return None
