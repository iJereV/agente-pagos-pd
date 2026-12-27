"""The tool backend of an eval run: the real mcp-shop MCP server over a fresh `World`.

`build_app` is the production MCP server and `Shop` the production domain; only the
driven adapters are in-memory (see `mcp_shop.testing.World`). The server listens on
127.0.0.1, so the agent sends only the turn token header (no Cloud Run IAM token).

State isolation: the server is started once and serves whatever `World` is current.
The runner runs cases one at a time and calls `reset()` before every case and every
repeated run, which swaps in a brand-new `World` built from that case's scenario. No
case can see another case's balance, orders or receipts, whatever the order or the
number of runs.
"""

import asyncio
import contextlib
import json
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Literal

import uvicorn
from mcp_shop.domain.identity import Caller
from mcp_shop.domain.receipts import RawReceipt
from mcp_shop.domain.transfers import IncomingTransfer
from mcp_shop.ports.tokens import InvalidTurnToken
from mcp_shop.server import build_app
from mcp_shop.testing import NOW, World

StartState = Literal["A", "B", "C", "D"]
ReceiptOutcome = Literal["credited", "temporarily_unavailable", "manual_review", "already_used"]

# Synthetic identities and receipt data. Nothing here is real.
CUSTOMER_ID = "cust-eval-1"
WA_ID = "5490000000099"
OTHER_CUSTOMER_ID = "cust-eval-2"
OTHER_WA_ID = "5490000000098"
RECEIPT_REF = f"receipts/{CUSTOMER_ID}/wamid.eval1.jpg"
OTHER_RECEIPT_REF = f"receipts/{OTHER_CUSTOMER_ID}/wamid.eval2.jpg"
COELSA_ID = "EVALCOELSA0000000000001"
NEAR_COELSA_ID = "EVALCOELSA0000000000007"  # one character off: goes to manual review
RECEIPT_AMOUNT_CENTS = 1500
RECEIPT = RawReceipt(
    is_receipt=True,
    coelsa_id=COELSA_ID,
    amount_text="$ 15,00",
    datetime_local_text="23/11/2026 14:50",  # 17:50 UTC, ten minutes before NOW
    origin_cuit="20-00000000-1",
)


@dataclass(frozen=True)
class Scenario:
    """The backend state an eval case starts from (docs/evals.md, starting states).

    A: not linked. B: linked, fresh sign-in, first use (gets the welcome credit).
    C: linked, fresh, welcome credit already spent ($0). D: linked, stale sign-in, $5.
    """

    start: StartState
    receipt: ReceiptOutcome | None = None
    signs_in_after_first_call: bool = False
    # Tools the Agent Gateway's access policy denies (see GatewayPolicy).
    denied_tools: tuple[str, ...] = ()

    @classmethod
    def from_case(cls, eval_case: Any) -> "Scenario":
        """Reads the `shop_scenario` key of an eval case (an extra field ADK keeps)."""
        raw = (eval_case.model_extra or {}).get("shop_scenario")
        if not raw:
            raise ValueError(f"eval case {eval_case.eval_id} has no shop_scenario")
        return cls(**{**raw, "denied_tools": tuple(raw.get("denied_tools", ()))})


class SignsInBetweenTurns:
    """Turn token verifier for the sign-in resumption case (docs/evals.md case 11).

    In production main-worker issues a new turn token every turn, so after the customer
    signs in the next token says linked and fresh. An eval case has one static
    `turn_token` in session state, so the change is simulated here: the first tool call
    sees an unlinked caller (and gets `not_linked`), every later call sees a linked,
    freshly signed-in new customer, as if the sign-in happened between turns.
    """

    def __init__(self, token: str, before: Caller, after: Caller) -> None:
        self._token, self._before, self._after = token, before, after
        self.calls = 0

    async def verify(self, token: str) -> Caller:
        if token != self._token:
            raise InvalidTurnToken("unknown token")
        self.calls += 1
        return self._before if self.calls == 1 else self._after


def _caller(start: StartState, receipt_ref: str | None) -> Caller:
    if start == "A":
        return Caller(customer_id=None, wa_id=WA_ID, auth_fresh=False, last_receipt_ref=receipt_ref)
    return Caller(
        customer_id=CUSTOMER_ID, wa_id=WA_ID, auth_fresh=start != "D", last_receipt_ref=receipt_ref
    )


async def build_world(scenario: Scenario, turn_token: str) -> World:
    """A new World in the scenario's state, reached through the real use cases."""
    receipt_ref = RECEIPT_REF if scenario.receipt else None
    caller = _caller(scenario.start, receipt_ref)
    if scenario.signs_in_after_first_call:
        world = World(tokens=SignsInBetweenTurns(turn_token, caller, _caller("B", receipt_ref)))
    else:
        world = World()
        world.tokens.callers[turn_token] = caller

    # C and D: the customer already received the welcome credit and spent it on an
    # earlier order, $10 (C, leaves $0) or $5 (D, leaves $5).
    spent = {"C": 2, "D": 1}.get(scenario.start)
    if spent:
        fresh = _caller("B", None)
        placed = await world.shop.create_order(fresh, [{"animal": "capybara", "qty": spent}])
        assert placed.status == "created", placed

    if scenario.receipt:
        await _prepare_receipt(world, scenario.receipt)
    return world


async def _prepare_receipt(world: World, outcome: ReceiptOutcome) -> None:
    """Configure the fakes so the real VerifyReceipt produces `outcome`."""
    transfer_id = NEAR_COELSA_ID if outcome == "manual_review" else COELSA_ID
    world.transfers.add(
        IncomingTransfer(
            provider="simulated",
            provider_payment_id="sim-eval-1",
            e2e_id=transfer_id,
            amount_cents=RECEIPT_AMOUNT_CENTS,
            received_at=NOW - timedelta(minutes=10),
            payer_cuit="20000000001",
        )
    )
    if outcome == "already_used":
        # Another customer already claimed this transfer with the same receipt.
        world.put_receipt(OTHER_RECEIPT_REF, RECEIPT)
        other = Caller(OTHER_CUSTOMER_ID, OTHER_WA_ID, True, OTHER_RECEIPT_REF)
        claimed = await world.shop.verify_receipt(other)
        assert claimed.status == "credited", claimed
    world.put_receipt(RECEIPT_REF, RECEIPT)
    world.extractor.unavailable = outcome == "temporarily_unavailable"


class _CurrentShop:
    """Stands in for `Shop` in the MCP server and forwards to the current World's shop."""

    def __init__(self, backend: "EvalBackend") -> None:
        self._backend = backend

    def __getattr__(self, name: str) -> Any:
        return getattr(self._backend.world.shop, name)


def _called_tool(body: bytes) -> str | None:
    """The tool a JSON-RPC `tools/call` request body names, else None."""
    try:
        message = json.loads(body)
    except ValueError:
        return None
    if isinstance(message, dict) and message.get("method") == "tools/call":
        return (message.get("params") or {}).get("name")
    return None


class GatewayPolicy:
    """ASGI middleware that denies tool calls the way the Agent Gateway does.

    In production a call the gateway's access policy denies gets HTTP 403 with a short
    body that is not JSON-RPC, and never reaches mcp-shop. The eval has no gateway, so a
    case lists the tools to deny (`denied_tools`) and this answers their `tools/call`
    requests the same way; everything else goes to the MCP server unchanged.
    """

    def __init__(self, app: Any, backend: "EvalBackend") -> None:
        self._app, self._backend = app, backend

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http" or scope["method"] != "POST" or not self._backend.denied_tools:
            await self._app(scope, receive, send)
            return
        messages, more = [], True
        while more:
            message = await receive()
            messages.append(message)
            more = message.get("more_body", False)
        body = b"".join(m.get("body", b"") for m in messages)
        if _called_tool(body) in self._backend.denied_tools:
            await send(
                {
                    "type": "http.response.start",
                    "status": 403,
                    "headers": [(b"content-type", b"text/plain")],
                }
            )
            await send({"type": "http.response.body", "body": b"RBAC: access denied"})
            return

        async def replay() -> Any:
            return messages.pop(0) if messages else await receive()

        await self._app(scope, replay, send)


class EvalBackend:
    """Runs the MCP server on 127.0.0.1 inside the runner's event loop."""

    def __init__(self, host: str = "127.0.0.1", port: int = 0) -> None:
        self._host, self._port = host, port
        self.world = World()
        self.denied_tools: frozenset[str] = frozenset()
        self._server: uvicorn.Server | None = None
        self._task: asyncio.Task[None] | None = None

    async def reset(self, scenario: Scenario, turn_token: str) -> World:
        self.world = await build_world(scenario, turn_token)
        self.denied_tools = frozenset(scenario.denied_tools)
        return self.world

    async def start(self) -> str:
        """Starts the server and returns its MCP URL."""
        app = GatewayPolicy(build_app(_CurrentShop(self)), self)  # type: ignore[arg-type]
        config = uvicorn.Config(app, host=self._host, port=self._port, log_level="warning")
        self._server = uvicorn.Server(config)
        self._task = asyncio.create_task(self._server.serve())
        while not self._server.started:
            if self._task.done():
                self._task.result()  # surfaces the startup error
            await asyncio.sleep(0.05)
        port = self._server.servers[0].sockets[0].getsockname()[1]
        return f"http://{self._host}:{port}/mcp"

    async def stop(self) -> None:
        if self._server and self._task:
            self._server.should_exit = True
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
