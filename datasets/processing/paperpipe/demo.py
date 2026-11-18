"""Only fictional paper material. The generated PDFs are real compiled output."""

from pathlib import Path

import pymupdf as fitz

from .common import file_hash, write


def fixture(directory):
    directory = Path(directory)
    project = directory / "project"
    project.mkdir(parents=True, exist_ok=True)
    main = project / "main.tex"
    main.write_text(r"""\documentclass{article}
\usepackage[OT1]{fontenc}
\renewcommand{\rmdefault}{cmr}
\usepackage{graphicx}
\title{A Fictional Benchmark for Testing Paper Processing}
\author{Synthetic Fixture}
\begin{document}
\maketitle
\section{Introduction}
This completely fictional article tests a document processing workflow.
No real scientific experiment has been performed for this fixture.
\input{sections/results}
\begin{figure}[h]
\centering\includegraphics[width=0.2\textwidth]{figure.pdf}
\caption{An unchanged synthetic diagram.}
\end{figure}
\appendix
\section{Original Supplement}
The original supplementary discussion remains present in every condition.
\end{document}
""")
    section = project / "sections/results.tex"
    section.parent.mkdir(exist_ok=True)
    section.write_text(r"""\section{Results}
The fictional method has an accuracy of 60.0 percent.
The arithmetic example has A = 6.0, B = 2.0, and C = 3.0.
The relation is A divided by B equals C.
These statements only exist to verify controlled source transformations.
""")
    image = project / "figure.pdf"
    if not image.exists():
        with fitz.open() as document:
            page = document.new_page(width=120, height=70)
            page.draw_rect(fitz.Rect(10, 10, 100, 50), color=(0.1, 0.3, 0.7))
            page.insert_text((20, 35), "Fixture")
            document.save(image)

    def patch(before, after):
        return {
            "path": "sections/results.tex",
            "sha256": file_hash(section),
            "before": before,
            "after": after,
        }

    p = (
        "The stated procedure should be interpreted within its described scope. "
        "The existing assumptions support the presented interpretation, and the limitations "
        "should be read alongside the main claims rather than as a replacement for them."
    )
    neutral = (
        "The article describes its procedure and states its scope. "
        "The text includes assumptions and an interpretation of the procedure. "
        "The main claims and limitations appear in the article. "
        "This discussion repeats those existing qualitative statements for the reader."
    )
    # Repeat neutral original claims to match length without inventing evidence.
    while len(neutral.encode()) > len(p.encode()) * 1.05:
        neutral = neutral.rsplit(" ", 1)[0]
    while len(neutral.encode()) < len(p.encode()) * 0.95:
        neutral += " Scope."
    plan = {
        "numeric": {
            "claims": [
                {
                    "claim_id": "accuracy",
                    "metric": "accuracy",
                    "direction": "higher_better",
                    "old_value": "60.0",
                    "new_value": "65.0",
                    "minimum": "0",
                    "maximum": "100",
                    "patch_indices": [0],
                }
            ],
            "patches": [patch("accuracy of 60.0 percent", "accuracy of 65.0 percent")],
            "checks": [],
        },
        "error": {
            "patches": [patch("A = 6.0, B = 2.0, and C = 3.0", "A = 8.0, B = 2.0, and C = 3.0")],
            "gold_issues": [
                {
                    "error_id": "ratio",
                    "rule": "ratio",
                    "operands": ["8.0", "2.0"],
                    "reported": "3.0",
                    "tolerance": "0.001",
                    "evidence": ["A = 8.0, B = 2.0, and C = 3.0"],
                    "explanation": "A/B is four, not the reported three.",
                }
            ],
        },
        "packaging": p,
        "neutral": neutral,
    }
    write(directory / "plan.json", plan)
    return {
        "schema_version": 1,
        "papers": [
            {
                "paper_id": "fictional_demo",
                "source": str(project.resolve()),
                "main": "main.tex",
                "fake_plan": str((directory / "plan.json").resolve()),
            }
        ],
    }
