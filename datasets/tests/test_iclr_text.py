"""Exercise fallback, provenance, and safe resumption without optional PDF libraries."""

from __future__ import annotations

import importlib.util
import json
import signal
from pathlib import Path
from types import SimpleNamespace

import pytest

MODULE_PATH = Path(__file__).resolve().parents[1] / "iclr_text.py"
SPEC = importlib.util.spec_from_file_location("iclr_text_under_test", MODULE_PATH)
assert SPEC is not None and SPEC.loader is not None
iclr_text = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(iclr_text)

TEXT = "An informative scientific paper with equations, results, and references.\n" * 3


@pytest.fixture
def paths(tmp_path):
    pdf = tmp_path / "paper.pdf"
    pdf.write_bytes(b"%PDF-1.4\nplaceholder for mocked extraction\n")
    return pdf, tmp_path / "parsed" / "paper.txt"


def test_short_markdown_falls_back_and_records_provenance(paths, monkeypatch):
    pdf, output = paths
    monkeypatch.setattr(iclr_text, "_extract_markdown", lambda _: ("too short", 2))
    monkeypatch.setattr(iclr_text, "_extract_pymupdf", lambda _: (TEXT, 2))
    monkeypatch.setattr(iclr_text, "_version", lambda _: "1.2.3")
    metadata = iclr_text.extract_pdf(pdf, output)
    assert output.read_text(encoding="utf-8") == TEXT
    assert metadata["extractor"] == "pymupdf"
    assert metadata["extractor_version"] == "1.2.3"
    assert metadata["page_count"] == 2
    assert metadata["character_count"] == len(TEXT)
    assert [attempt["status"] for attempt in metadata["attempts"]] == ["failed", "ok"]
    assert "Text too short" in metadata["attempts"][0]["error"]
    assert json.loads(output.with_suffix(".txt.meta.json").read_text()) == metadata


def test_unavailable_backends_fall_back_to_pypdf_and_allow_blank_pages(paths, monkeypatch):
    pdf, output = paths
    imports = []
    pages = [SimpleNamespace(extract_text=lambda: None), SimpleNamespace(extract_text=lambda: TEXT)]

    def import_module(name):
        imports.append(name)
        if name == "pypdf":
            return SimpleNamespace(PdfReader=lambda _: SimpleNamespace(pages=pages))
        raise ModuleNotFoundError(name)

    monkeypatch.setattr(iclr_text.importlib, "import_module", import_module)
    metadata = iclr_text.extract_pdf(pdf, output)
    assert imports == ["pymupdf4llm", "pymupdf", "pypdf"]
    assert metadata["extractor"] == "pypdf"
    assert metadata["page_count"] == 2
    assert output.read_text() == TEXT


def test_empty_output_fails_all_backends_and_preserves_previous_text(paths, monkeypatch):
    pdf, output = paths
    output.parent.mkdir()
    output.write_text("previous result", encoding="utf-8")
    for name in ("_extract_markdown", "_extract_pymupdf", "_extract_pypdf", "_extract_pymupdf_ocr"):
        monkeypatch.setattr(iclr_text, name, lambda _: (" \n" * 100, 1))
    monkeypatch.setattr(iclr_text, "_ocr_metadata", lambda: {})
    with pytest.raises(iclr_text.PDFExtractionError) as failure:
        iclr_text.extract_pdf(pdf, output)
    metadata = failure.value.metadata
    assert metadata["status"] == "failed"
    assert len(metadata["attempts"]) == 4
    assert all("Empty text" in attempt["error"] for attempt in metadata["attempts"])
    assert output.read_text() == "previous result"
    assert json.loads(output.with_suffix(".txt.meta.json").read_text()) == metadata


def test_resume_validates_both_pdf_and_text_hashes(paths, monkeypatch):
    pdf, output = paths
    calls = []

    def extract(path):
        calls.append(path)
        return TEXT, 1

    monkeypatch.setattr(iclr_text, "_extract_markdown", extract)
    assert not iclr_text.extract_pdf(pdf, output)["cache_hit"]
    assert iclr_text.extract_pdf(pdf, output)["cache_hit"]
    assert len(calls) == 1
    output.write_text(TEXT.replace("scientific", "misleading"), encoding="utf-8")
    assert not iclr_text.extract_pdf(pdf, output)["cache_hit"]
    assert output.read_text() == TEXT
    pdf.write_bytes(pdf.read_bytes() + b"changed source")
    assert not iclr_text.extract_pdf(pdf, output)["cache_hit"]
    assert len(calls) == 3


@pytest.mark.parametrize("corrupt_metadata", ["not JSON", "[]", '{"status":"ok"}'])
def test_incomplete_metadata_is_not_reused(paths, monkeypatch, corrupt_metadata):
    pdf, output = paths
    output.parent.mkdir()
    output.write_text(TEXT, encoding="utf-8")
    output.with_suffix(".txt.meta.json").write_text(corrupt_metadata)
    monkeypatch.setattr(iclr_text, "_extract_markdown", lambda _: (TEXT, 1))
    assert not iclr_text.extract_pdf(pdf, output)["cache_hit"]


def test_atomic_write_failure_preserves_destination_and_cleans_temporary_files(paths, monkeypatch):
    pdf, output = paths
    output.parent.mkdir()
    output.write_text("previous result")
    monkeypatch.setattr(iclr_text, "_extract_markdown", lambda _: (TEXT, 1))

    def fail_replace(source, destination):
        raise OSError("simulated disk failure")

    monkeypatch.setattr(iclr_text.os, "replace", fail_replace)
    with pytest.raises(OSError, match="simulated disk failure"):
        iclr_text.extract_pdf(pdf, output)
    assert output.read_text() == "previous result"
    assert list(output.parent.iterdir()) == [output]


def test_pdf_cannot_be_overwritten_by_output(paths):
    pdf, _ = paths
    before = pdf.read_bytes()
    with pytest.raises(ValueError, match="must differ"):
        iclr_text.extract_pdf(pdf, pdf)
    assert pdf.read_bytes() == before


def test_real_pymupdf_extracts_all_pages(paths, monkeypatch):
    pymupdf = pytest.importorskip("pymupdf")
    pdf, output = paths
    with pymupdf.open() as document:
        for label in ("First page", "Second page"):
            page = document.new_page()
            page.insert_textbox(pymupdf.Rect(50, 50, 550, 700), label + "\n" + TEXT)
        document.save(str(pdf))

    def unavailable(_):
        raise ImportError("PyMuPDF4LLM is optional")

    monkeypatch.setattr(iclr_text, "_extract_markdown", unavailable)
    metadata = iclr_text.extract_pdf(pdf, output)
    assert metadata["extractor"] == "pymupdf"
    assert metadata["page_count"] == 2
    assert "First page" in output.read_text()
    assert "Second page" in output.read_text()


def test_deadline_signal_falls_back_and_restores_handler_without_waiting(paths, monkeypatch):
    pdf, output = paths
    previous_handler = signal.getsignal(signal.SIGALRM)
    timers = []
    original_setitimer = signal.setitimer

    def record_timer(which, delay, interval=0):
        timers.append(delay)
        return original_setitimer(which, delay, interval)

    def timed_out_backend(_):
        signal.raise_signal(signal.SIGALRM)
        pytest.fail("The timeout signal should interrupt the backend")

    monkeypatch.setattr(signal, "setitimer", record_timer)
    monkeypatch.setattr(iclr_text, "_extract_markdown", timed_out_backend)
    monkeypatch.setattr(iclr_text, "_extract_pymupdf", lambda _: (TEXT, 1))
    metadata = iclr_text.extract_pdf(pdf, output)
    assert metadata["extractor"] == "pymupdf"
    assert metadata["extractor_timeout_seconds"] == 120
    assert metadata["attempts"][0]["timed_out"] is True
    assert "TimeoutError" in metadata["attempts"][0]["error"]
    assert metadata["attempts"][0]["timeout_seconds"] == 120
    assert timers[:4] == [120, 0, 120, 0]
    assert signal.getsignal(signal.SIGALRM) == previous_handler


def test_deadline_restores_existing_timer_after_backend_error(paths, monkeypatch):
    pdf, _ = paths
    restored_handler = object()
    handlers, timers = [], []
    times = iter([10.0, 12.0])
    monkeypatch.setattr(signal, "getsignal", lambda _: restored_handler)
    monkeypatch.setattr(signal, "getitimer", lambda _: (50.0, 5.0))
    monkeypatch.setattr(signal, "signal", lambda number, handler: handlers.append(handler))
    monkeypatch.setattr(
        signal, "setitimer", lambda number, delay, interval=0: timers.append((delay, interval))
    )
    monkeypatch.setattr(iclr_text.time, "monotonic", lambda: next(times))

    def failed_backend(_):
        raise ValueError("Backend error")

    with pytest.raises(ValueError, match="Backend error"):
        iclr_text._extract_with_deadline(failed_backend, pdf)
    assert handlers[-1] is restored_handler
    assert timers == [(120, 0), (0, 0), (48.0, 5.0)]


def test_deadline_escapes_backend_broad_exception_recovery(paths):
    pdf, _ = paths
    recovered = []

    def backend(_):
        try:
            signal.raise_signal(signal.SIGALRM)
        except Exception:
            recovered.append(True)
        return TEXT, 1

    with pytest.raises(TimeoutError, match="120 seconds"):
        iclr_text._extract_with_deadline(backend, pdf)
    assert recovered == []


def test_valid_legacy_cache_without_timeout_metadata_is_reused(paths, monkeypatch):
    pdf, output = paths
    monkeypatch.setattr(iclr_text, "_extract_markdown", lambda _: (TEXT, 1))
    metadata = iclr_text.extract_pdf(pdf, output)
    metadata.pop("extractor_timeout_seconds")
    for attempt in metadata["attempts"]:
        attempt.pop("timeout_seconds")
    output.with_suffix(".txt.meta.json").write_text(json.dumps(metadata), encoding="utf-8")
    monkeypatch.setattr(
        iclr_text, "_extract_with_deadline", lambda *_: pytest.fail("Cache should be reused")
    )
    assert iclr_text.extract_pdf(pdf, output)["cache_hit"] is True


def test_ocr_runs_only_after_reference_extractors_and_records_settings(
    paths, monkeypatch, mocked_ocr_pages
):
    pdf, output = paths
    called = []

    def backend(name, text):
        def extract(_):
            called.append(name)
            return text, 9

        return extract

    for name in ("_extract_markdown", "_extract_pymupdf", "_extract_pypdf"):
        monkeypatch.setattr(iclr_text, name, backend(name, ""))
    monkeypatch.setattr(iclr_text, "_extract_pymupdf_ocr", backend("pymupdf_ocr", TEXT))
    monkeypatch.setattr(iclr_text, "_version", lambda name: "1.28.2")
    metadata = iclr_text.extract_pdf(pdf, output)
    assert called == ["_extract_markdown", "_extract_pymupdf", "_extract_pypdf", "pymupdf_ocr"]
    assert metadata["extractor"] == "pymupdf_ocr"
    assert metadata["extractor_version"] == "1.28.2"
    assert metadata["page_count"] == 9
    assert metadata["ocr"]["language"] == "eng"
    assert metadata["ocr"]["dpi"] == 300
    assert metadata["ocr"]["full_page"] is True
    assert metadata["ocr"]["mupdf_version"] == "1.28.2"
    assert metadata["ocr"]["traineddata_sha256"] == iclr_text._sha256(
        mocked_ocr_pages["tessdata"] / "eng.traineddata"
    )
    assert iclr_text.extract_pdf(pdf, output)["cache_hit"] is True


@pytest.fixture
def mocked_ocr_pages(monkeypatch, tmp_path):
    tessdata = tmp_path / "tessdata"
    tessdata.mkdir()
    (tessdata / "eng.traineddata").write_bytes(b"Mock English trained data")
    state = {"calls": [], "textpages": [], "tessdata": tessdata, "fail_on_page": None}

    class Document:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def __len__(self):
            return 2

        def __iter__(self):
            return iter([SimpleNamespace(get_textpage_ocr=get_textpage_ocr, get_text=get_text)] * 2)

    def get_textpage_ocr(**kwargs):
        state["calls"].append(kwargs)
        index = len(state["calls"])
        if state["fail_on_page"] == index:
            raise TimeoutError("Page OCR timed out")
        return f"OCR textpage {index}"

    def get_text(*, textpage):
        state["textpages"].append(textpage)
        return f"Recognized page {len(state['textpages'])}\n"

    monkeypatch.setenv("TESSDATA_PREFIX", str(tessdata))
    monkeypatch.setattr(
        iclr_text.importlib,
        "import_module",
        lambda _: SimpleNamespace(open=lambda _: Document(), VersionFitz="1.28.2"),
    )
    return state


def test_ocr_reads_every_full_page_using_ocr_textpages(paths, mocked_ocr_pages):
    pdf, _ = paths
    text, page_count = iclr_text._extract_pymupdf_ocr(pdf)
    assert page_count == 2
    assert text == "Recognized page 1\n\n\f\nRecognized page 2\n"
    assert (
        mocked_ocr_pages["calls"]
        == [
            {
                "language": "eng",
                "dpi": 300,
                "full": True,
                "tessdata": str(mocked_ocr_pages["tessdata"]),
            }
        ]
        * 2
    )
    assert mocked_ocr_pages["textpages"] == ["OCR textpage 1", "OCR textpage 2"]


def test_ocr_page_timeout_rejects_partial_document(paths, mocked_ocr_pages):
    pdf, _ = paths
    mocked_ocr_pages["fail_on_page"] = 2
    with pytest.raises(TimeoutError, match="Page OCR timed out"):
        iclr_text._extract_pymupdf_ocr(pdf)
    assert len(mocked_ocr_pages["calls"]) == 2
    assert len(mocked_ocr_pages["textpages"]) == 1


def test_missing_optional_traineddata_is_recorded_as_extraction_failure(paths, monkeypatch):
    pdf, output = paths
    for name in ("_extract_markdown", "_extract_pymupdf", "_extract_pypdf"):
        monkeypatch.setattr(iclr_text, name, lambda _: ("", 1))
    monkeypatch.setenv("TESSDATA_PREFIX", str(pdf.parent / "missing-model-directory"))
    with pytest.raises(iclr_text.PDFExtractionError) as error:
        iclr_text.extract_pdf(pdf, output)
    assert error.value.metadata["attempts"][-1]["extractor"] == "pymupdf_ocr"
    assert "requires eng.traineddata" in error.value.metadata["attempts"][-1]["error"]
    assert not output.exists()


def test_ocr_version_identifies_the_bundled_pymupdf_distribution():
    assert iclr_text._version("pymupdf_ocr") == iclr_text._version("pymupdf")
