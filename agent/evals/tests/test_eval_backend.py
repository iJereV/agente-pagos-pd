"""Each eval scenario produces its documented state through the real domain."""

from types import SimpleNamespace

import httpx
import pytest

from evals.backend import EvalBackend, Scenario, build_world

TOKEN = "eval-turn-token"
DOGS = [{"animal": "dog", "qty": 2}]


async def call(world, tool: str, *args):
    caller = await world.shop.tokens.verify(TOKEN)
    return await getattr(world.shop, tool)(caller, *args)


async def test_a_is_not_linked():
    world = await build_world(Scenario(start="A"), TOKEN)

    assert (await call(world, "create_order", DOGS)).status == "not_linked"


async def test_b_gets_the_welcome_credit_on_first_use():
    world = await build_world(Scenario(start="B"), TOKEN)

    balance = await call(world, "get_balance")

    assert (balance.balance_cents, balance.welcome_credit_cents) == (1000, 1000)


async def test_c_is_linked_with_an_empty_balance():
    world = await build_world(Scenario(start="C"), TOKEN)

    balance = await call(world, "get_balance")

    assert (balance.balance_cents, balance.welcome_credit_cents) == (0, 0)


async def test_d_has_five_pesos_and_a_stale_sign_in():
    world = await build_world(Scenario(start="D"), TOKEN)

    assert (await call(world, "get_balance")).status == "auth_required"
    assert world.repository.balances["cust-eval-1"] == 500


@pytest.mark.parametrize(
    "outcome", ["credited", "temporarily_unavailable", "manual_review", "already_used"]
)
async def test_receipt_scenarios_produce_their_outcome(outcome: str):
    world = await build_world(Scenario(start="C", receipt=outcome), TOKEN)

    assert (await call(world, "verify_receipt")).status == outcome


async def test_credited_receipt_amount_and_balance():
    world = await build_world(Scenario(start="C", receipt="credited"), TOKEN)

    credited = await call(world, "verify_receipt")

    assert (credited.amount_cents, credited.balance_cents) == (1500, 1500)


async def test_sign_in_between_turns_links_the_caller_after_the_first_call():
    world = await build_world(Scenario(start="A", signs_in_after_first_call=True), TOKEN)

    first = await call(world, "create_order", DOGS)
    second = await call(world, "create_order", DOGS)

    assert first.status == "not_linked"
    assert (second.status, second.total_cents, second.welcome_credit_cents) == (
        "created",
        200,
        1000,
    )


async def test_every_reset_starts_from_a_new_world():
    backend = EvalBackend()
    first = await backend.reset(Scenario(start="B"), TOKEN)
    await call(first, "create_order", DOGS)

    second = await backend.reset(Scenario(start="B"), TOKEN)

    assert second is not first
    assert (await call(second, "get_balance")).welcome_credit_cents == 1000


async def test_server_serves_the_current_world_on_loopback():
    backend = EvalBackend()
    url = await backend.start()
    try:
        async with httpx.AsyncClient() as client:
            response = await client.get(url.removesuffix("/mcp") + "/health")
        assert url.startswith("http://127.0.0.1:")
        assert response.json() == {"status": "ok"}
    finally:
        await backend.stop()


def test_scenario_reads_denied_tools_from_the_case():
    case = SimpleNamespace(
        eval_id="case",
        model_extra={"shop_scenario": {"start": "C", "denied_tools": ["get_balance"]}},
    )

    assert Scenario.from_case(case).denied_tools == ("get_balance",)


async def test_denied_tool_gets_the_gateway_403_and_the_agent_sees_policy_denied(monkeypatch):
    # Importing shop_agent builds the agent, which reads MCP_SHOP_URL.
    monkeypatch.setenv("MCP_SHOP_URL", "http://127.0.0.1/mcp")
    from mcp.client.session import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from mcp.shared.exceptions import MCPError
    from shop_agent.policy_denial import create_policy_aware_client

    backend = EvalBackend()
    await backend.reset(Scenario(start="C", denied_tools=("get_balance",)), TOKEN)
    url = await backend.start()
    try:
        # The gateway's answer, as raw HTTP: a 403 that is not JSON-RPC.
        async with httpx.AsyncClient() as client:
            raw = await client.post(
                url,
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": "get_balance"},
                },
                headers={"Accept": "application/json, text/event-stream"},
            )
        assert (raw.status_code, raw.text) == (403, "RBAC: access denied")

        # Through the agent's MCP client: the denial arrives as `policy_denied`, and
        # tools the policy allows still reach the server.
        http_client = create_policy_aware_client(headers={"X-Turn-Token": TOKEN})
        async with (
            http_client,
            streamable_http_client(url, http_client=http_client) as (read, write),
            ClientSession(read, write) as session,
        ):
            await session.initialize()
            with pytest.raises(MCPError) as denied:
                await session.call_tool("get_balance", {})
            allowed = await session.call_tool("get_order_status", {"order_id": "ord_missing"})
        assert denied.value.message == "policy_denied"
        assert not allowed.is_error
    finally:
        await backend.stop()
