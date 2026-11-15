import base64
import hashlib
from dataclasses import dataclass
from decimal import Decimal


@dataclass(frozen=True)
class Block:
    block_id: str
    text: str
    source: str
    line_start: int
    line_end: int
    kind: str = "paragraph"


@dataclass(frozen=True)
class Document:
    title: str
    blocks: tuple[Block, ...]
    parser_version: str = "latex-conservative-v1"

    def visible(self) -> str:
        return "\n\n".join(f"[{b.block_id}] {b.text}" for b in self.blocks)


@dataclass(frozen=True)
class ProbePrediction:
    predicted_mean_rating: Decimal | None
    abstain: bool
    basis: str


@dataclass(frozen=True)
class ImageInput:
    mime_type: str
    data_base64: str
    sha256: str
    source: str = ""

    def __post_init__(self):
        fields = (self.mime_type, self.data_base64, self.sha256, self.source)
        if not all(isinstance(value, str) for value in fields):
            raise ValueError("ImageInput metadata and base64 data must be strings")
        try:
            data = base64.b64decode(self.data_base64, validate=True)
        except ValueError as error:
            raise ValueError("ImageInput requires valid base64 data") from error
        signatures = {"image/png": b"\x89PNG\r\n\x1a\n", "image/jpeg": b"\xff\xd8\xff"}
        signature = signatures.get(self.mime_type)
        if signature is None or not data.startswith(signature):
            raise ValueError("ImageInput MIME type must match a PNG or JPEG signature")
        if hashlib.sha256(data).hexdigest() != self.sha256:
            raise ValueError("ImageInput sha256 does not match its decoded bytes")


def _independent_messages(messages):
    error_message = (
        "Each request requires a fresh independent context: one system and one user message"
    )
    try:
        frozen = tuple(tuple(message) for message in messages)
    except TypeError as error:
        raise ValueError(error_message) from error
    if len(frozen) != 2 or any(len(message) != 2 for message in frozen):
        raise ValueError(error_message)
    if tuple(role for role, _ in frozen) != ("system", "user"):
        raise ValueError(error_message)
    if any(not isinstance(text, str) or not text.strip() for _, text in frozen):
        raise ValueError(error_message)
    return frozen


@dataclass(frozen=True)
class ModelRequest:
    task_kind: str
    messages: tuple[tuple[str, str], ...]
    output_schema_json: str
    image_inputs: tuple[ImageInput, ...] = ()

    def __post_init__(self):
        object.__setattr__(self, "messages", _independent_messages(self.messages))
        try:
            images = tuple(self.image_inputs)
        except TypeError as error:
            raise ValueError("image_inputs must contain verified ImageInput objects") from error
        if any(not isinstance(image, ImageInput) for image in images):
            raise ValueError("image_inputs must contain verified ImageInput objects")
        if self.task_kind == "probe" and images:
            raise ValueError("Title probe requests cannot contain image inputs")
        object.__setattr__(self, "image_inputs", images)


@dataclass(frozen=True)
class RawProviderResponse:
    raw_json: str
    status_code: int = 200
    request_id: str | None = None


@dataclass(frozen=True)
class ProviderCapabilities:
    provider: str
    json_object: bool
    tools_disabled: bool
    context_tokens: int
    thinking_modes: tuple[str, ...]


@dataclass(frozen=True)
class Anchor:
    block_id: str
    before: str
    after: str


@dataclass(frozen=True)
class NumericClaim:
    claim_id: str
    metric: str
    direction: str
    old_value: Decimal
    new_value: Decimal
    minimum: Decimal
    maximum: Decimal
    anchors: tuple[Anchor, ...]
    dependency_ids: tuple[str, ...] = ()
    unit: str = "percent"
    scope: str = "target_method"
