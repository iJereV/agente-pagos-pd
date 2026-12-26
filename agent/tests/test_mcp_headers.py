from types import MappingProxyType, SimpleNamespace

from shop_agent.mcp_headers import make_header_provider


def _context(state: dict) -> SimpleNamespace:
    return SimpleNamespace(state=MappingProxyType(state))


async def test_sends_the_turn_token():
    provider = make_header_provider()

    headers = await provider(_context({"turn_token": "turn-abc", "wa_id": "5490000000000"}))

    assert headers == {"X-Turn-Token": "turn-abc"}


async def test_sends_no_headers_when_state_has_no_turn_token():
    provider = make_header_provider()

    assert await provider(_context({})) == {}


async def test_never_sends_an_authorization_header():
    # The Agent Gateway authorizes the agent; mcp-shop checks no bearer token.
    provider = make_header_provider()

    headers = await provider(_context({"turn_token": "turn-abc"}))

    assert "Authorization" not in headers
