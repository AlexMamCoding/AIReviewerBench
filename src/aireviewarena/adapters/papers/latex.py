import re
from pathlib import PurePosixPath

from aireviewarena.adapters.storage.filesystem import digest
from aireviewarena.domain.models import Block, Document

INCLUDE = re.compile(r"\\(input|include|bibliography)\s*\{([^}]+)\}")
MACRO = re.compile(
    r"\\(?:newcommand|renewcommand|providecommand)\*?\s*\{?(\\[A-Za-z]+)\}?\s*(?:\[(\d)\])?\s*\{"
)
SIMPLE_DEF = re.compile(r"\\def\s*(\\(?:[A-Za-z]+|[^A-Za-z\s]))\s*((?:#\d\s*)*)\{")
MATH_OPERATOR = re.compile(r"\\DeclareMathOperator(\*?)\s*\{(\\[A-Za-z]+)\}\s*\{")
DOI_FORMAT = re.compile(
    r"\\expandafter\\ifx\\csname\s+urlstyle\\endcsname\\relax\s*"
    r"(?P<fallback>\\providecommand\{\\doi\}\[1\]\{doi:\s*#1\})\\else\s*"
    r"\\providecommand\{\\doi\}\{doi:\s*\\begingroup\s+\\urlstyle\{rm\}\\Url\}\\fi"
)
NUMERIC_ID = re.compile(
    r"(?:arXiv\s*:\s*\d{4}\.\d{4,5}(?:v\d+)?|https?://(?:arxiv\.org|openreview\.net)/[^\s{}]+)",
    re.I,
)


def braced(text, start):
    if start >= len(text) or text[start] != "{":
        raise ValueError("Expected TeX brace")
    depth = 1
    for index in range(start + 1, len(text)):
        if text[index] in "{}" and text[index - 1] != "\\":
            depth += 1 if text[index] == "{" else -1
        if depth == 0:
            return text[start + 1 : index], index + 1
    raise ValueError("Unbalanced TeX braces")


def strip_comments(text):
    return re.sub(r"(?<!\\)%[^\n]*", "", text)


def _blank(text):
    return "".join("\n" if char == "\n" else " " for char in text)


def remove_command(text, command):
    pattern = re.compile(r"\\" + command + r"\s*\{")
    while match := pattern.search(text):
        _, end = braced(text, match.end() - 1)
        text = text[: match.start()] + _blank(text[match.start() : end]) + text[end:]
    return text


class LatexParser:
    def __init__(self, sources: dict[str, str]):
        self.sources = {key: strip_comments(value) for key, value in sources.items()}
        self.seen: set[str] = set()
        self.macros: dict[str, tuple[int, str]] = {}
        self.warnings: list[str] = []
        self.blocks: list[Block] = []
        self.macro_sources: set[str] = set()
        self.uninterpreted_style_files: set[str] = set()
        self.root = PurePosixPath(".")
        self.bibliography = ""

    def parse(self, main: str):
        if main not in self.sources:
            raise ValueError(f"Main TeX not found: {main}")
        self.root = PurePosixPath(main).parent
        self.bibliography = str(PurePosixPath(main).with_suffix(".bbl"))
        raw = self.sources[main]
        title_match = re.search(r"\\title\s*\{", raw)
        if title_match is None:
            raise ValueError("Explicit manuscript title required")
        title, _ = braced(raw, title_match.end() - 1)
        self._visit(main, ())
        if not self.blocks:
            raise ValueError("No visible manuscript content")
        title = NUMERIC_ID.sub("[identifier removed]", self._expand(title))
        title_line = raw[: title_match.start()].count("\n") + 1
        self.blocks.insert(0, Block("b-title", title, main, title_line, title_line, "title"))
        return Document(title, tuple(self.blocks), "latex-conservative-v2")

    def _visit(self, path, stack):
        if path in stack:
            raise ValueError(f"Cyclic TeX include: {path}")
        if path in self.seen:
            raise ValueError(f"Repeated TeX include requires manual resolution: {path}")
        if path not in self.sources:
            raise ValueError(f"Missing TeX/bibliography file: {path}")
        self.seen.add(path)
        try:
            source = self.sources[path]
            if path.endswith(".bbl"):
                source = self._bibliography_format(source)
            text = self._prepare(source)
        except ValueError as error:
            raise ValueError(f"{path}: {error}") from error
        if "\\begin{document}" in text:
            preamble, body = text.split("\\begin{document}", 1)
            self._preamble(path, preamble, (*stack, path))
            text = _blank(preamble + "\\begin{document}") + body
        self._lines(path, text, (*stack, path))

    def _prepare(self, text):
        text = re.sub(
            r"\\begin\{(comment|acknowledgements|acknowledgments)\}.*?\\end\{\1\}",
            lambda match: _blank(match[0]),
            text,
            flags=re.S,
        )
        if re.search(r"\\(?:write18|immediate|openout|read|catcode|iffalse)\b", text):
            raise ValueError("Unsupported executable/hidden TeX construct")
        if re.search(r"\\(?:(?!iff\b)if[A-Za-z]*|else|fi|newif)\b", text):
            raise ValueError("Unsupported conditional TeX construct requires manual conversion")
        if re.search(r"\\(?:textcolor|color)\s*\{white\}", text):
            raise ValueError("Hidden text requires manual resolution")
        text = self._definitions(text)
        for command in ("author", "affiliation", "institute", "thanks", "iclrfinalcopy"):
            text = remove_command(text, command)
        return NUMERIC_ID.sub("[identifier removed]", text)

    def _bibliography_format(self, text):
        def preserve_fallback(match):
            start = match.start("fallback") - match.start()
            end = match.end("fallback") - match.start()
            blank = _blank(match[0])
            return blank[:start] + match["fallback"] + blank[end:]

        result, count = DOI_FORMAT.subn(preserve_fallback, text)
        if count:
            self.warnings.append("Standard bibliography DOI formatting normalized to plain text")
        return result

    def _preamble(self, path, text, stack):
        for match in INCLUDE.finditer(text):
            self._macro_file(self._resolve(path, match[2], ".tex"), stack)
        for match in re.finditer(r"\\(?:usepackage|documentclass)(?:\[[^\]]*\])?\{([^}]+)\}", text):
            suffix = ".cls" if match[0].startswith("\\documentclass") else ".sty"
            for name in match[1].split(","):
                candidate = self._resolve(path, name.strip(), suffix)
                if candidate in self.sources:
                    self._macro_file(candidate, stack)

    def _macro_file(self, path, stack):
        if path in stack or path not in self.sources:
            raise ValueError(f"Cyclic/missing macro file: {path}")
        if path in self.macro_sources:
            return
        previous = self.macros.copy()
        try:
            text = self._prepare(self.sources[path])
        except ValueError as error:
            if PurePosixPath(path).suffix not in {".sty", ".cls"}:
                raise ValueError(f"{path}: {error}") from error
            self.macros = previous
            self.uninterpreted_style_files.add(path)
            self.warnings.append(f"Style archived without interpretation: {path}: {error}")
            return
        self.macro_sources.add(path)
        self._preamble(path, text, (*stack, path))

    def _definitions(self, text):
        while match := MACRO.search(text):
            body, end = braced(text, match.end() - 1)
            if not (match[0].startswith("\\providecommand") and match[1] in self.macros):
                self.macros[match[1]] = (int(match[2] or 0), body)
            text = text[: match.start()] + _blank(text[match.start() : end]) + text[end:]
        while match := SIMPLE_DEF.search(text):
            body, end = braced(text, match.end() - 1)
            arguments = re.findall(r"#(\d)", match[2])
            if arguments != [str(i) for i in range(1, len(arguments) + 1)]:
                raise ValueError("Unsupported nonsequential TeX macro parameters")
            self.macros[match[1]] = (len(arguments), body)
            text = text[: match.start()] + _blank(text[match.start() : end]) + text[end:]
        while match := MATH_OPERATOR.search(text):
            body, end = braced(text, match.end() - 1)
            self.macros[match[2]] = (0, "\\operatorname" + match[1] + "{" + body + "}")
            text = text[: match.start()] + _blank(text[match.start() : end]) + text[end:]
        if re.search(
            r"\\(?:def|gdef|edef|xdef|newenvironment|renewenvironment|newcommand|renewcommand|providecommand)\b",
            text,
        ):
            raise ValueError("Unsupported TeX definition requires manual conversion")
        return text

    def _lines(self, path, text, stack):
        acknowledgements = False
        for number, line in enumerate(text.splitlines(), 1):
            if re.search(r"\\(?:section|subsection)\*?\s*\{", line):
                acknowledgements = bool(re.search(r"acknowledg|致谢", line, re.I))
            if re.search(r"\\(?:bibliography|appendix)\b|\\begin\{thebibliography\}", line):
                acknowledgements = False
            if "\\end{document}" in line:
                self._line(path, number, line.split("\\end{document}", 1)[0], stack)
                break
            if acknowledgements:
                continue
            self._line(path, number, line, stack)

    def _line(self, path, number, line, stack):
        offset = 0
        for match in INCLUDE.finditer(line):
            self._block(path, number, line[offset : match.start()], offset)
            suffix = ".bib" if match[1] == "bibliography" else ".tex"
            for target in match[2].split(","):
                self._visit(self._resolve(path, self._expand(target.strip()), suffix), stack)
            offset = match.end()
        self._block(path, number, line[offset:], offset)

    def _resolve(self, parent, target, suffix):
        if ".." in PurePosixPath(target).parts or PurePosixPath(target).is_absolute():
            raise ValueError(f"Path escape rejected: {target}")
        name = str(self.root / target)
        if not PurePosixPath(name).suffix:
            name += suffix
        if suffix == ".bib" and self.bibliography in self.sources:
            return self.bibliography
        return name

    def _block(self, path, number, text, offset):
        text = self._expand(text).strip()
        if not text or re.fullmatch(r"\\(?:maketitle|appendix|end\{document\})", text):
            return
        if re.match(r"\\(?:documentclass|usepackage|bibliographystyle|pagestyle)\b", text):
            return
        key = "b-" + digest([path, number, offset])[:12]
        kind = "table_row" if "&" in text else "paragraph"
        self.blocks.append(Block(key, text, path, number, number, kind))

    def _expand(self, text):
        for _ in range(12):
            before = text
            for name, (arguments, body) in self.macros.items():
                text = self._expand_macro(text, name, arguments, body)
            if before == text:
                return text
        raise ValueError("Recursive/excessively nested TeX macro")

    def _expand_macro(self, text, name, arguments, body):
        pattern = re.compile(re.escape(name) + r"(?![A-Za-z])")
        cursor = 0
        while match := pattern.search(text, cursor):
            end = match.end()
            replacement = body
            for argument in range(1, arguments + 1):
                while end < len(text) and text[end].isspace():
                    end += 1
                value, end = braced(text, end)
                replacement = replacement.replace(f"#{argument}", value)
            text = text[: match.start()] + replacement + text[end:]
            cursor = match.start() + len(replacement)
        return text
