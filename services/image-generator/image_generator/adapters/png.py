"""PNG normalization shared by the image adapters: the system stores and sends PNG."""

import io

from PIL import Image

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def to_png(data: bytes) -> bytes:
    """``data`` unchanged when it is already PNG, otherwise re-encoded as PNG.

    Raises OSError when ``data`` is not a readable image.
    """
    if data.startswith(PNG_SIGNATURE):
        return data
    with Image.open(io.BytesIO(data)) as image:
        out = io.BytesIO()
        image.save(out, format="PNG")
        return out.getvalue()
