"""`World`: the real `Shop` with an in-memory adapter on every port.

Contrast with `mcp_shop.bootstrap.build_shop`, which plugs Firestore, GCS, Gemini,
Mercado Pago and Pub/Sub into the same use cases.
"""

from datetime import UTC, datetime, timedelta

from mcp_shop.adapters.simulated import SimulatedTransferVerifier
from mcp_shop.application.create_order import CreateOrder
from mcp_shop.application.get_balance import GetBalance
from mcp_shop.application.get_order_status import GetOrderStatus
from mcp_shop.application.order_events import OrderEvents
from mcp_shop.application.shop import Shop
from mcp_shop.application.verify_receipt import VerifyReceipt
from mcp_shop.domain.receipts import RawReceipt
from mcp_shop.ports.receipts import ReceiptFile
from mcp_shop.ports.tokens import TokenVerifier
from mcp_shop.testing.fakes import (
    FakeExtractor,
    FakePublisher,
    FakeReceiptStore,
    FakeScreener,
    FakeTokens,
    InMemoryShopRepository,
)

NOW = datetime(2026, 11, 23, 18, 0, tzinfo=UTC)
"""The fixed clock of every use case."""
WELCOME_CREDIT_CENTS = 1000
MATCH_WINDOW = timedelta(minutes=120)


def clock() -> datetime:
    return NOW


class World:
    """A fresh, isolated shop. Build a new one to start from a clean state."""

    def __init__(self, tokens: TokenVerifier | None = None) -> None:
        self.repository = InMemoryShopRepository()
        self.tokens = FakeTokens()
        self.receipts = FakeReceiptStore()
        self.screener = FakeScreener()
        self.extractor = FakeExtractor()
        self.publisher = FakePublisher()
        self.transfers = SimulatedTransferVerifier()
        self.sleeps: list[float] = []
        order_events = OrderEvents(self.repository, self.publisher, sleep=self._sleep)
        self.shop = Shop(
            # A custom verifier replaces the token map, e.g. a caller that changes over time.
            tokens=tokens or self.tokens,
            order_events=order_events,
            balance=GetBalance(
                self.repository, welcome_credit_cents=WELCOME_CREDIT_CENTS, clock=clock
            ),
            ordering=CreateOrder(
                self.repository,
                order_events,
                welcome_credit_cents=WELCOME_CREDIT_CENTS,
                new_order_id=self._next_order_id,
                clock=clock,
            ),
            receipts=VerifyReceipt(
                repository=self.repository,
                receipts=self.receipts,
                screener=self.screener,
                extractor=self.extractor,
                transfers=self.transfers,
                match_window=MATCH_WINDOW,
                welcome_credit_cents=WELCOME_CREDIT_CENTS,
                clock=clock,
            ),
            order_status=GetOrderStatus(self.repository),
        )
        self._sequence = 0

    async def _sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)

    def _next_order_id(self) -> str:
        self._sequence += 1
        return f"ord_test{self._sequence}"

    def put_receipt(self, receipt_ref: str, raw: RawReceipt) -> None:
        """Store a receipt image at `receipt_ref` that the extractor reads as `raw`."""
        self.receipts.files[receipt_ref] = ReceiptFile(b"synthetic-image", "image/jpeg")
        self.extractor.result = raw
