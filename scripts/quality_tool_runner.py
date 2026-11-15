"""Run pinned tools with bundled grammars on glibc 2.28.

Upstream calls language_pack.download(), introduced in 1.x whose Linux wheels
require glibc 2.34. Version 0.11 bundles grammars; get_language() verifies their
presence. This adapts acquisition only, never analysis or mutation rules.
"""

import runpy
import sys

import tree_sitter_language_pack


def ensure_bundled(languages):
    for language in languages:
        tree_sitter_language_pack.get_language(language)


def main():
    if not hasattr(tree_sitter_language_pack, "download"):
        tree_sitter_language_pack.download = ensure_bundled
    tool = sys.argv.pop(1)
    runpy.run_module(tool, run_name="__main__")


if __name__ == "__main__":
    main()
