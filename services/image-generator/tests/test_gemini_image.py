import io
from types import SimpleNamespace

import pytest
from google.genai import types
from image_generator.adapters.gemini_image import GeminiImageModel, ImageGenerationError
from image_generator.adapters.png import PNG_SIGNATURE
from image_generator.image_models import DEFAULT_IMAGE_MODEL
from PIL import Image

MODEL = "gemini-3.1-flash-image"


def image_bytes(fmt: str) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (8, 8), (40, 120, 200)).save(out, format=fmt)
    return out.getvalue()


def answer(*parts: types.Part) -> types.GenerateContentResponse:
    return types.GenerateContentResponse(
        candidates=[types.Candidate(content=types.Content(role="model", parts=list(parts)))]
    )


def image_part(mime_type: str, data: bytes) -> types.Part:
    return types.Part(inline_data=types.Blob(mime_type=mime_type, data=data))


def model_answering(response: types.GenerateContentResponse) -> tuple[GeminiImageModel, list]:
    calls: list[dict] = []

    def generate_content(**kwargs):
        calls.append(kwargs)
        return response

    client = SimpleNamespace(models=SimpleNamespace(generate_content=generate_content))
    return GeminiImageModel(client, MODEL), calls  # type: ignore[arg-type]


def test_default_image_model_is_gemini():
    assert DEFAULT_IMAGE_MODEL == MODEL


def test_png_is_returned_as_is_and_png_is_requested():
    png = image_bytes("PNG")
    model, calls = model_answering(answer(types.Part(text="here"), image_part("image/png", png)))

    assert model.generate_png("a fox") == png
    [call] = calls
    assert call["model"] == MODEL
    assert call["config"].image_config.output_mime_type == "image/png"


def test_jpeg_is_reencoded_as_png():
    model, _ = model_answering(answer(image_part("image/jpeg", image_bytes("JPEG"))))

    assert model.generate_png("an owl").startswith(PNG_SIGNATURE)


@pytest.mark.parametrize(
    "response",
    [
        answer(types.Part(text="I can't draw that.")),
        types.GenerateContentResponse(candidates=[]),
        answer(image_part("image/webp", b"RIFF....WEBP")),
        answer(image_part("image/jpeg", b"not an image")),
    ],
)
def test_no_usable_image_raises(response: types.GenerateContentResponse):
    model, _ = model_answering(response)

    with pytest.raises(ImageGenerationError):
        model.generate_png("a cat")
