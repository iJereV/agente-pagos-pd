"""Each eval scenario produces its documented state through the real domain."""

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
