"""Resolve visible TeX figures and rasterize their original bytes without running TeX."""

import re
from pathlib import Path, PurePosixPath
from typing import Any

from aireviewarena.adapters.papers.latex import braced, strip_comments
from aireviewarena.adapters.storage.filesystem import atomic_write, digest
from aireviewarena.domain.models import Document

GRAPHICS = re.compile(r"\\includegraphics\*?\s*(?:\[([^\]]*)\]\s*)?\{")
EXTENSIONS = (".pdf", ".png", ".jpg", ".jpeg")
ALLOWED_OPTIONS = {"width", "height", "totalheight", "scale", "keepaspectratio", "page"}


def _safe_path(root: Path, relative: str) -> Path:
    name = PurePosixPath(relative)
    if name.is_absolute() or ".." in name.parts or "\\" in relative or ":" in relative:
        raise ValueError(f"Unsafe or Unresolved image path: {relative}")
    candidate = root / str(name)
    for component in (candidate, *candidate.parents):
        if component == root:
            break
        if component.is_symlink():
            raise ValueError(f"Symlink rejected in image path: {relative}")
    return candidate


def _graphics_directories(document: Document, root: Path, main_tex: str) -> list[PurePosixPath]:
    base = PurePosixPath(main_tex).parent
    directories = [base]
    sources = dict.fromkeys([main_tex, *(block.source for block in document.blocks)])
    for source in sources:
        path = _safe_path(root, source)
        if not path.is_file():
            continue
        text = strip_comments(path.read_text(encoding="utf-8"))
        for match in re.finditer(r"\\graphicspath\s*\{", text):
            value, _ = braced(text, match.end() - 1)
            for item in re.finditer(r"\{([^{}]*)\}", value):
                _safe_path(root, item[1])
                directory = base / item[1]
                if directory not in directories:
                    directories.append(directory)
    return directories


def _resolve_graphic(root: Path, directories: list[PurePosixPath], reference: str) -> Path:
    _safe_path(root, reference)
    for directory in directories:
        candidate = directory / reference
        names = (
            [candidate] if candidate.suffix else [candidate.with_suffix(ext) for ext in EXTENSIONS]
        )
        for name in names:
            path = _safe_path(root, str(name))
            if path.is_file():
                if path.suffix.lower() not in EXTENSIONS:
                    raise ValueError(f"Unsupported scientific image format: {name}")
                return path
    raise ValueError(f"Scientific image not found: {reference}")


def _page_number(options: str | None) -> int:
    page = 1
    for option in (options or "").split(","):
        if not option.strip():
            continue
        key, _, value = option.strip().partition("=")
        if key not in ALLOWED_OPTIONS:
            raise ValueError(f"Unsupported image option requires explicit handling: {key}")
        if key == "page":
            if not value.strip().isdigit() or int(value) < 1:
                raise ValueError("Image page must be a positive integer")
            page = int(value)
    return page


def _visible_blocks(document: Document) -> tuple[str, list[tuple[int, int, str]]]:
    pieces = []
    locations = []
    cursor = 0
    for block in document.blocks:
        text = strip_comments(block.text)
        pieces.append(text)
        locations.append((cursor, cursor + len(text), block.block_id))
        cursor += len(text) + 1
    return "\n".join(pieces), locations


def collect_graphics(document: Document, source_root: Path, main_tex: str) -> list[dict[str, Any]]:
    """Select only includegraphics commands present in the normalized visible document."""
    root = source_root.resolve()
    _safe_path(root, main_tex)
    directories = _graphics_directories(document, root, main_tex)
    visible, locations = _visible_blocks(document)
    selected: dict[tuple[str, int], dict[str, Any]] = {}
    for match in GRAPHICS.finditer(visible):
        reference, end = braced(visible, match.end() - 1)
        reference = reference.strip()
        page = _page_number(match[1])
        path = _resolve_graphic(root, directories, reference)
        source = path.relative_to(root).as_posix()
        key = source, page
        entry = selected.setdefault(
            key,
            {
                "source": source,
                "source_sha256": digest(path.read_bytes()),
                "page": page,
                "block_ids": [],
                "include_refs": [],
            },
        )
        block_ids = [key for start, stop, key in locations if start < end and stop > match.start()]
        entry["block_ids"] = list(dict.fromkeys(entry["block_ids"] + block_ids))
        entry["include_refs"] = list(dict.fromkeys(entry["include_refs"] + [reference]))
    # A malformed command must not quietly disappear from the visual context.
    if len(GRAPHICS.findall(visible)) != len(re.findall(r"\\includegraphics\*?\b", visible)):
        raise ValueError("Unresolved includegraphics command in visible document")
    return list(selected.values())


def _render_pdf(path: Path, page_number: int, dpi: int, max_edge: int):
    import pymupdf
    from PIL import Image

    with pymupdf.open(path) as pdf:
        if pdf.needs_pass or not 1 <= page_number <= len(pdf):
            raise ValueError(f"Unavailable scientific image page: {path.name}, page {page_number}")
        page = pdf[page_number - 1]
        scale = min(dpi / 72, max_edge / max(page.rect.width, page.rect.height))
        pixmap = page.get_pixmap(
            matrix=pymupdf.Matrix(scale, scale), colorspace=pymupdf.csRGB, alpha=False, annots=False
        )
        return Image.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples)


def _render_image(path: Path, page_number: int, dpi: int, max_edge: int):
    from PIL import Image, ImageOps

    if path.suffix.lower() == ".pdf":
        image = _render_pdf(path, page_number, dpi, max_edge)
    else:
        if page_number != 1:
            raise ValueError("Page selection is supported only for PDF figures")
        with Image.open(path) as original:
            if getattr(original, "n_frames", 1) != 1:
                raise ValueError("Animated scientific images require explicit handling")
            mode = "RGBA" if "A" in original.mode else "RGB"
            image = ImageOps.exif_transpose(original).convert(mode)
    image.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
    # Rebuild pixels to exclude author metadata/embedded profiles from output assets.
    return Image.frombytes(image.mode, image.size, image.tobytes())


def prepare_visual_assets(
    document: Document,
    source_root: Path,
    main_tex: str,
    output_dir: Path,
    *,
    dpi: int = 200,
    max_edge: int = 2400,
) -> list[dict[str, Any]]:
    """Create deterministic bounded PNGs and provenance for the original visible figures."""
    from io import BytesIO

    if dpi < 1 or max_edge < 1:
        raise ValueError("Image DPI and maximum edge must be positive")
    root = source_root.resolve()
    assets = []
    for reference in collect_graphics(document, root, main_tex):
        image = _render_image(root / reference["source"], reference["page"], dpi, max_edge)
        buffer = BytesIO()
        image.save(buffer, format="PNG", optimize=False)
        payload = buffer.getvalue()
        sha256 = digest(payload)
        output = output_dir.resolve() / f"{sha256}.png"
        atomic_write(output, payload)
        assets.append(
            {
                **reference,
                "path": str(output),
                "mime_type": "image/png",
                "sha256": sha256,
                "width": image.width,
                "height": image.height,
            }
        )
    return assets
