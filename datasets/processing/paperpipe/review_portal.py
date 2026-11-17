"""Presentation entry point, separate from the frozen processing engine."""

import importlib.util
from pathlib import Path


def render(dataset_directory):
    path = Path(__file__).resolve().parents[1] / "ui/review_pages.py"
    spec = importlib.util.spec_from_file_location("_paperpipe_review_pages", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.render(dataset_directory)
