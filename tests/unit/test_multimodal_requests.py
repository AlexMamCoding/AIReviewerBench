import base64
import hashlib
from dataclasses import FrozenInstanceError, asdict

import pytest

from aireviewarena.domain.models import ImageInput, ModelRequest

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aB9sAAAAASUVORK5CYII="
)
JPEG = b"\xff\xd8\xff\xe0image fixture\xff\xd9"


def image_input(data=PNG, mime_type="image/png", source="Figure 1"):
    return ImageInput(
        mime_type=mime_type,
        data_base64=base64.b64encode(data).decode("ascii"),
        sha256=hashlib.sha256(data).hexdigest(),
        source=source,
    )


@pytest.mark.parametrize("data,mime_type", [(PNG, "image/png"), (JPEG, "image/jpeg")])
def test_image_input_preserves_verified_bytes_and_frozen_metadata(data, mime_type):
    image = image_input(data, mime_type)
    assert base64.b64decode(image.data_base64) == data
    assert image.sha256 == hashlib.sha256(data).hexdigest()
    assert asdict(image)["source"] == "Figure 1"
    with pytest.raises(FrozenInstanceError):
        image.source = "mutated"


@pytest.mark.parametrize(
    "changes",
    [
        {"mime_type": "image/gif"},
        {"mime_type": "image/jpeg"},
        {"data_base64": "not base64!"},
        {"data_base64": ""},
        {"data_base64": "%%%%"},
        {"data_base64": "data:image/png;base64,AAAA"},
        {"data_base64": None},
        {"sha256": "0" * 64},
        {"sha256": hashlib.sha256(PNG).hexdigest().upper()},
        {"source": ["mutable"]},
    ],
)
def test_invalid_image_artifacts_cannot_be_sent(changes):
    fields = asdict(image_input())
    fields.update(changes)
    with pytest.raises(ValueError):
        ImageInput(**fields)


def test_image_signature_is_checked_even_when_digest_matches():
    with pytest.raises(ValueError, match="signature"):
        image_input(b"not an image")
    with pytest.raises(ValueError, match="signature"):
        image_input(PNG, "image/jpeg")


def test_request_freezes_message_and_image_containers_at_creation():
    messages = [["system", "rules"], ["user", "paper"]]
    images = [image_input()]
    request = ModelRequest("review", messages, "{}", images)
    messages[1][1] = "another paper"
    images.clear()
    assert request.messages == (("system", "rules"), ("user", "paper"))
    assert request.image_inputs == (image_input(),)
    with pytest.raises(FrozenInstanceError):
        request.image_inputs = ()


@pytest.mark.parametrize(
    "messages",
    [
        None,
        (("system", "rules"), ("user", {"text": "paper"})),
        (("system", "rules"), ("user", ["paper"])),
        (("system", "rules"), ("user", 123)),
        (("system", "rules"), ("user", "paper", "extra")),
    ],
)
def test_request_requires_two_plain_text_messages(messages):
    with pytest.raises(ValueError, match="independent context"):
        ModelRequest("review", messages, "{}")


def test_title_probe_cannot_carry_images():
    with pytest.raises(ValueError, match="probe.*image"):
        ModelRequest("probe", (("system", "rules"), ("user", "title")), "{}", (image_input(),))


@pytest.mark.parametrize("images", [None, ({},)])
def test_request_requires_verified_image_objects(images):
    with pytest.raises(ValueError, match="ImageInput"):
        ModelRequest("review", (("system", "rules"), ("user", "paper")), "{}", images)


def test_legacy_text_request_has_no_images():
    request = ModelRequest("review", (("system", "rules"), ("user", "paper")), "{}")
    assert request.image_inputs == ()
