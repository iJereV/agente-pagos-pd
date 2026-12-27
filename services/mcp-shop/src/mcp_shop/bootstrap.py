"""Composition root: picks the adapters for each port from the settings."""

import asyncio
import logging

import google.auth
import google.auth.transport.requests
import httpx
from google import genai
from google.auth.credentials import Credentials
from google.cloud import storage
from google.genai import types

from mcp_shop.adapters.firestore_repository import FirestoreShopRepository
from mcp_shop.adapters.gcs_receipts import GcsReceiptStore
from mcp_shop.adapters.gemini_extractor import GeminiReceiptExtractor
from mcp_shop.adapters.mercadopago import MercadoPagoTransferVerifier
from mcp_shop.adapters.model_armor_screener import ModelArmorReceiptScreener, NoReceiptScreening
from mcp_shop.adapters.pubsub_publisher import shared_event_publisher
from mcp_shop.adapters.simulated import SimulatedTransferVerifier
from mcp_shop.adapters.turn_token import shared_turn_token_verifier
from mcp_shop.adapters.vertex_maas_extractor import (
    VertexMaasReceiptExtractor,
    chat_completions_url,
)
from mcp_shop.application.create_order import CreateOrder
from mcp_shop.application.get_balance import GetBalance
from mcp_shop.application.get_order_status import GetOrderStatus
from mcp_shop.application.order_events import OrderEvents
from mcp_shop.application.shop import Shop
from mcp_shop.application.verify_receipt import VerifyReceipt
from mcp_shop.config import Settings
from mcp_shop.ports.receipts import ReceiptExtractor, ReceiptScreener
from mcp_shop.ports.transfers import TransferVerifier

MP_TIMEOUT_SECONDS = 10.0
EXTRACTION_TIMEOUT_SECONDS = 60.0
# A Gemini call can hang without answering. Each attempt is cut at this timeout and
# retried. The attempts plus their backoff stay under mcp-shop's 120 s request timeout.
GEMINI_ATTEMPT_TIMEOUT_SECONDS = 30.0
GEMINI_ATTEMPTS = 3
# Model Armor answers in about 2 s. Each attempt is cut at this timeout; the adapter
# retries once. Worst case of verify_receipt: screening (2 x 6 s + 0.5 s) + Gemini
# (3 x 30 s + 3 s backoff) + Mercado Pago (10 s) = 115.5 s, under the 120 s timeout.
SCREENING_ATTEMPT_TIMEOUT_SECONDS = 6.0
CLOUD_PLATFORM_SCOPE = "https://www.googleapis.com/auth/cloud-platform"

logger = logging.getLogger(__name__)


def build_shop(settings: Settings) -> Shop:
    repository = FirestoreShopRepository.for_database(settings.project, settings.shop_database)
    order_events = OrderEvents(repository, shared_event_publisher(settings.order_created_topic))
    return Shop(
        tokens=shared_turn_token_verifier(),
        order_events=order_events,
        balance=GetBalance(repository, settings.welcome_credit_cents),
        ordering=CreateOrder(repository, order_events, settings.welcome_credit_cents),
        receipts=VerifyReceipt(
            repository=repository,
            receipts=GcsReceiptStore(
                storage.Client(project=settings.project), settings.media_bucket
            ),
            screener=build_screener(settings),
            extractor=build_extractor(settings),
            transfers=_transfer_verifier(settings),
            match_window=settings.match_window,
            welcome_credit_cents=settings.welcome_credit_cents,
        ),
        order_status=GetOrderStatus(repository),
    )


def build_screener(settings: Settings) -> ReceiptScreener:
    """Model Armor screens every receipt before extraction, unless no template is set."""
    if not settings.receipt_screening_template:
        logger.warning("receipt screening is off: RECEIPT_SCREENING_TEMPLATE is not set")
        return NoReceiptScreening()
    return ModelArmorReceiptScreener(
        httpx.AsyncClient(timeout=SCREENING_ATTEMPT_TIMEOUT_SECONDS),
        settings.receipt_screening_template,
        google_access_token,
    )


def build_extractor(settings: Settings) -> ReceiptExtractor:
    """``publisher/model`` is an open model on Vertex AI; a bare id is a Gemini model."""
    model, location = settings.extraction_model, settings.extraction_model_location
    if "/" in model:
        return VertexMaasReceiptExtractor(
            httpx.AsyncClient(timeout=EXTRACTION_TIMEOUT_SECONDS),
            chat_completions_url(settings.project or "", location),
            model,
            google_access_token,
        )
    return GeminiReceiptExtractor(
        genai.Client(
            vertexai=True,
            project=settings.project,
            location=location,
            # Retry only transient failures (timeouts included); a 403 is a real
            # permission error.
            http_options=types.HttpOptions(
                timeout=int(GEMINI_ATTEMPT_TIMEOUT_SECONDS * 1000),
                retry_options=types.HttpRetryOptions(
                    attempts=GEMINI_ATTEMPTS,
                    initial_delay=1.0,
                    max_delay=8.0,
                    http_status_codes=[408, 429, 500, 502, 503, 504],
                ),
            ),
        ),
        model,
    )


_credentials: Credentials | None = None


async def google_access_token() -> str:
    """An OAuth token of the service's own identity, refreshed when it expires."""
    global _credentials
    if _credentials is None:
        _credentials, _ = google.auth.default(scopes=[CLOUD_PLATFORM_SCOPE])
    if not _credentials.valid:
        await asyncio.to_thread(_credentials.refresh, google.auth.transport.requests.Request())
    return _credentials.token


def _transfer_verifier(settings: Settings) -> TransferVerifier:
    if settings.transfer_verifier == "simulated":
        return SimulatedTransferVerifier.from_fixture(settings.simulated_transfers_path)
    if not settings.mp_access_token or not settings.mp_collector_id:
        raise ValueError("MP_ACCESS_TOKEN and MP_COLLECTOR_ID are required for mercadopago")
    return MercadoPagoTransferVerifier(
        httpx.AsyncClient(timeout=MP_TIMEOUT_SECONDS),
        settings.mp_access_token,
        settings.mp_collector_id,
    )
