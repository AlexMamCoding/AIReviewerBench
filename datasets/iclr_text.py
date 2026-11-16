"""Local PDF extraction using the AI-Scientist review benchmark's fallback order.

The reference is ``AI-Scientist/ai_scientist/perform_review.py:load_paper``:
PyMuPDF4LLM Markdown, PyMuPDF plain text, then pypdf plain text, requiring at
least 100 characters. An optional fourth fallback renders pages for local
Tesseract OCR. No language model or remote service is involved.
"""

from __future__ import annotations

import hashlib
import importlib
import importlib.metadata
import json
import os
import signal
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

MIN_CHARACTERS = 100
SCHEMA_VERSION = 1
EXTRACTORS = ("pymupdf4llm", "pymupdf", "pypdf", "pymupdf_ocr")
EXTRACTOR_TIMEOUT_SECONDS = 120
OCR_LANGUAGE = "eng"
OCR_DPI = 300


class _ExtractionDeadline(BaseException):
    """Escape converters that catch ordinary exceptions while recovering tables."""


class PDFExtractionError(RuntimeError):
    """All extractors failed; ``metadata`` contains their individual errors."""

    def __init__(self, metadata: dict[str, Any]) -> None:
        self.metadata = metadata
        details = "; ".join(
            f"{attempt['extractor']}: {attempt['error']}" for attempt in metadata["attempts"]
        )
        super().__init__(f"Unable to extract usable PDF text: {details}")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _atomic_write(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", dir=path.parent, prefix=f".{path.name}.", suffix=".tmp", delete=False
        ) as stream:
            temporary = Path(stream.name)
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _write_metadata(path: Path, metadata: dict[str, Any]) -> None:
    _atomic_write(path, (json.dumps(metadata, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))


def _version(name: str) -> str | None:
    if name == "pymupdf_ocr":
        name = "pymupdf"
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return None


def _extract_markdown(pdf_path: Path) -> tuple[str, int]:
    markdown = importlib.import_module("pymupdf4llm")
    pymupdf = importlib.import_module("pymupdf")
    text = markdown.to_markdown(str(pdf_path))
    with pymupdf.open(str(pdf_path)) as document:
        page_count = len(document)
    return text, page_count


def _extract_pymupdf(pdf_path: Path) -> tuple[str, int]:
    pymupdf = importlib.import_module("pymupdf")
    with pymupdf.open(str(pdf_path)) as document:
        return "".join(page.get_text() for page in document), len(document)


def _extract_pypdf(pdf_path: Path) -> tuple[str, int]:
    pypdf = importlib.import_module("pypdf")
    with pdf_path.open("rb") as stream:
        reader = pypdf.PdfReader(stream)
        return "".join(page.extract_text() or "" for page in reader.pages), len(reader.pages)


def _tessdata_directory() -> Path:
    configured = os.environ.get("TESSDATA_PREFIX")
    return Path(configured) if configured else Path(__file__).resolve().parent / ".ocr" / "tessdata"


def _ocr_metadata() -> dict[str, Any]:
    pymupdf = importlib.import_module("pymupdf")
    model_path = _tessdata_directory() / f"{OCR_LANGUAGE}.traineddata"
    return {
        "engine": "Tesseract bundled with MuPDF",
        "mupdf_version": getattr(pymupdf, "VersionFitz", None),
        "language": OCR_LANGUAGE,
        "dpi": OCR_DPI,
        "full_page": True,
        "traineddata_file": model_path.name,
        "traineddata_sha256": _sha256(model_path) if model_path.is_file() else None,
    }


def _extract_pymupdf_ocr(pdf_path: Path) -> tuple[str, int]:
    """OCR complete rendered pages, including glyphs drawn as vector paths.

    PyMuPDF bundles Tesseract; only its English trained data is optional. The
    model must already be installed locally. No partially OCRed document is
    accepted when a page fails, and extraction never downloads model files.
    """
    tessdata = _tessdata_directory()
    if not (tessdata / f"{OCR_LANGUAGE}.traineddata").is_file():
        raise FileNotFoundError(
            "Optional OCR requires eng.traineddata; run datasets/setup_ocr.py "
            "or set TESSDATA_PREFIX to an installed tessdata directory"
        )
    pymupdf = importlib.import_module("pymupdf")
    texts = []
    with pymupdf.open(str(pdf_path)) as document:
        page_count = len(document)
        for page in document:
            textpage = page.get_textpage_ocr(
                language=OCR_LANGUAGE, dpi=OCR_DPI, full=True, tessdata=str(tessdata)
            )
            texts.append(page.get_text(textpage=textpage))
    return "\n\f\n".join(texts), page_count


def _extract_with_deadline(
    backend: Callable[[Path], tuple[str, int]], pdf_path: Path
) -> tuple[str, int]:
    """Bound one backend in the main thread of a Unix extraction worker.

    Python delivers SIGALRM at interpreter checkpoints, so a native extension
    that never returns to Python can delay delivery. The reference converters
    repeatedly return to Python between pages and table-processing operations.
    """
    previous_handler = signal.getsignal(signal.SIGALRM)
    previous_timer = signal.getitimer(signal.ITIMER_REAL)
    started = time.monotonic()

    def timed_out(signum: int, frame: Any) -> None:
        raise _ExtractionDeadline(f"Extraction exceeded {EXTRACTOR_TIMEOUT_SECONDS} seconds")

    signal.signal(signal.SIGALRM, timed_out)
    try:
        signal.setitimer(signal.ITIMER_REAL, EXTRACTOR_TIMEOUT_SECONDS)
        return backend(pdf_path)
    except _ExtractionDeadline as error:
        raise TimeoutError(str(error)) from error
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous_handler)
        if previous_timer[0] > 0:
            remaining = max(previous_timer[0] - (time.monotonic() - started), 0.000001)
            signal.setitimer(signal.ITIMER_REAL, remaining, previous_timer[1])


def _cached_metadata(
    text_path: Path, metadata_path: Path, pdf_sha256: str
) -> dict[str, Any] | None:
    try:
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        if not isinstance(metadata, dict):
            return None
        content = text_path.read_bytes()
        text = content.decode("utf-8")
        page_count = metadata.get("page_count")
        if (
            metadata.get("schema_version") != SCHEMA_VERSION
            or metadata.get("status") != "ok"
            or metadata.get("min_characters") != MIN_CHARACTERS
            or metadata.get("extractor") not in EXTRACTORS
            or metadata.get("pdf_sha256") != pdf_sha256
            or metadata.get("text_sha256") != hashlib.sha256(content).hexdigest()
            or metadata.get("character_count") != len(text)
            or type(page_count) is not int
            or page_count < 1
            or len(text) < MIN_CHARACTERS
            or not text.strip()
        ):
            return None
        if metadata["extractor"] == "pymupdf_ocr":
            ocr = metadata.get("ocr")
            if not isinstance(ocr, dict) or any(
                ocr.get(key) != expected
                for key, expected in {
                    "language": OCR_LANGUAGE,
                    "dpi": OCR_DPI,
                    "full_page": True,
                }.items()
            ):
                return None
        return {**metadata, "cache_hit": True}
    except (OSError, UnicodeError, ValueError):
        return None


def extract_pdf(pdf_path: Path, text_path: Path) -> dict[str, Any]:
    """Write all PDF pages as UTF-8 text and return extraction provenance.

    A ``<text_path>.meta.json`` sidecar records hashes, backend/version, page and
    character counts, and each attempted backend. Existing output is reused only
    when its metadata and both file hashes validate. Extraction failures write
    failure metadata and raise :class:`PDFExtractionError`, leaving any existing
    text untouched. Individual files are replaced atomically; a crash between
    text and metadata writes is detected on the next call by hash validation.
    Each backend has a 120-second Unix signal deadline; call this function in
    the main thread of a worker process. Valid caches made before deadlines
    were introduced remain reusable. The optional final Tesseract fallback
    uses PyMuPDF's bundled engine and renders complete pages at 300 DPI.
    """
    pdf_path, text_path = Path(pdf_path), Path(text_path)
    metadata_path = text_path.with_suffix(text_path.suffix + ".meta.json")
    if pdf_path.resolve() in {text_path.resolve(), metadata_path.resolve()}:
        raise ValueError("The PDF input must differ from the text and metadata outputs")

    pdf_sha256 = _sha256(pdf_path)
    cached = _cached_metadata(text_path, metadata_path, pdf_sha256)
    if cached is not None:
        return cached

    metadata: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "status": "failed",
        "reference": "AI-Scientist/ai_scientist/perform_review.py:load_paper",
        "min_characters": MIN_CHARACTERS,
        "extractor_timeout_seconds": EXTRACTOR_TIMEOUT_SECONDS,
        "pdf_sha256": pdf_sha256,
        "extractor": None,
        "extractor_version": None,
        "page_count": None,
        "character_count": 0,
        "text_sha256": None,
        "cache_hit": False,
        "attempts": [],
    }
    backends = (_extract_markdown, _extract_pymupdf, _extract_pypdf, _extract_pymupdf_ocr)
    for name, backend in zip(EXTRACTORS, backends, strict=True):
        attempt: dict[str, Any] = {
            "extractor": name,
            "extractor_version": _version(name),
            "timeout_seconds": EXTRACTOR_TIMEOUT_SECONDS,
        }
        try:
            if name == "pymupdf_ocr":
                attempt["ocr"] = _ocr_metadata()
            text, page_count = _extract_with_deadline(backend, pdf_path)
            if not isinstance(text, str):
                raise TypeError("Extractor did not return a string")
            attempt["character_count"] = len(text)
            attempt["page_count"] = page_count
            if not text.strip():
                raise ValueError("Empty text extracted (the PDF may require OCR)")
            if len(text) < MIN_CHARACTERS:
                raise ValueError(f"Text too short: {len(text)} characters < {MIN_CHARACTERS}")
            if type(page_count) is not int or page_count < 1:
                raise ValueError("PDF contains no readable pages")
            content = text.encode("utf-8")
        except Exception as error:
            attempt.update(status="failed", error=f"{type(error).__name__}: {error}")
            if isinstance(error, TimeoutError):
                attempt["timed_out"] = True
            metadata["attempts"].append(attempt)
            continue

        attempt["status"] = "ok"
        metadata["attempts"].append(attempt)
        metadata.update(
            status="ok",
            extractor=name,
            extractor_version=attempt["extractor_version"],
            page_count=page_count,
            character_count=len(text),
            text_sha256=hashlib.sha256(content).hexdigest(),
        )
        if name == "pymupdf_ocr":
            metadata["ocr"] = attempt["ocr"]
        _atomic_write(text_path, content)
        _write_metadata(metadata_path, metadata)
        return metadata

    _write_metadata(metadata_path, metadata)
    raise PDFExtractionError(metadata)
