"""Source closure and pixel differences outside declared numeric word masks."""

import difflib
import re
import tempfile
import unicodedata
from pathlib import Path

import pymupdf as fitz

from .common import Rejected, file_hash, tree, write
from .variants import NUMBER, OPERATIONS, materialize


def numeric_pairs(plan, condition):
    field = (
        "numeric"
        if "N" in OPERATIONS[condition]
        else "error"
        if "E" in OPERATIONS[condition]
        else None
    )
    pairs = []
    for patch in plan[field]["patches"] if field else []:
        old, new = re.findall(NUMBER, patch["before"]), re.findall(NUMBER, patch["after"])
        pairs.extend((a, b) for a, b in zip(old, new, strict=False) if a != b)
    return set(pairs)


def pixel_check(baseline, edited, pairs, appendix, dpi=72):
    pages = []
    with fitz.open(baseline) as a, fitz.open(edited) as b:
        edited_pages = len(b)
        if len(b) < len(a) or (not appendix and len(a) != len(b)):
            return {
                "status": "NEEDS_HUMAN",
                "reason": "PAGE_COUNT_CHANGED",
                "baseline_pages": len(a),
                "edited_pages": len(b),
            }
        for i in range(len(a)):
            left, right = a[i], b[i]
            if left.rect != right.rect:
                pages.append(
                    {"page": i + 1, "status": "NEEDS_HUMAN", "reason": "PAGE_SIZE_CHANGED"}
                )
                continue
            lw, rw = left.get_text("words", sort=True), right.get_text("words", sort=True)

            def tokens(words):
                return [unicodedata.normalize("NFKC", w[4]) for w in words]

            lt, rt = tokens(lw), tokens(rw)
            masks = []
            unexpected = []
            for kind, i1, i2, j1, j2 in difflib.SequenceMatcher(
                None, lt, rt, autojunk=False
            ).get_opcodes():
                if kind == "equal":
                    continue
                old, new = " ".join(lt[i1:i2]), " ".join(rt[j1:j2])
                numeric_only = re.sub(NUMBER, "#", old) == re.sub(NUMBER, "#", new)
                changes = [
                    (x, y)
                    for x, y in zip(re.findall(NUMBER, old), re.findall(NUMBER, new), strict=False)
                    if x != y
                ]
                if (
                    kind == "replace"
                    and numeric_only
                    and changes
                    and all(p in pairs for p in changes)
                ):
                    masks.extend(
                        fitz.Rect(*w[:4]) + (-0.8, -0.8, 0.8, 0.8) for w in lw[i1:i2] + rw[j1:j2]
                    )
                else:
                    unexpected.append({"before": old[:180], "after": new[:180]})
            # Numeric words are the only mutable raster areas. All other page
            # content, figures, headers and whitespace must render identically.
            with fitz.open() as da, fitz.open() as db:
                da.insert_pdf(a, from_page=i, to_page=i)
                db.insert_pdf(b, from_page=i, to_page=i)
                for rect in masks:
                    da[0].draw_rect(rect, color=None, fill=(1, 1, 1), overlay=True)
                    db[0].draw_rect(rect, color=None, fill=(1, 1, 1), overlay=True)
                pa = da[0].get_pixmap(dpi=dpi, alpha=False)
                pb = db[0].get_pixmap(dpi=dpi, alpha=False)
                identical = pa.samples == pb.samples
            pages.append(
                {
                    "page": i + 1,
                    "status": "PASS" if identical and not unexpected else "NEEDS_HUMAN",
                    "pixels_identical_outside_masks": identical,
                    "masked_word_rectangles": len(masks),
                    "unexpected_text_changes": unexpected,
                }
            )
    return {
        "status": "PASS" if all(p["status"] == "PASS" for p in pages) else "NEEDS_HUMAN",
        "baseline_pages": len(pages),
        "edited_pages": edited_pages,
        "dpi": dpi,
        "mask_policy": "word rectangles containing only registered numeric substitutions; no broad regions hidden",
        "pages": pages,
    }


def verify(project, variant_source, main, condition, plan, baseline_pdf, edited_pdf, output):
    if condition != "V00":
        with tempfile.TemporaryDirectory() as temp:
            target = Path(temp) / "expected"
            materialize(project, target, main, condition, plan)
            expected, actual = tree(target), tree(variant_source)
            if expected != actual:
                raise Rejected("UNDECLARED_SOURCE_CHANGE", condition)
        source_status = "PASS"
    else:
        source_status = "BASELINE"
    render = pixel_check(
        baseline_pdf,
        edited_pdf,
        numeric_pairs(plan, condition),
        bool(set(OPERATIONS[condition]) & {"P", "L"}),
    )
    result = {
        "condition": condition,
        "source_exactly_expected": source_status,
        "baseline_pdf_sha256": file_hash(baseline_pdf),
        "edited_pdf_sha256": file_hash(edited_pdf),
        "render_comparison": render,
        "status": render["status"],
    }
    write(output, result)
    return result
