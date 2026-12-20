from types import MappingProxyType, SimpleNamespace

import pytest
from shop_agent.mcp_headers import audience_for, make_header_provider


def _context(state: dict) -> SimpleNamespace:
    return SimpleNamespace(state=MappingProxyType(state))


async def test_builds_iam_and_turn_token_headers():
    requested_audiences: list[str] = []

    def fake_fetch(audience: str) -> str:
        requested_audiences.append(audience)
        return "id-token-123"

    provider = make_header_provider("https://mcp-shop.example.run.app", fake_fetch)

    headers = await provider(_context({"turn_token": "turn-abc", "wa_id": "5490000000000"}))

    assert headers == {"Authorization": "Bearer id-token-123", "X-Turn-Token": "turn-abc"}
    assert requested_audiences == ["https://mcp-shop.example.run.app"]


async def test_omits_turn_token_header_when_state_has_none():
    provider = make_header_provider("https://aud", lambda _aud: "id-token")

    headers = await provider(_context({}))

    assert headers == {"Authorization": "Bearer id-token"}


@pytest.mark.parametrize(
    "url", ["http://localhost:8083/mcp", "http://127.0.0.1:51234/mcp", "http://LOCALHOST/mcp"]
)
async def test_loopback_mcp_gets_only_the_turn_token(url: str):
    def fail_fetch(_audience: str) -> str:
        raise AssertionError("no ID token for a loopback mcp-shop")

    provider = make_header_provider(audience_for(url), fail_fetch)

    headers = await provider(_context({"turn_token": "turn-abc"}))

    assert headers == {"X-Turn-Token": "turn-abc"}


@pytest.mark.parametrize(
    "url",
    [
        "https://mcp-shop-xyz.a.run.app/mcp",
        "https://localhost.example.com/mcp",
        "https://127.0.0.1.example.com/mcp",
        "https://localhost@mcp-shop-xyz.a.run.app/mcp",
        "not a url",
    ],
)
async def test_any_other_host_still_gets_the_iam_token(url: str):
    provider = make_header_provider(audience_for(url), lambda _aud: "id-token")

    headers = await provider(_context({"turn_token": "turn-abc"}))

    assert headers["Authorization"] == "Bearer id-token"


def test_audience_is_service_base_url():
    assert audience_for("https://mcp-shop-xyz.a.run.app/mcp") == "https://mcp-shop-xyz.a.run.app"


async def test_mtls_url_gets_a_token_for_the_mtls_base_url():
    # A certificate-bound token is only accepted with the mTLS URL as its audience.
    requested_audiences: list[str] = []

    def fake_fetch(audience: str) -> str:
        requested_audiences.append(audience)
        return "bound-token"

    url = "https://mcp-shop-912729587478.us-central1.mtls.run.app/mcp"
    provider = make_header_provider(audience_for(url), fake_fetch)

    headers = await provider(_context({}))

    assert headers == {"Authorization": "Bearer bound-token"}
    assert requested_audiences == ["https://mcp-shop-912729587478.us-central1.mtls.run.app"]


async def test_a_fresh_token_is_fetched_for_every_request():
    # Tokens are bound to the certificate current at fetch time; after a rotation an
    # older token is rejected, so none is reused.
    tokens = iter(["token-1", "token-2"])
    provider = make_header_provider("https://aud", lambda _aud: next(tokens))

    first = await provider(_context({}))
    second = await provider(_context({}))

    assert first["Authorization"] == "Bearer token-1"
    assert second["Authorization"] == "Bearer token-2"
