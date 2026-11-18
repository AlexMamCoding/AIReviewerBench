"""Load only upstream's parser function, without importing its LLM clients."""

import ast
import contextlib
import io
from pathlib import Path

from .common import Rejected, file_hash


def scientist_text(pdf, root):
    source = Path(root).resolve() / "ai_scientist/perform_review.py"
    if not source.is_file():
        raise Rejected("PARSER_NOT_CONFIGURED", "AI-Scientist perform_review.py not found")
    try:
        parsed = ast.parse(source.read_text())
        functions = [
            node
            for node in parsed.body
            if isinstance(node, ast.FunctionDef) and node.name == "load_paper"
        ]
        if len(functions) != 1 or functions[0].decorator_list:
            raise Rejected(
                "PARSER_SOURCE_CHANGED", "Expected one undecorated upstream load_paper function"
            )
        capture = io.StringIO()
        with contextlib.redirect_stdout(capture):
            import pymupdf
            import pymupdf4llm
            from pypdf import PdfReader

            namespace = {"pymupdf": pymupdf, "pymupdf4llm": pymupdf4llm, "PdfReader": PdfReader}
            # Exact upstream function AST; no change to its fallback logic.
            # The supplied root is trusted infrastructure, never manuscript code.
            code = compile(ast.Module(body=functions, type_ignores=[]), str(source), "exec")
            exec(code, namespace)
            text = namespace["load_paper"](str(pdf), num_pages=None)
        return text, {
            "source": str(source),
            "source_sha256": file_hash(source),
            "method": "exact_upstream_function_ast_without_llm_module_import",
            "diagnostics": capture.getvalue(),
        }
    except ImportError as exc:
        raise Rejected("PARSER_DEPENDENCY_MISSING", str(exc)) from exc
