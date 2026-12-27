"""In-memory test doubles for every port, importable by tests and the agent evals.

Nothing here is used by `bootstrap.py`; production never imports this package.
"""

from mcp_shop.testing.fakes import (
    FakeExtractor,
    FakePublisher,
    FakeReceiptStore,
    FakeScreener,
    FakeTokens,
    InMemoryShopRepository,
)
from mcp_shop.testing.world import MATCH_WINDOW, NOW, WELCOME_CREDIT_CENTS, World

__all__ = [
    "MATCH_WINDOW",
    "NOW",
    "WELCOME_CREDIT_CENTS",
    "FakeExtractor",
    "FakePublisher",
    "FakeReceiptStore",
    "FakeScreener",
    "FakeTokens",
    "InMemoryShopRepository",
    "World",
]
