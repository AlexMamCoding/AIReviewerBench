"""Verify local figure artifacts before freezing their bytes into independent requests."""

import base64
from pathlib import Path, PurePosixPath

from PIL import Image

from aireviewarena.adapters.storage.filesystem import digest, get_document, read_json
from aireviewarena.domain.models import ImageInput


def paper_visuals(workspace, config, paper_id, document_hash):
    if config.input.mode != "normalized_source_text_with_images":
        return (), None
    manifest = read_json(Path(config.input.visual_manifest))["papers"][paper_id]
    if manifest["document_hash"] != document_hash:
        raise ValueError("Visual manifest source document hash mismatch")
    assets = manifest["assets"]
    if not 1 <= len(assets) <= 600:
        raise ValueError("Visual input requires between one and 600 verified images")
    document = get_document(workspace, document_hash)
    blocks = {block.block_id for block in document.blocks}
    images = tuple(_load_asset(workspace, asset, blocks, len(assets)) for asset in assets)
    if sum(len(base64.b64decode(image.data_base64)) for image in images) > 64 * 1024**2:
        raise ValueError("Total decoded image bytes exceed the official 64 MiB limit")
    return images, {"manifest": manifest, "manifest_hash": digest(manifest)}


def _load_asset(workspace, asset, blocks, count):
    path = Path(asset["path"]).resolve()
    if not path.is_relative_to(workspace.resolve()):
        raise ValueError("Visual artifact path escapes workspace")
    source = _visible_source(asset["source"])
    if not asset["block_ids"] or not set(asset["block_ids"]) <= blocks:
        raise ValueError("Image provenance cites an absent manuscript block")
    _check_dimensions(path, asset, count)
    data = path.read_bytes()
    if len(data) > 32 * 1024**2:
        raise ValueError("Single inline image exceeds the official 32 MiB limit")
    return ImageInput(asset["mime_type"], base64.b64encode(data).decode(), asset["sha256"], source)


def _visible_source(source):
    if not isinstance(source, str) or not source or "\\" in source:
        raise ValueError("Invalid visible image source")
    source_path = PurePosixPath(source)
    if source_path.is_absolute() or ".." in source_path.parts:
        raise ValueError("Visible image source must be a relative manuscript reference")
    return source


def _check_dimensions(path, asset, count):
    with Image.open(path) as image:
        if image.size != (asset["width"], asset["height"]):
            raise ValueError("Visual artifact dimensions differ from manifest")
        if image.format not in {"PNG", "JPEG"}:
            raise ValueError("Visual artifacts must be normalized PNG or JPEG")
        image.verify()
        maximum = 4096 if count >= 15 else 8192
        if not 1 <= min(image.size) <= max(image.size) <= maximum:
            raise ValueError("Visual artifact exceeds official dimension limits")
