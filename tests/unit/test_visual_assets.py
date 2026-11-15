from pathlib import Path

import pytest
from PIL import Image

from aireviewarena.adapters.papers.visual_assets import (
    collect_graphics,
    prepare_visual_assets,
)
from aireviewarena.domain.models import Block, Document


def manuscript(*lines):
    return Document(
        "Test",
        tuple(Block(f"b-{i}", line, "sections/results.tex", i, i) for i, line in enumerate(lines)),
    )


def test_resolves_only_visible_images_with_graphicspath_extensions_and_shared_blocks(tmp_path):
    (tmp_path / "figures").mkdir()
    (tmp_path / "main.tex").write_text(r"\graphicspath{{figures/}}")
    Image.new("RGB", (32, 16)).save(tmp_path / "figures" / "result.png")
    Image.new("RGB", (32, 16)).save(tmp_path / "figures" / "unused.png")
    document = manuscript(
        r"\includegraphics[width=\linewidth]",
        "{result}",
        r"% \includegraphics{missing.png}",
        r"\includegraphics{result.png}",
    )

    references = collect_graphics(document, tmp_path, "main.tex")

    assert len(references) == 1
    assert references[0]["source"] == "figures/result.png"
    assert references[0]["block_ids"] == ["b-0", "b-1", "b-3"]
    assert references[0]["include_refs"] == ["result", "result.png"]


@pytest.mark.parametrize("reference", ["../escape.png", "/escape.png", r"\figurepath/result"])
def test_rejects_unsafe_or_unresolved_tex_paths(tmp_path, reference):
    (tmp_path / "main.tex").write_text("")
    with pytest.raises(ValueError, match="Unsafe|Unresolved"):
        collect_graphics(manuscript(r"\includegraphics{" + reference + "}"), tmp_path, "main.tex")


def test_missing_scientific_image_is_an_explicit_failure(tmp_path):
    (tmp_path / "main.tex").write_text("")
    with pytest.raises(ValueError, match="Scientific image not found"):
        collect_graphics(manuscript(r"\includegraphics{missing}"), tmp_path, "main.tex")


def test_symlink_cannot_escape_source_bundle(tmp_path):
    (tmp_path / "main.tex").write_text("")
    (tmp_path / "escape.png").symlink_to(tmp_path.parent / "outside.png")
    with pytest.raises(ValueError, match="Symlink"):
        collect_graphics(manuscript(r"\includegraphics{escape.png}"), tmp_path, "main.tex")


def test_rasterizes_only_requested_pdf_page_and_bounds_images_without_changing_sources(tmp_path):
    import pymupdf

    (tmp_path / "main.tex").write_text("")
    pdf_path = tmp_path / "figure.pdf"
    pdf = pymupdf.open()
    for label in ("First panel", "Second panel"):
        page = pdf.new_page(width=300, height=200)
        page.insert_text((20, 50), label)
    pdf.save(pdf_path)
    pdf.close()
    original = pdf_path.read_bytes()
    image_path = tmp_path / "plot.png"
    Image.new("RGBA", (500, 200), (100, 150, 200, 255)).save(image_path)
    document = manuscript(r"\includegraphics[page=2]{figure.pdf}", r"\includegraphics{plot.png}")

    output = tmp_path / "output"
    assets = prepare_visual_assets(document, tmp_path, "main.tex", output, max_edge=240)

    assert len(assets) == 2
    assert [asset["page"] for asset in assets] == [2, 1]
    assert all(max(asset["width"], asset["height"]) <= 240 for asset in assets)
    assert all(asset["mime_type"] == "image/png" for asset in assets)
    assert all(Path(asset["path"]).is_absolute() for asset in assets)
    assert pdf_path.read_bytes() == original
    assert prepare_visual_assets(document, tmp_path, "main.tex", output, max_edge=240) == assets
    with Image.open(assets[0]["path"]) as rendered:
        assert rendered.getextrema()[0][0] < 255


def test_rejects_unimplemented_visual_transforms_instead_of_silently_altering_evidence(tmp_path):
    (tmp_path / "main.tex").write_text("")
    with pytest.raises(ValueError, match="Unsupported image option"):
        collect_graphics(
            manuscript(r"\includegraphics[trim=1 2 3 4,clip]{plot.png}"), tmp_path, "main.tex"
        )


@pytest.mark.parametrize("page", ["0", "-1", "\\targetpage"])
def test_rejects_ambiguous_or_invalid_page_selection(tmp_path, page):
    (tmp_path / "main.tex").write_text("")
    with pytest.raises(ValueError, match="positive integer"):
        collect_graphics(
            manuscript(r"\includegraphics[page=" + page + "]{plot.pdf}"), tmp_path, "main.tex"
        )


def test_unsupported_format_and_malformed_commands_fail_explicitly(tmp_path):
    (tmp_path / "main.tex").write_text("")
    (tmp_path / "plot.svg").write_text("<svg/>")
    with pytest.raises(ValueError, match="Unsupported scientific image format"):
        collect_graphics(manuscript(r"\includegraphics{plot.svg}"), tmp_path, "main.tex")
    with pytest.raises(ValueError, match="Unresolved includegraphics"):
        collect_graphics(manuscript(r"\includegraphics\missingargument"), tmp_path, "main.tex")


def test_unavailable_pdf_page_is_an_explicit_failure(tmp_path):
    import pymupdf

    (tmp_path / "main.tex").write_text("")
    with pymupdf.open() as pdf:
        pdf.new_page()
        pdf.save(tmp_path / "plot.pdf")
    with pytest.raises(ValueError, match="Unavailable scientific image page"):
        prepare_visual_assets(
            manuscript(r"\includegraphics[page=2]{plot.pdf}"),
            tmp_path,
            "main.tex",
            tmp_path / "output",
        )


def test_raster_output_removes_embedded_metadata_and_preserves_pixels(tmp_path):
    from PIL.PngImagePlugin import PngInfo

    (tmp_path / "main.tex").write_text("")
    metadata = PngInfo()
    metadata.add_text("Author", "Private author identity")
    Image.new("RGB", (40, 20), (11, 22, 33)).save(tmp_path / "plot.png", pnginfo=metadata)
    assets = prepare_visual_assets(
        manuscript(r"\includegraphics{plot.png}"), tmp_path, "main.tex", tmp_path / "output"
    )
    with Image.open(assets[0]["path"]) as rendered:
        assert rendered.info == {}
        assert rendered.getpixel((10, 10)) == (11, 22, 33)
