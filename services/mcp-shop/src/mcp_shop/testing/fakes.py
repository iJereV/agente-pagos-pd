"""In-memory adapters for every driven port. No I/O and no real data."""

from collections.abc import Callable

from mcp_shop.domain.identity import Caller
from mcp_shop.domain.ledger import Ledger, Movement, PlacedOrder, welcome_movement_id
from mcp_shop.domain.orders import Order
from mcp_shop.domain.payments import ManualReview, PaymentAlreadyRecorded, RecordedPayment
from mcp_shop.domain.receipts import RawReceipt
from mcp_shop.ports.receipts import (
    CLEAN,
    ExtractionUnavailable,
    ReceiptFile,
    ReceiptNotFound,
    ScreeningUnavailable,
    ScreeningVerdict,
)
from mcp_shop.ports.tokens import InvalidTurnToken


class InMemoryShopRepository:
    """Mirrors the transactional contract: work on a copy, commit only on success."""

    def __init__(self) -> None:
        self.balances: dict[str, int] = {}
        self.movements: dict[str, Movement] = {}
        self.orders: dict[str, Order] = {}
        self.payments: dict[str, RecordedPayment] = {}
        self.reviews: dict[str, ManualReview] = {}
        self.pending_events: set[str] = set()

    def add_order(self, new: Order) -> None:
        self.orders[new.order_id] = new

    def _load(self, customer_id: str) -> Ledger:
        return Ledger(
            customer_id,
            self.balances.get(customer_id, 0),
            welcome_credit_granted=welcome_movement_id(customer_id) in self.movements,
        )

    def _store(self, ledger: Ledger) -> None:
        for movement in ledger.movements:
            # Create-only, like the Firestore adapter: a repeated movement fails the commit.
            if movement.movement_id in self.movements:
                raise RuntimeError(f"movement {movement.movement_id} already exists")
        for movement in ledger.movements:
            self.movements[movement.movement_id] = movement
        if ledger.movements:
            self.balances[ledger.customer_id] = ledger.balance_cents

    def movement_kinds(self, customer_id: str) -> list[str]:
        return [m.kind.value for m in self.movements.values() if m.customer_id == customer_id]

    async def update_ledger(self, customer_id: str, update: Callable[[Ledger], None]) -> Ledger:
        ledger = self._load(customer_id)
        update(ledger)
        self._store(ledger)
        return ledger

    async def get_order(self, order_id: str) -> Order | None:
        return self.orders.get(order_id)

    async def place_order(
        self, customer_id: str, place: Callable[[Ledger], PlacedOrder]
    ) -> PlacedOrder:
        ledger = self._load(customer_id)
        placed = place(ledger)
        self._store(ledger)
        self.orders[placed.order.order_id] = placed.order
        self.pending_events.add(placed.order.order_id)
        return placed

    async def orders_pending_event(self, customer_id: str) -> list[Order]:
        return sorted(
            (
                o
                for o in self.orders.values()
                if o.order_id in self.pending_events and o.customer_id == customer_id
            ),
            key=lambda o: o.created_at,
        )

    async def mark_event_published(self, order_id: str) -> None:
        self.pending_events.discard(order_id)

    async def record_payment(
        self, customer_id: str, payment_key: str, apply: Callable[[Ledger], RecordedPayment]
    ) -> RecordedPayment:
        if payment_key in self.payments:
            raise PaymentAlreadyRecorded(payment_key)
        ledger = self._load(customer_id)
        payment = apply(ledger)
        self._store(ledger)
        self.payments[payment_key] = payment
        return payment

    async def save_manual_review(self, review: ManualReview) -> None:
        self.reviews[review.review_id] = review


class FakeTokens:
    """Turn tokens are opaque strings mapped to the caller they stand for."""

    def __init__(self) -> None:
        self.callers: dict[str, Caller] = {}

    async def verify(self, token: str) -> Caller:
        if token not in self.callers:
            raise InvalidTurnToken("unknown token")
        return self.callers[token]


class FakeReceiptStore:
    def __init__(self) -> None:
        self.files: dict[str, ReceiptFile] = {}

    async def read(self, receipt_ref: str) -> ReceiptFile:
        if receipt_ref not in self.files:
            raise ReceiptNotFound(receipt_ref)
        return self.files[receipt_ref]


class FakeScreener:
    """Passes every image unless `verdict` is changed or `unavailable` is set."""

    def __init__(self) -> None:
        self.verdict: ScreeningVerdict = CLEAN
        self.unavailable = False
        self.screened: list[ReceiptFile] = []

    async def screen(self, receipt: ReceiptFile) -> ScreeningVerdict:
        self.screened.append(receipt)
        if self.unavailable:
            raise ScreeningUnavailable("test")
        return self.verdict


class FakeExtractor:
    """Returns `result` for any image, or fails as unavailable when `unavailable` is set."""

    def __init__(self) -> None:
        self.result = RawReceipt(is_receipt=False)
        self.unavailable = False
        self.calls = 0

    async def extract(self, receipt: ReceiptFile) -> RawReceipt:
        self.calls += 1
        if self.unavailable:
            raise ExtractionUnavailable("test")
        return self.result


class FakePublisher:
    def __init__(self) -> None:
        self.orders: list[Order] = []
        self.failures_left = 0

    async def order_created(self, created: Order) -> None:
        if self.failures_left:
            self.failures_left -= 1
            raise RuntimeError("synthetic publish failure")
        self.orders.append(created)
