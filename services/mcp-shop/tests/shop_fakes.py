"""Synthetic builders for the tests. The in-memory adapters live in `mcp_shop.testing`."""

from datetime import datetime, timedelta

from mcp_shop.domain.catalog import Animal, OrderLine
from mcp_shop.domain.identity import Caller
from mcp_shop.domain.orders import Order
from mcp_shop.domain.transfers import IncomingTransfer
from mcp_shop.testing import NOW, WELCOME_CREDIT_CENTS, World

__all__ = ["NOW", "WELCOME", "World", "caller", "order", "transfer"]

CUSTOMER = "cust-synthetic-1"
WA_ID = "5490000000001"
RECEIPT_REF = f"receipts/{CUSTOMER}/wamid.synthetic1.jpg"
PAYER_CUIT = "20000000001"
WELCOME = WELCOME_CREDIT_CENTS


def caller(
    *, customer_id: str | None = CUSTOMER, auth_fresh: bool = True, receipt: str | None = None
) -> Caller:
    return Caller(
        customer_id=customer_id, wa_id=WA_ID, auth_fresh=auth_fresh, last_receipt_ref=receipt
    )


def order(order_id: str, total: int, paid: int | None = None, minutes_ago: int = 60) -> Order:
    return Order(
        order_id=order_id,
        customer_id=CUSTOMER,
        wa_id=WA_ID,
        lines=(OrderLine(Animal.DOG, 1),),
        total_cents=total,
        paid_cents=total if paid is None else paid,
        created_at=NOW - timedelta(minutes=minutes_ago),
    )


def transfer(
    e2e_id: str | None = "SYNTHCOELSA00000000000001",
    amount: int = 500,
    received_at: datetime = NOW - timedelta(minutes=10),
    payer_cuit: str | None = PAYER_CUIT,
    payment_id: str = "sim-1",
) -> IncomingTransfer:
    return IncomingTransfer(
        provider="simulated",
        provider_payment_id=payment_id,
        e2e_id=e2e_id,
        amount_cents=amount,
        received_at=received_at,
        payer_cuit=payer_cuit,
    )
