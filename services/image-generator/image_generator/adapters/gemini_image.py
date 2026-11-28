"""ImageModel on Vertex AI through the google-genai SDK (Gemini image models).

PNG is requested; a JPEG answer is still accepted and re-encoded as PNG because the rest
of the system stores and sends PNG.
"""

from google import genai
from google.genai import types

from .png import to_png

PNG = "image/png"
ACCEPTED_MIME_TYPES = frozenset({PNG, "image/jpeg"})


class ImageGenerationError(RuntimeError):
    """The model returned no usable image (for example, blocked by safety filters)."""


class GeminiImageModel:
    def __init__(self, client: genai.Client, model: str) -> None:
        self._client = client
        self.name = model
        self._config = types.GenerateContentConfig(
            response_modalities=[types.Modality.TEXT, types.Modality.IMAGE],
            image_config=types.ImageConfig(aspect_ratio="1:1", output_mime_type=PNG),
        )

    def generate_png(self, prompt: str) -> bytes:
        response = self._client.models.generate_content(
            model=self.name, contents=prompt, config=self._config
        )
        for candidate in response.candidates or []:
            for part in (candidate.content.parts if candidate.content else None) or []:
                if part.inline_data and part.inline_data.data:
                    return _png(part.inline_data.mime_type, part.inline_data.data)
        raise ImageGenerationError("model returned no image")


def _png(mime_type: str | None, data: bytes) -> bytes:
    if mime_type not in ACCEPTED_MIME_TYPES:
        raise ImageGenerationError(f"unexpected mime type {mime_type}")
    try:
        return to_png(data)
    except OSError as exc:
        raise ImageGenerationError("model returned an unreadable image") from exc
