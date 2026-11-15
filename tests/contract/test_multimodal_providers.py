import asyncio
import base64
import hashlib
import json

import httpx
import pytest

from aireviewarena.adapters.config import Provider
from aireviewarena.adapters.providers.deepseek import DeepSeekProvider
from aireviewarena.adapters.providers.openai_compatible import OpenAICompatibleProvider
from aireviewarena.domain.models import ImageInput, ModelRequest


@pytest.mark.parametrize(
    "kind,adapter",
    [("deepseek", DeepSeekProvider), ("openai_compatible", OpenAICompatibleProvider)],
)
def test_multimodal_transport_keeps_each_paper_and_its_images_isolated(monkeypatch, kind, adapter):
    monkeypatch.setenv("TEST_API_KEY", "offline-placeholder")
    bodies = []

    def handler(request):
        bodies.append(json.loads(request.content))
        return httpx.Response(
            200, json={"choices": [{"message": {"content": "PREVIOUS_RESPONSE_SENTINEL"}}]}
        )

    provider = adapter(
        Provider(kind=kind, api_key_env="TEST_API_KEY"),
        transport=httpx.MockTransport(handler),
    )
    image_sets = []
    for paper_number in (1, 2):
        data = b"\x89PNG\r\n\x1a\n" + f"paper {paper_number}".encode()
        image_sets.append(
            ImageInput(
                "image/png",
                base64.b64encode(data).decode("ascii"),
                hashlib.sha256(data).hexdigest(),
                f"PRIVATE_SOURCE_PATH_{paper_number}/figure.png",
            )
        )

    async def run_requests():
        for paper_number, image in enumerate(image_sets, start=1):
            await provider.complete(
                ModelRequest(
                    "review",
                    (("system", "fixed rules"), ("user", f"paper {paper_number}")),
                    "{}",
                    (image,),
                )
            )
        await provider.complete(
            ModelRequest("probe", (("system", "fixed rules"), ("user", "title only")), "{}")
        )

    asyncio.run(run_requests())
    assert len(bodies) == 3
    for paper_number, (body, image) in enumerate(zip(bodies[:2], image_sets, strict=True), start=1):
        assert body["messages"] == [
            {"role": "system", "content": "fixed rules"},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": f"paper {paper_number}"},
                    {
                        "type": "image_url",
                        "image_url": {
                            "url": f"data:image/png;base64,{image.data_base64}",
                            "detail": "original",
                        },
                    },
                ],
            },
        ]
        serialized = json.dumps(body)
        assert "PRIVATE_SOURCE_PATH" not in serialized
        assert image.sha256 not in serialized
        assert "PREVIOUS_RESPONSE_SENTINEL" not in serialized
        assert "offline-placeholder" not in serialized
        assert "tools" not in body
        assert body["tool_choice"] == "none"
        assert body["response_format"] == {"type": "json_object"}
        assert not (
            {"previous_response_id", "conversation_id", "thread_id", "session_id"} & body.keys()
        )
    assert bodies[2]["messages"] == [
        {"role": "system", "content": "fixed rules"},
        {"role": "user", "content": "title only"},
    ]


def test_payload_preserves_png_and_jpeg_attachment_order():
    images = tuple(
        ImageInput(mime_type, base64.b64encode(data).decode(), hashlib.sha256(data).hexdigest())
        for mime_type, data in (
            ("image/png", b"\x89PNG\r\n\x1a\nfirst image"),
            ("image/jpeg", b"\xff\xd8\xffsecond image\xff\xd9"),
        )
    )
    request = ModelRequest(
        "review", (("system", "rules"), ("user", "Figures 1 and 2")), "{}", images
    )
    body = OpenAICompatibleProvider(Provider()).payload(request)
    parts = body["messages"][1]["content"]
    assert parts[0] == {"type": "text", "text": "Figures 1 and 2"}
    assert [part["image_url"]["url"] for part in parts[1:]] == [
        f"data:{image.mime_type};base64,{image.data_base64}" for image in images
    ]
