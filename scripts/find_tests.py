"""Rank reading candidates in test source without importing or running tests."""

import re
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from math import log
from pathlib import Path

_PYTHON = re.compile(
    r"(?m)^(?:class +(?P<group>\w+)\b|(?P<indent>[ \t]*)(?:async +)?def +(?P<test>test_\w+)\()"
)
_WEB = re.compile(r"""(?m)^[ \t]*(?:it|test)\(\s*(["'])([^\r\n]+?)\1\s*,""")
_TREES = (
    "backend/tests",
    "backend/packages/printstash-core/tests",
    "browser-extension/tests",
    "frontend/src",
    "frontend/packages/ui/src",
    "frontend/packages/domain/src",
    "frontend/tests",
)


def _terms(text: str) -> set[str]:
    result = set()
    separated = re.sub("([a-z])([A-Z])", r"\1 \2", text)
    for word in re.findall("[a-z0-9]+", separated.lower()):
        if word in {"the", "and", "for", "from", "with", "test", "tests"}:
            continue
        if len(word) > 4 and word.endswith("s") and not word.endswith("ss"):
            word = word[:-1]
        if len(word) > 5 and word.endswith("ing"):
            word = word[:-3]
        elif len(word) > 5 and word.endswith("ed"):
            word = word[:-2]
        elif len(word) > 4 and word.endswith("e"):
            word = word[:-1]
        if len(word) >= 3:
            result.add(word)
    return result


@dataclass(frozen=True)
class Candidate:
    path: str
    line: int
    title: str
    group: str | None


def _declarations(
    root: Path, query: set[str]
) -> Iterator[tuple[Candidate, set[str], set[str]]]:
    for tree in _TREES:
        folder = root / tree
        if folder.resolve() != folder:
            continue
        for file in folder.rglob("*"):
            if file.name.startswith("test_") and file.suffix == ".py":
                pattern = _PYTHON
            elif file.name.endswith((".test.ts", ".test.tsx", ".spec.ts", ".e2e.ts")):
                pattern = _WEB
            else:
                continue
            if file.is_symlink() or not file.is_file():
                continue
            path = file.relative_to(root).as_posix()
            file_terms = query & _terms(path.removeprefix(tree))
            scope = file_terms
            group = None
            text = file.read_text(encoding="utf-8")
            for match in pattern.finditer(text):
                if pattern == _PYTHON:
                    if match["group"]:
                        group = match["group"]
                        scope = file_terms | (query & _terms(group))
                        continue
                    if not match["indent"]:
                        group = None
                        scope = file_terms
                    title = match["test"]
                else:
                    title = match[2]
                terms = query & _terms(title)
                if terms and len(terms | scope) >= 2:
                    line = text.count("\n", 0, match.start()) + 1
                    yield Candidate(path, line, title, group), terms, scope


def ranked_tests(root: Path, query: str) -> list[Candidate]:
    terms = _terms(query)
    if len(terms) < 2:
        return []
    matches = list(_declarations(root, terms))
    frequency = Counter(word for _, title, scope in matches for word in title | scope)
    weight = {word: 1 + log(len(matches) / count) for word, count in frequency.items()}

    def order(match: tuple[Candidate, set[str], set[str]]) -> tuple:
        candidate, title, scope = match
        score = sum(
            weight[word] * (2 if word in title else 1) for word in sorted(title | scope)
        )
        return (
            -len(title | scope),
            -score,
            len(candidate.title),
            candidate.path,
            candidate.line,
        )

    return [candidate for candidate, _, _ in sorted(matches, key=order)]
