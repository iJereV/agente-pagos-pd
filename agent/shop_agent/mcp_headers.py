"""Per-request headers for the mcp-shop connection.

ADK calls the header provider with a ReadonlyContext before listing and before
calling MCP tools, so every request carries headers built from the current session.

The only header is the turn token, which mcp-shop verifies to know the customer. The
agent itself is not authenticated here: on Agent Runtime its calls go through the
Agent Gateway, which authorizes them against an IAM access policy, and mcp-shop only
accepts traffic that comes through it (infra/terraform/agent_gateway.tf).
"""

from collections.abc import Awaitable, Callable

from google.adk.agents.readonly_context import ReadonlyContext

TURN_TOKEN_STATE_KEY = "turn_token"
TURN_TOKEN_HEADER = "X-Turn-Token"

HeaderProvider = Callable[[ReadonlyContext], Awaitable[dict[str, str]]]


def make_header_provider() -> HeaderProvider:
    """Builds the header provider: the session's turn token, when there is one."""

    async def provide(context: ReadonlyContext) -> dict[str, str]:
        turn_token = context.state.get(TURN_TOKEN_STATE_KEY)
        if turn_token:
            return {TURN_TOKEN_HEADER: str(turn_token)}
        return {}

    return provide
