import base64
import json

import httpx
import pytest
from mcp_shop.adapters.model_armor_screener import (
    RETRY_ATTEMPTS,
    RETRY_DELAY,
    ModelArmorReceiptScreener,
    NoReceiptScreening,
    sanitize_user_prompt_url,
)
from mcp_shop.bootstrap import (
    GEMINI_ATTEMPT_TIMEOUT_SECONDS,
    GEMINI_ATTEMPTS,
    MP_TIMEOUT_SECONDS,
    SCREENING_ATTEMPT_TIMEOUT_SECONDS,
    build_screener,
)
from mcp_shop.config import Settings
from mcp_shop.ports.receipts import ReceiptFile, ScreeningUnavailable

TEMPLATE = "projects/test-project/locations/us/templates/shop-receipts"
RECEIPT = ReceiptFile(data=b"\x89PNG synthetic", mime_type="image/png")
SUCCESS = "EXECUTION_SUCCESS"


def answer(
    match_state: str = "NO_MATCH_FOUND",
    pi_state: str = "NO_MATCH_FOUND",
    pi_execution: str = SUCCESS,
    uri_execution: str = SUCCESS,
) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "sanitizationResult": {
                "filterMatchState": match_state,
                "invocationResult": "SUCCESS",
                "filterResults": {
                    "pi_and_jailbreak": {
                        "piAndJailbreakFilterResult": {
                            "executionState": pi_execution,
                            "matchState": pi_state,
                            "confidenceLevel": "HIGH",
                        }
                    },
                    "malicious_uris": {
                        "maliciousUriFilterResult": {
                            "executionState": uri_execution,
                            "matchState": "NO_MATCH_FOUND",
                        }
                    },
                },
            }
        },
    )


def screener_answering(*responses: httpx.Response | Exception):
    """Answers with `responses` in order, repeating the last one."""
    requests: list[httpx.Request] = []
    sleeps: list[float] = []

    def record(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        response = responses[min(len(requests), len(responses)) - 1]
        if isinstance(response, Exception):
            raise response
        return response

    async def token() -> str:
        return "test-token"

    async def no_wait(seconds: float) -> None:
        sleeps.append(seconds)

    http = httpx.AsyncClient(transport=httpx.MockTransport(record))
    return ModelArmorReceiptScreener(http, TEMPLATE, token, sleep=no_wait), requests, sleeps


def test_the_template_location_picks_the_regional_endpoint():
    assert sanitize_user_prompt_url(TEMPLATE) == (
        "https://modelarmor.us.rep.googleapis.com/v1/"
        "projects/test-project/locations/us/templates/shop-receipts:sanitizeUserPrompt"
    )
    with pytest.raises(ValueError, match="template"):
        sanitize_user_prompt_url("shop-receipts")


async def test_the_image_is_sent_as_bytes():
    screener, requests, _ = screener_answering(answer())

    await screener.screen(RECEIPT)

    [request] = requests
    assert request.headers["Authorization"] == "Bearer test-token"
    item = json.loads(request.content)["userPromptData"]["byteItem"]
    assert item == {
        "byteDataType": "IMAGE",
        "byteData": base64.b64encode(RECEIPT.data).decode(),
    }


async def test_pdf_receipts_are_sent_as_pdf():
    screener, requests, _ = screener_answering(answer())
    await screener.screen(ReceiptFile(data=b"%PDF synthetic", mime_type="application/pdf"))
    item = json.loads(requests[0].content)["userPromptData"]["byteItem"]
    assert item["byteDataType"] == "PDF"


async def test_no_match_is_clean():
    screener, _, _ = screener_answering(answer())
    verdict = await screener.screen(RECEIPT)
    assert verdict.flagged is False and verdict.matched_filters == ()


async def test_match_is_flagged_with_the_matching_filters():
    screener, _, _ = screener_answering(answer("MATCH_FOUND", pi_state="MATCH_FOUND"))
    verdict = await screener.screen(RECEIPT)
    assert verdict.flagged is True
    assert verdict.matched_filters == ("piAndJailbreakFilterResult",)


@pytest.mark.parametrize("state", ["EXECUTION_SKIPPED", "EXECUTION_STATE_UNSPECIFIED"])
async def test_a_prompt_injection_filter_that_did_not_run_is_unavailable(state: str):
    screener, _, _ = screener_answering(answer(pi_execution=state))
    with pytest.raises(ScreeningUnavailable, match="piAndJailbreak"):
        await screener.screen(RECEIPT)


async def test_a_missing_prompt_injection_result_is_unavailable():
    response = httpx.Response(
        200,
        json={"sanitizationResult": {"filterMatchState": "NO_MATCH_FOUND", "filterResults": {}}},
    )
    screener, _, _ = screener_answering(response)
    with pytest.raises(ScreeningUnavailable):
        await screener.screen(RECEIPT)


async def test_another_skipped_filter_does_not_block():
    screener, _, _ = screener_answering(answer(uri_execution="EXECUTION_SKIPPED"))
    assert (await screener.screen(RECEIPT)).flagged is False


async def test_failed_invocation_is_unavailable():
    response = answer()
    body = response.json()
    body["sanitizationResult"]["invocationResult"] = "FAILURE"
    screener, _, _ = screener_answering(httpx.Response(200, json=body))
    with pytest.raises(ScreeningUnavailable):
        await screener.screen(RECEIPT)


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(403, json={"error": {"code": 403}}),
        httpx.Response(400, json={"error": {"code": 400}}),
        httpx.Response(200, json={"unexpected": True}),
        httpx.Response(200, text="not json"),
        httpx.Response(200, json={"sanitizationResult": {"filterMatchState": "UNKNOWN"}}),
    ],
)
async def test_failures_become_unavailable(response: httpx.Response):
    screener, requests, _ = screener_answering(response)
    with pytest.raises(ScreeningUnavailable):
        await screener.screen(RECEIPT)
    assert len(requests) == 1


@pytest.mark.parametrize(
    "transient",
    [httpx.Response(503, json={}), httpx.Response(429, json={}), httpx.ReadTimeout("slow")],
)
async def test_transient_failures_are_retried_once(transient):
    screener, requests, sleeps = screener_answering(transient, answer())
    assert (await screener.screen(RECEIPT)).flagged is False
    assert len(requests) == 2 and sleeps == [RETRY_DELAY]


@pytest.mark.parametrize("transient", [httpx.Response(503, json={}), httpx.ConnectTimeout("x")])
async def test_retries_are_bounded(transient):
    screener, requests, _ = screener_answering(transient)
    with pytest.raises(ScreeningUnavailable):
        await screener.screen(RECEIPT)
    assert len(requests) == RETRY_ATTEMPTS


async def test_unknown_file_types_are_not_sent():
    screener, requests, _ = screener_answering(answer())
    with pytest.raises(ScreeningUnavailable):
        await screener.screen(ReceiptFile(data=b"x", mime_type="application/octet-stream"))
    assert requests == []


def settings_with(monkeypatch, **env: str) -> Settings:
    monkeypatch.setenv("MEDIA_BUCKET", "media")
    monkeypatch.setenv("ORDER_CREATED_TOPIC", "order-created")
    monkeypatch.delenv("RECEIPT_SCREENING_TEMPLATE", raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    return Settings.from_env()


def test_screening_is_off_without_a_template(monkeypatch, caplog):
    screener = build_screener(settings_with(monkeypatch))
    assert isinstance(screener, NoReceiptScreening)
    assert "receipt screening is off" in caplog.text


def test_a_template_turns_model_armor_on(monkeypatch):
    settings = settings_with(monkeypatch, RECEIPT_SCREENING_TEMPLATE=TEMPLATE)
    assert isinstance(build_screener(settings), ModelArmorReceiptScreener)


def test_a_malformed_template_fails_at_startup(monkeypatch):
    settings = settings_with(monkeypatch, RECEIPT_SCREENING_TEMPLATE="shop-receipts")
    with pytest.raises(ValueError, match="template"):
        build_screener(settings)


async def test_disabled_screening_passes_every_receipt():
    assert (await NoReceiptScreening().screen(RECEIPT)).flagged is False


def test_screening_plus_extraction_stay_under_the_request_timeout():
    screening = RETRY_ATTEMPTS * SCREENING_ATTEMPT_TIMEOUT_SECONDS + RETRY_DELAY
    gemini = GEMINI_ATTEMPTS * GEMINI_ATTEMPT_TIMEOUT_SECONDS + sum(
        min(2**n, 8) for n in range(GEMINI_ATTEMPTS - 1)
    )
    assert screening + gemini + MP_TIMEOUT_SECONDS < 120
