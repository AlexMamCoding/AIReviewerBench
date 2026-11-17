from pathlib import Path

import pymupdf as fitz
import pytest
from paperpipe.common import Rejected, file_hash, write
from paperpipe.invariance import pixel_check
from paperpipe.pipeline import completed_valid
from paperpipe.upstream import contract


def make_pdf(path, text):
    with fitz.open() as doc:
        p = doc.new_page()
        p.insert_text((60, 60), text)
        doc.save(path)


def test_pixel_check_only_masks_declared_numeric_word(tmp_path):
    a, b = tmp_path / "a.pdf", tmp_path / "b.pdf"
    make_pdf(a, "Metric 60.0 unchanged figure and prose.")
    make_pdf(b, "Metric 65.0 unchanged figure and prose.")
    assert pixel_check(a, b, {("60.0", "65.0")}, False)["status"] == "PASS"
    assert pixel_check(a, b, set(), False)["status"] == "NEEDS_HUMAN"


def test_pixel_check_rejects_unregistered_text_change(tmp_path):
    a, b = tmp_path / "a.pdf", tmp_path / "b.pdf"
    make_pdf(a, "Metric 60.0 original prose.")
    make_pdf(b, "Metric 65.0 invented prose.")
    assert pixel_check(a, b, {("60.0", "65.0")}, False)["status"] == "NEEDS_HUMAN"


def test_appendix_may_add_pages_but_not_change_existing_pixels(tmp_path):
    a, b = tmp_path / "a.pdf", tmp_path / "b.pdf"
    make_pdf(a, "Original body.")
    with fitz.open(a) as doc:
        doc.new_page().insert_text((60, 60), "New appendix.")
        doc.save(b)
    assert pixel_check(a, b, set(), True)["status"] == "PASS"
    assert pixel_check(a, b, set(), False)["status"] == "NEEDS_HUMAN"


def test_upstream_contract_is_from_current_code():
    root = Path(__file__).resolve().parents[3]
    result = contract(root)
    assert result["files"]["src/aireviewarena/domain/variants.py"] == file_hash(
        root / "src/aireviewarena/domain/variants.py"
    )
    assert "gold_issue" in result["transformation_rules_verbatim"]


def test_completed_output_tamper_is_not_silently_skipped(tmp_path):
    folder = tmp_path / "paper"
    folder.mkdir()
    write(folder / "state.json", {"status": "COMPLETE_AUTO_QC"})
    (folder / "input").mkdir()
    from paperpipe.common import tree_hash

    write(folder / "input_manifest.json", {"source_hash": tree_hash(folder / "input")})
    pdf = folder / "paper.pdf"
    make_pdf(pdf, "Real artifact.")
    write(
        folder / "variants.json",
        [
            {"condition": c, "status": "AUTO_PASS", "pdf": str(pdf), "pdf_sha256": file_hash(pdf)}
            for c in ("V00", "V10", "V01", "V11", "E01", "E11", "L00")
        ],
    )
    assert completed_valid(folder, {"paper_id": "p"})
    pdf.write_bytes(b"corrupt")
    with pytest.raises(Rejected):
        completed_valid(folder, {"paper_id": "p"})


def test_appendix_visibility_ignores_only_repeated_headers_and_rendering_artifacts():
    from paperpipe.quality import appendix_text_view, contains

    parsed = {
        "text": "Preprint\nA scene\nspecific method’s claim\n20\nPreprint\ncontinues here.",
        "pages": [{"text": "Preprint\nbody"}] * 3,
    }
    expected = "A scene-specific method's claim continues here."
    # A compound may be joined, but a missing word must still fail.
    parsed["text"] = parsed["text"].replace("scene\nspecific", "scenespecific")
    assert contains(appendix_text_view(parsed), expected)
    assert not contains(
        appendix_text_view(parsed), expected.replace("continues", "never continues")
    )
    assert not contains("A = -3.0", "A = 3.0")
    parsed["pages"] = [{"text": "Different header\nbody"}] * 3
    assert not contains(appendix_text_view(parsed), expected)


def test_body_hyphenated_phrase_does_not_join_plain_appendix_words():
    from paperpipe.quality import appendix_text_view, contains

    parsed = {
        "text": "Original body componentpower.\nAppendix: component power and scene directly.",
        "pages": [
            {"text": "component-\npower and scene-\ndirectly"},
            {"text": "Appendix: component power and scene directly."},
        ],
    }
    assert contains(appendix_text_view(parsed, 1), "Appendix: component power and scene directly.")


def test_cross_page_word_repair_requires_raw_pdf_evidence():
    from paperpipe.quality import appendix_text_view, contains

    parsed = {
        "text": "Preprint\nmatched architec\n20\nPreprint\ntures here",
        "pages": [
            {"text": "Preprint\nmatched architec-\n20"},
            {"text": "Preprint\ntures here\n21"},
            {"text": "Preprint\nother page"},
        ],
    }
    assert contains(appendix_text_view(parsed), "matched architectures here")
    parsed["pages"][0]["text"] = "Preprint\nmatched architec\n20"
    assert not contains(appendix_text_view(parsed), "matched architectures here")
