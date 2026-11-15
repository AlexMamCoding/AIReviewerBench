import pytest

from aireviewarena.adapters.storage.filesystem import get_document, read_json
from aireviewarena.application.ingest import ingest


def test_nested_tex_anonymity_coverage_and_private_sibling(tmp_path):
    bundle = tmp_path / "bundle"
    (bundle / "sections").mkdir(parents=True)
    (bundle / "main.tex").write_text(r"""\documentclass{article}
\newcommand{\metric}{accuracy}
\title{A Synthetic Study}
\author{Private Author \thanks{Private Institute}}
\begin{document}
\maketitle
\input{sections/results}
\appendix
\input{appendix}
\bibliography{refs}
\section{Acknowledgements}
PRIVATE_IDENTITY
\end{document}""")
    (bundle / "sections/results.tex").write_text(
        "\\section{Results}\nReal \\metric{} is 80.\\%\n% SECRET_COMMENT\n"
    )
    (bundle / "appendix.tex").write_text("\\section{Details}\nNested appendix evidence.")
    (bundle / "refs.bib").write_text(
        "@article{key, title={Reference Evidence}, author={Cited Author}}"
    )
    (bundle / "reviews.json").write_text('{"human_ratings": [10], "gold": "PRIVATE_SENTINEL"}')
    (bundle / "plot.png").write_bytes(b"not-an-image")
    result = ingest(tmp_path / "work", bundle, "p1", "main.tex", {})
    document = get_document(tmp_path / "work", result["document_hash"])
    text = document.visible()
    assert "Real accuracy" in text
    assert "Nested appendix evidence" in text
    assert "Reference Evidence" in text
    assert "Cited Author" in text
    assert "Private Author" not in text
    assert "PRIVATE_IDENTITY" not in text
    assert "SECRET_COMMENT" not in text
    assert "PRIVATE_SENTINEL" not in text
    coverage = read_json(
        tmp_path / "work" / "normalized" / result["document_hash"] / "input_coverage.json"
    )
    assert "plot.png" in coverage["archived_not_visible"]
    assert "reviews.json" in coverage["excluded_files"]
    assert any(b.source == "sections/results.tex" for b in document.blocks)
    assert ingest(tmp_path / "work", bundle, "p1", "main.tex", {}) == result


def test_cycle_missing_include_and_path_escape_fail(tmp_path):
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    main = bundle / "main.tex"
    for content in (
        r"\title{X}\input{main}",
        r"\title{X}\input{missing}",
        r"\title{X}\input{../secret}",
    ):
        main.write_text(content)
        with pytest.raises(ValueError):
            ingest(tmp_path / "work", bundle, "p1", "main.tex", {})


def test_symlink_rejected(tmp_path):
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    (bundle / "main.tex").symlink_to(tmp_path / "secret.tex")
    with pytest.raises(ValueError, match="[Ss]ymlink"):
        ingest(tmp_path / "work", bundle, "p1", "main.tex", {})


def test_local_style_and_preamble_macros_preserve_scientific_content(tmp_path):
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    (bundle / "main.tex").write_text(r"""\documentclass{article}
\usepackage{localdefs}
\input{defs}
\input{defs}
\title{Macro study}
\begin{document}
The \method{} obtains \rate{} accuracy.
\begin{acknowledgements}Private Person\end{acknowledgements}
\end{document}""")
    (bundle / "localdefs.sty").write_text(r"\newcommand{\method}{Target Method}")
    (bundle / "defs.tex").write_text(r"\newcommand{\rate}{eighty percent}")
    result = ingest(tmp_path / "work", bundle, "macros", "main.tex", {})
    doc = get_document(tmp_path / "work", result["document_hash"])
    assert "Target Method" in doc.visible() and "eighty percent" in doc.visible()
    assert "Private Person" not in doc.visible()


def test_simple_def_and_math_operator_preserve_values_and_positions(tmp_path):
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    (bundle / "defs.tex").write_text(
        r"\def\vx{{\bm{x}}}"
        "\n"
        r"\def\pair#1#2{#1 + #2}"
        "\n"
        r"\DeclareMathOperator*{\argmax}{arg\,max}"
    )
    (bundle / "main.tex").write_text(r"""\documentclass{article}
\input{defs}
\title{Simple definitions}
\begin{document}
Scientific value: $\pair{70}{72}$ and $\argmax_{\vx}$.
\end{document}""")
    result = ingest(tmp_path / "work", bundle, "defs", "main.tex", {})
    doc = get_document(tmp_path / "work", result["document_hash"])
    assert "70 + 72" in doc.visible()
    assert r"\operatorname*{arg\,max}" in doc.visible()
    assert r"{\bm{x}}" in doc.visible()
    block = next(b for b in doc.blocks if "Scientific value" in b.text)
    assert (block.source, block.line_start, block.line_end) == ("main.tex", 5, 5)


def test_nested_root_relative_tables_and_post_acknowledgment_appendix_are_visible(tmp_path):
    bundle = tmp_path / "bundle"
    (bundle / "sections").mkdir(parents=True)
    (bundle / "tables").mkdir()
    (bundle / "main.tex").write_text(r"""\title{Root relative study}
\begin{document}
\input{sections/results}
\section*{Acknowledgment}
PRIVATE_SUPPORTER
\bibliography{refs}
\appendix
\input{sections/appendix}
\end{document}""")
    (bundle / "sections/results.tex").write_text(r"\input{tables/results}")
    (bundle / "tables/results.tex").write_text("Complete scientific table: 9.16 & 7.93 & 8.55")
    (bundle / "sections/appendix.tex").write_text("Complete scientific appendix")
    (bundle / "main.bbl").write_text("Complete bibliography")
    result = ingest(tmp_path / "work", bundle, "root", "main.tex", {})
    doc = get_document(tmp_path / "work", result["document_hash"])
    assert "Complete scientific table" in doc.visible()
    assert "Complete scientific appendix" in doc.visible()
    assert "Complete bibliography" in doc.visible()
    assert "PRIVATE_SUPPORTER" not in doc.visible()


@pytest.mark.parametrize(
    "definition",
    [
        r"\def\delimited#1,#2{#1 + #2}",
        r"\newcommand\optional[2][]{#1 #2}",
        r"\newenvironment{science}{Important experiment}{End}",
        r"\ifdefined\draft Scientific alternative\else Final alternative\fi",
    ],
)
def test_unsupported_scientific_definitions_and_branches_fail_closed(tmp_path, definition):
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    (bundle / "main.tex").write_text(
        definition + "\n" + r"\title{Complex study}\begin{document}Science\end{document}"
    )
    with pytest.raises(ValueError, match="Unsupported"):
        ingest(tmp_path / "work", bundle, "complex", "main.tex", {})
    assert not (tmp_path / "work/papers/complex/manifest.json").exists()


def test_complex_local_typesetting_style_is_archived_and_coverage_remains_unverified(tmp_path):
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    (bundle / "main.tex").write_text(r"""\documentclass{article}
\usepackage{conference}
\title{Style study}
\begin{document}
Scientific body is preserved.
\end{document}""")
    (bundle / "conference.sty").write_text(
        r"\newenvironment{conferenceheader}{Formatting only}{End formatting}"
    )
    result = ingest(tmp_path / "work", bundle, "style", "main.tex", {})
    doc = get_document(tmp_path / "work", result["document_hash"])
    assert "Scientific body is preserved." in doc.visible()
    coverage = read_json(
        tmp_path / "work" / "normalized" / result["document_hash"] / "input_coverage.json"
    )
    assert coverage["uninterpreted_style_files"] == ["conference.sty"]
    assert coverage["full_text_extracted"] is False
    assert coverage["coverage_status"] == "manual_review_required"


def test_standard_bibliography_doi_formatting_conditional_keeps_reference_text(tmp_path):
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    (bundle / "main.tex").write_text(
        r"\title{Citations}\begin{document}Science\bibliography{refs}\end{document}"
    )
    (bundle / "main.bbl").write_text(r"""\begin{thebibliography}{1}
\expandafter\ifx\csname urlstyle\endcsname\relax
  \providecommand{\doi}[1]{doi: #1}\else
  \providecommand{\doi}{doi: \begingroup \urlstyle{rm}\Url}\fi
\bibitem{citation} Scientific reference \doi{10.1000/example}.
\end{thebibliography}""")
    result = ingest(tmp_path / "work", bundle, "citations", "main.tex", {})
    doc = get_document(tmp_path / "work", result["document_hash"])
    reference = next(b for b in doc.blocks if "Scientific reference" in b.text)
    assert "doi: 10.1000/example" in reference.text
    assert (reference.source, reference.line_start) == ("main.bbl", 5)
    coverage = read_json(
        tmp_path / "work" / "normalized" / result["document_hash"] / "input_coverage.json"
    )
    assert any("DOI formatting" in warning for warning in coverage["warnings"])


def test_mathematical_iff_is_preserved_as_scientific_text(tmp_path):
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    (bundle / "main.tex").write_text(
        r"\title{Equivalence}\begin{document}$p \iff q$ is the result.\end{document}"
    )
    result = ingest(tmp_path / "work", bundle, "equivalence", "main.tex", {})
    doc = get_document(tmp_path / "work", result["document_hash"])
    assert r"$p \iff q$ is the result." in doc.visible()
