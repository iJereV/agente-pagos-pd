"""ReceiptScreener backed by a Model Armor template (``sanitizeUserPrompt``).

The receipt bytes are sent as a ``byteItem``. Image screening is only served by the
``us`` multi-region endpoint, so the template lives there even though the service runs
in us-central1. A receipt is flagged when the template reports ``MATCH_FOUND``.

Fail closed: an HTTP or transport error, an unexpected answer, a failed invocation or a
required filter that did not run (``executionState`` other than ``EXECUTION_SUCCESS``)
raises `ScreeningUnavailable`, so the extractor never reads an unscreened image. Other
filters that did not run (Model Armor may skip a filter for a modality) are logged and
do not block, because the defence against injected instructions is the prompt
injection filter.
"""

import asyncio
import base64
import logging
import re
from collections.abc import Awaitable, Callable, Iterator

import httpx

from mcp_shop.ports.receipts import CLEAN, ReceiptFile, ScreeningUnavailable, ScreeningVerdict

logger = logging.getLogger(__name__)

TEMPLATE_NAME = re.compile(r"^projects/[^/]+/locations/(?P<location>[^/]+)/templates/[^/]+$")
REQUIRED_FILTERS = ("piAndJailbreakFilterResult",)
"""Filter results that must have run on every receipt, by their response field name."""

# Transient failures only; a 403 is a real permission error and fails fast.
RETRY_STATUSES = frozenset({408, 429, 500, 502, 503, 504})
RETRY_ATTEMPTS = 2
RETRY_DELAY = 0.5

_BYTE_DATA_TYPES = {"application/pdf": "PDF"}


def sanitize_user_prompt_url(template: str) -> str:
    """The regional endpoint that serves ``template`` (a full template resource name)."""
    match = TEMPLATE_NAME.match(template)
    if match is None:
        raise ValueError(
            "the receipt screening template must look like "
            f"projects/<project>/locations/<location>/templates/<id>, got {template!r}"
        )
    host = f"modelarmor.{match['location']}.rep.googleapis.com"
    return f"https://{host}/v1/{template}:sanitizeUserPrompt"


def byte_data_type(mime_type: str) -> str | None:
    base = mime_type.split(";")[0].strip().lower()
    if base.startswith("image/"):
        return "IMAGE"
    return _BYTE_DATA_TYPES.get(base)


class ModelArmorReceiptScreener:
    def __init__(
        self,
        http: httpx.AsyncClient,
        template: str,
        access_token: Callable[[], Awaitable[str]],
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._http = http
        self._url = sanitize_user_prompt_url(template)
        self._access_token = access_token
        self._sleep = sleep

    async def screen(self, receipt: ReceiptFile) -> ScreeningVerdict:
        data_type = byte_data_type(receipt.mime_type)
        if data_type is None:
            raise ScreeningUnavailable(f"cannot screen {receipt.mime_type!r}")
        body = {
            "userPromptData": {
                "byteItem": {
                    "byteDataType": data_type,
                    "byteData": base64.b64encode(receipt.data).decode(),
                }
            }
        }
        try:
            response = await self._post_with_retry(body)
            response.raise_for_status()
            result = response.json()["sanitizationResult"]
            return _verdict(result)
        except (httpx.HTTPError, KeyError, TypeError, ValueError, AttributeError) as exc:
            raise ScreeningUnavailable(f"model armor: {type(exc).__name__}") from exc

    async def _post_with_retry(self, body: dict) -> httpx.Response:
        """The last response after retrying transient statuses and timeouts once."""
        for attempt in range(RETRY_ATTEMPTS):
            last = attempt == RETRY_ATTEMPTS - 1
            try:
                response = await self._http.post(
                    self._url,
                    json=body,
                    headers={"Authorization": f"Bearer {await self._access_token()}"},
                )
            except httpx.TransportError:
                if last:
                    raise
            else:
                if response.status_code not in RETRY_STATUSES or last:
                    return response
            await self._sleep(RETRY_DELAY)
        raise AssertionError("unreachable")


def _verdict(result: dict) -> ScreeningVerdict:
    if result.get("invocationResult") == "FAILURE":
        raise ScreeningUnavailable("model armor: invocation failed")
    filters = dict(_filter_results(result.get("filterResults") or {}))
    for name in REQUIRED_FILTERS:
        state = filters.get(name, {}).get("executionState")
        if state != "EXECUTION_SUCCESS":
            raise ScreeningUnavailable(f"model armor: {name} {state or 'missing'}")
    skipped = sorted(
        name
        for name, filter_result in filters.items()
        if filter_result.get("executionState", "EXECUTION_SUCCESS") != "EXECUTION_SUCCESS"
    )
    if skipped:
        logger.warning("receipt screening filters did not run", extra={"filters": skipped})
    match_state = result["filterMatchState"]
    if match_state == "NO_MATCH_FOUND":
        return CLEAN
    if match_state == "MATCH_FOUND":
        matched = tuple(
            sorted(
                name
                for name, filter_result in filters.items()
                if filter_result.get("matchState") == "MATCH_FOUND"
            )
        )
        return ScreeningVerdict(flagged=True, matched_filters=matched)
    raise ValueError(f"unexpected filterMatchState {match_state!r}")


def _filter_results(node: object) -> Iterator[tuple[str, dict]]:
    """Every ``...FilterResult`` (or ``inspectResult``) object, keyed by its field name.

    The nesting differs per filter (``pi_and_jailbreak.piAndJailbreakFilterResult``,
    ``sdp.sdpFilterResult.inspectResult``, ...), so the tree is walked.
    """
    if not isinstance(node, dict):
        return
    for key, value in node.items():
        if not isinstance(value, dict):
            continue
        if "executionState" in value or "matchState" in value:
            yield key, value
        yield from _filter_results(value)


class NoReceiptScreening:
    """Screening turned off (no template configured): every receipt passes."""

    async def screen(self, receipt: ReceiptFile) -> ScreeningVerdict:
        return CLEAN
