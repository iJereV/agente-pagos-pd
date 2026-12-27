"""Ports to read a receipt image, screen it and extract its printed fields."""

from dataclasses import dataclass
from typing import Protocol

from mcp_shop.domain.receipts import RawReceipt


@dataclass(frozen=True)
class ReceiptFile:
    data: bytes
    mime_type: str


class ReceiptNotFound(Exception):
    pass


class ReceiptStore(Protocol):
    async def read(self, receipt_ref: str) -> ReceiptFile:
        """Raises `ReceiptNotFound` when nothing is stored under `receipt_ref`."""
        ...


class ExtractionUnavailable(Exception):
    """The model could not be reached or did not answer in the expected shape."""


class ReceiptExtractor(Protocol):
    async def extract(self, receipt: ReceiptFile) -> RawReceipt:
        """Raises `ExtractionUnavailable` when the receipt cannot be read right now."""
        ...


@dataclass(frozen=True)
class ScreeningVerdict:
    flagged: bool
    matched_filters: tuple[str, ...] = ()
    """Names of the filters that matched, for the logs. Never image content."""


CLEAN = ScreeningVerdict(flagged=False)


class ScreeningUnavailable(Exception):
    """The screening service could not be reached or did not screen the image."""


class ReceiptScreener(Protocol):
    async def screen(self, receipt: ReceiptFile) -> ScreeningVerdict:
        """Flags a receipt that carries injected instructions or other unsafe content.

        Runs before the extractor reads the image. Raises `ScreeningUnavailable` when
        the image could not be screened; callers must not read an unscreened image.
        """
        ...
