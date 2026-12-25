"""Rank reading candidates in test source without importing or running tests."""

import ast
import os
import re
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from functools import lru_cache
from itertools import groupby
from math import log
from pathlib import Path

CANDIDATE_ERRORS = (OSError, ValueError)
_PYTHON = re.compile(
    r"(?m)^(?:class +(?P<group>\w+)\b|(?P<indent>[ \t]*)(?:async +)?def +(?P<test>test_\w+)\()"
)
_STRING = r""""(?:\\.|[^"\\\r\n])*"|'(?:\\.|[^'\\\r\n])*'"""
_TABLE_TOKEN = rf"""{_STRING}|//[^\r\n]*|/\*[\s\S]*?\*/|(?!\.\.\.)[^"'`()/]"""
_TABLE = rf"""\.each\(\s*\[(?!\s*\]\s*\))(?:{_TABLE_TOKEN})*\]\s*\)\s*"""
WEB_DECLARATION = re.compile(
    rf"(?m)^[ \t]*(?:(?P<suite>(?:test\.)?describe|suite)|(?:it|test)(?:{_TABLE})?)"
    rf"(?P<open>\()\s*(?P<title>{_STRING})\s*,"
)

_TREES = (
    "backend/tests",
    "backend/packages/printstash-core/tests",
    "browser-extension/tests",
    "frontend/src",
    "frontend/packages/ui/src",
    "frontend/packages/domain/src",
    "frontend/tests",
)


def web_cases(text: str) -> dict[str, list[int]]:
    cases: dict[str, list[int]] = {}
    for match in WEB_DECLARATION.finditer(text):
        if not match["suite"]:
            cases.setdefault(match["title"][1:-1], []).append(match.start("open"))
    return cases


_FILLER = frozenset(
    [
        "the",
        "and",
        "for",
        "from",
        "with",
        "test",
        "tests",
        "how",
        "what",
        "which",
        "where",
        "when",
        "does",
        "should",
        "can",
        "will",
        "are",
    ]
)


@lru_cache(maxsize=16384)
def _stem(word: str) -> str:
    """Use the same English inflections and repository terms on both sides."""
    if len(word) > 4 and word.endswith(("ies", "ied")):
        return word[:-3] + "y"
    if word.endswith(("sses", "shes", "ches", "xes", "zzes", "statuses")):
        word = word[:-2]
    elif len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
        word = word[:-1]
    if word == "artifact":
        word = "file"
    if len(word) > 5 and word.endswith("ing"):
        word = word[:-3]
    elif len(word) > 4 and word.endswith("ed"):
        word = word[:-2]
    else:
        return word[:-1] if len(word) > 3 and word.endswith("e") else word
    if len(word) > 3 and word.endswith(("pp", "tt", "nn", "gg", "dd", "mm", "bb")):
        word = word[:-1]
    return word


def _terms(text: str) -> set[str]:
    text = re.sub(r"(?i)(?<![a-z0-9])g[-_ ]?code", "gcode", text)
    separated = re.sub("([a-z])([A-Z])", r"\1 \2", text)
    return {
        _stem(word)
        for word in re.findall("[a-z0-9]+", separated.lower())
        if len(word) >= 3 and word not in _FILLER
    }


def _possible_match(text: str, terms: set[str], path_terms: set[str]) -> bool:
    """Skip a file only if even its raw text cannot supply two distinct terms.

    Stemming preserves a substring except for -ies/-ied, Artifact and G-code.
    """
    needed = 2 - len(path_terms)
    if needed <= 0:
        return True
    lower = text.lower()
    for term in terms - path_terms:
        if (
            term.removesuffix("y") in lower
            or term == _stem("artifact")
            and "artifact" in lower
            or term.startswith("gcod")
            and "cod" in lower
        ):
            needed -= 1
            if not needed:
                return True
    return False


@dataclass(frozen=True)
class Candidate:
    path: str
    line: int
    title: str
    group: str | None
    evidence: frozenset[str] = frozenset()

    def matches_python(self, function: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
        if not self.evidence:
            return True
        checks = (
            ast.unparse(node.test)
            for node in ast.walk(function)
            if isinstance(node, ast.Assert)
        )
        return self.evidence <= _terms(" ".join(checks))

    def matches_web(self, active: str, position: int) -> bool:
        if not self.evidence:
            return True
        line = active.count("\n", 0, position)
        checks = _assertions(active.split("\n"), line)
        return self.evidence <= _terms(" ".join(checks))


def _assertions(lines: list[str], start: int) -> Iterator[str]:
    """Collect single-line assertions up to the end of this indented case."""
    line = lines[start]
    indent = len(line) - len(line.lstrip())
    for i in range(start + 1, len(lines)):
        line = lines[i]
        content = line.lstrip()
        if not content:
            continue
        if len(line) - len(content) == indent and content.startswith(("):", ") ->")):
            continue
        if len(line) - len(content) <= indent:
            break
        if content.startswith(("assert ", "expect(", "await expect(")):
            yield content


_Match = tuple[Candidate, set[str], set[str]]


def _rank(matches: list[_Match]) -> list[Candidate]:
    frequency = Counter(word for _, title, scope in matches for word in title | scope)
    weight = {word: 1 + log(len(matches) / count) for word, count in frequency.items()}

    def overlap(match: _Match) -> int:
        return len(match[1] | match[2])

    def order(match: _Match) -> tuple:
        candidate, title, scope = match
        score = sum(
            weight[word] * (2 if word in title else 1) for word in sorted(title | scope)
        )
        return (
            -overlap(match),
            -score,
            len(candidate.title),
            candidate.path,
            candidate.line,
        )

    ranked: list[Candidate] = []
    for _, tied in groupby(sorted(matches, key=order), key=overlap):
        seen: set[frozenset[str]] = set()
        repeated: list[Candidate] = []
        for candidate, title, scope in tied:
            terms = frozenset(title | scope)
            if terms in seen:
                repeated.append(candidate)
            else:
                seen.add(terms)
                ranked.append(candidate)
        ranked.extend(repeated)
    return ranked


def _source_files(folder: Path) -> Iterator[Path]:
    """Do not inspect uploaded files in the test suite's temporary storage."""
    for directory, subdirs, names in os.walk(folder):
        subdirs[:] = [name for name in subdirs if name not in {"_data", "__pycache__"}]
        for name in names:
            yield Path(directory, name)


def ranked_tests(
    root: Path,
    query: str,
    web_test_scopes: Callable[[str], dict[str, str]],
    active_label: Callable[[Candidate], str | None],
) -> Iterator[Candidate]:
    """Count each named match once, using only verified assertions to improve its rank."""
    terms = _terms(query)
    if len(terms) < 2:
        return
    named: list[_Match] = []
    fallback: list[_Match] = []
    for tree in _TREES:
        folder = root / tree
        if folder.resolve() != folder:
            continue
        for file in _source_files(folder):
            if file.name.startswith("test_") and file.suffix == ".py":
                pattern = _PYTHON
            elif file.name.endswith((".test.ts", ".test.tsx", ".spec.ts", ".e2e.ts")):
                pattern = WEB_DECLARATION
            else:
                continue
            if file.is_symlink() or not file.is_file():
                continue
            path = file.relative_to(root).as_posix()
            file_terms = terms & _terms(path.removeprefix(tree))
            scope = file_terms
            group = None
            text = file.read_text(encoding="utf-8")
            if not _possible_match(text, terms, file_terms):
                continue
            suites = {}
            declarations = pattern.finditer(text)
            if pattern == WEB_DECLARATION:
                declarations = list(declarations)
                if any(
                    (terms - file_terms) & _terms(match["title"])
                    for match in declarations
                    if match["suite"]
                ):
                    try:
                        suites = web_test_scopes(path)
                    except CANDIDATE_ERRORS:
                        continue
            lines = text.split("\n")
            line = offset = 0
            for match in declarations:
                if pattern == _PYTHON:
                    if match["group"]:
                        group = match["group"]
                        scope = file_terms | (terms & _terms(group))
                        continue
                    if not match["indent"]:
                        group = None
                        scope = file_terms
                    title = match["test"]
                else:
                    if match["suite"]:
                        continue
                    title = match["title"][1:-1]
                    scope = (
                        file_terms | (terms & _terms(suites[title]))
                        if title in suites
                        else file_terms
                    )
                matched = terms & _terms(title)
                if not matched and not scope:
                    continue
                line += text.count("\n", offset, match.start())
                offset = match.start()
                by_name = bool(matched) and len(matched | scope) >= 2
                extra = terms - scope - matched
                if extra:
                    body = line
                    if pattern == WEB_DECLARATION:
                        body += text.count("\n", offset, match.start("open"))
                    evidence = extra & _terms(" ".join(_assertions(lines, body)))
                    if evidence:
                        case = Candidate(
                            path, line + 1, title, group, frozenset(evidence)
                        )
                        if not by_name:
                            fallback.append((case, matched, scope | evidence))
                            continue
                        if active_label(case) is not None:
                            named.append((case, matched, scope | evidence))
                            continue
                if by_name:
                    named.append(
                        (Candidate(path, line + 1, title, group), matched, scope)
                    )
    yield from _rank(named)
    yield from _rank(
        [match for match in fallback if active_label(match[0]) is not None]
    )
