import argparse
import re
import subprocess
import sys
from collections import Counter
from dataclasses import dataclass
from functools import cache
from pathlib import PurePosixPath

import syntax_tools  # noqa: F401 - finds the parsers below
from tree_sitter import Query, QueryCursor
from tree_sitter_language_pack import get_language, get_parser

LANGUAGES = {
    ".py": "python",
    ".pyi": "python",
    ".rs": "rust",
    ".ts": "typescript",
    ".mts": "typescript",
    ".cts": "typescript",
    ".tsx": "tsx",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".css": "css",
    ".sh": "bash",
    ".bash": "bash",
    ".env.example": "bash",
    ".html": "html",
    ".xml": "xml",
    ".svg": "xml",
    ".sql": "sql",
    ".toml": "toml",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".hcl": "hcl",
    ".ini": "ini",
    ".json": "json",
    ".jsonc": "json",
    "Dockerfile": "dockerfile",
    ".gitignore": "gitignore",
    ".dockerignore": "gitignore",
    ".gitattributes": "gitignore",
    ".conf": "hash-lines",
    ".py.mako": "hash-lines",
}
JS = {"typescript", "javascript", "tsx"}
DIRECTIVE = re.compile(
    r"(?:noqa\b|(?:type|pyright|mypy|ruff|isort|fmt|pragma|pylint|coverage|bandit)\s*:"
    r"|nosec\b|coding[:=]|-\*- coding[:=]|shellcheck\s|syntax=|escape=|check="
    r"|(?:oxlint|eslint|stylelint|prettier|oxfmt|biome|yamllint|hadolint|actionlint)[- :]"
    r"|(?:istanbul|c8|v8) ignore\b|@(?:ts-|vitest-|vite-|jsx|flow\b|refresh\b)"
    r"|[/:]?\s*<(?:reference|amd-|amd-module)|[#@] *(?:__PURE__|__NO_SIDE_EFFECTS__|sourceMappingURL=|sourceURL=))"
)
LICENSE = re.compile(
    r"(?im)^\s*\**\s*(?:@license\b|@preserve\b|SPDX-|copyright\b|licensed under\b)"
)
PINNED_ACTION = re.compile(rb"\s*(?:- )?uses: [^@\s]+@[0-9a-f]{40} # v\d+\.\d+\.\d+")
TEST = re.compile(r"frontend/(?:src|packages|tests)/.*\.(?:test|spec)\.tsx?$")


@dataclass(frozen=True)
class Comment:
    start: int
    end: int
    text: str
    protected: str | None = None


def language(path):
    name = PurePosixPath(path)
    return (
        LANGUAGES.get(name.name)
        or LANGUAGES.get("".join(name.suffixes))
        or LANGUAGES.get(name.suffix)
    )


def excluded(path):
    name = PurePosixPath(path)
    if path.startswith("backend/alembic/versions/"):
        return "migration"
    if {"vendor", "vendored", "third_party", "node_modules"} & set(name.parts):
        return "vendor"
    if (
        name.name in {"pnpm-lock.yaml", "Cargo.lock", "uv.lock"}
        or ".generated." in name.name
        or ("generated" in name.parts and "__tests__" not in name.parts)
        or (path.startswith("backend/tests/fixtures/dbos-") and name.suffix == ".sql")
    ):
        return "generated"
    return None


@cache
def grammar(lang):
    kinds = {
        "rust": ["line_comment", "block_comment", "shebang"],
        "xml": ["Comment"],
        "sql": ["comment", "marginalia"],
        "html": ["comment", "raw_text"],
        "yaml": ["comment", "block_scalar"],
        "bash": ["comment", "heredoc_body"],
    }.get(lang, ["comment"])
    if lang in JS:
        kinds += ["hash_bang_line", "html_comment"]
    query = " ".join(f"({kind}) @item" for kind in kinds)
    return get_parser(lang), Query(get_language(lang), query)


def protection(lang, node, text):
    if (
        node.start_byte == 0
        and text.startswith("#!")
        and lang in JS | {"python", "bash", "rust"}
    ):
        return "shebang"
    body = re.sub(r"^(?:/\*+|//|#|--|;|<!--)\s*", "", text)
    if LICENSE.search(body.lstrip("! ")) or (
        lang in JS | {"css"} and text.startswith("/*!")
    ):
        return "license"
    if DIRECTIVE.match(body) or (
        lang in JS and text.startswith(("/* global ", "/* globals "))
    ):
        return "directive"
    if lang == "rust" and node.child_by_field_name("doc"):
        return "api"
    if lang in {"typescript", "tsx"} and re.match(r"SAFETY\s*:\s*\S", body):
        return "safety"
    if lang in JS and text.startswith("/**") and not text.startswith("/***"):
        if re.search(
            r"@(type|typedef|satisfies|import|overload|template|param|returns?)\b", text
        ):
            return "directive"
        if re.search(r"@(module|file|fileoverview|packageDocumentation)\b", text):
            return "api"
        target = node.next_named_sibling
        if target and target.type == "export_statement":
            return "api"
    return None


def extract(path, source, lang, offset=0, errors=None):
    if lang == "hash-lines":
        for match in re.finditer(rb"(?m)^[ \t]*(#[^\n]*)", source):
            yield Comment(match.start(1), match.end(1), match[1].decode())
        return
    parser, query = grammar(lang)
    root = parser.parse(source).root_node
    if errors is not None and root.has_error:
        errors.add(lang)
    nodes = QueryCursor(query).captures(root).get("item", [])
    header = bool(TEST.fullmatch(path))
    continuation = None
    next_line = 0
    for node in sorted(nodes, key=lambda n: n.start_byte):
        start = offset + node.start_byte
        if node.type == "block_scalar":
            pair = node.parent.parent
            if (
                path.startswith(".github/workflows/")
                and node.text.startswith(b"|")
                and pair
                and pair.type == "block_mapping_pair"
                and (key := pair.child_by_field_name("key"))
                and key.text == b"run"
            ):
                marker, _, script = node.text.partition(b"\n")
                yield from extract(
                    path, script, "bash", start + len(marker) + 1, errors
                )
            continue
        if node.type == "heredoc_body":
            command = node.parent.prev_named_sibling
            if command and re.match(
                rb'(?:(?:\w+=\S+|uv run)\s+)*(?:python3?|"\$python")\s+-(?:\s|$)',
                source[command.start_byte : node.parent.start_byte],
            ):
                yield from extract(path, node.text, "python", start, errors)
            continue
        if node.type == "raw_text":
            embedded = "css" if node.parent.type == "style_element" else "javascript"
            yield from extract(path, node.text, embedded, start, errors)
            continue
        raw = node.text.rstrip(b"\r\n")
        text = raw.decode()
        reason = protection(lang, node, text)
        line = source[node.start_byte - node.start_point.column : node.start_byte] + raw
        if lang == "yaml" and PINNED_ACTION.fullmatch(line):
            reason = "directive"
        if (
            header
            and node.start_point.row == 0
            and not source[: node.start_byte].strip()
        ):
            reason = reason or "test-header"
        if (
            node.start_point.row == next_line
            and continuation
            and text.startswith(continuation[0])
            and not source[
                node.start_byte - node.start_point.column : node.start_byte
            ].strip()
        ):
            reason = reason or continuation[1]
        continuation = None
        if reason in {"test-header", "license", "safety"} and text.startswith(
            ("//", "#", "--")
        ):
            continuation = ("#" if text.startswith("#") else text[:2], reason)
            next_line = node.start_point.row + 1
        yield Comment(start, start + len(raw), text, reason)


def prose(path, source):
    lang = language(path)
    if lang and not excluded(path):
        for item in extract(path, source, lang):
            if not item.protected:
                yield item


def identity(item):
    return tuple(line.strip() for line in item.text.split("\n"))


def git(*args):
    return subprocess.check_output(["git", *args])


def tree(ref):
    return (
        git("rev-parse", "--verify", "--end-of-options", ref + "^{tree}")
        .strip()
        .decode()
    )


def check(base, head):
    changes = git(
        "diff",
        "--raw",
        "--no-abbrev",
        "-z",
        "-M",
        "--diff-filter=AMRT",
        tree(base),
        tree(head),
        "--",
    )
    fields = iter(changes.split(b"\0")[:-1])
    failures = 0
    for entry in fields:
        old_mode, mode, old_id, new_id, status = entry.split()
        old_path = next(fields).decode()
        path = next(fields).decode() if status.startswith(b"R") else old_path
        if not mode.startswith(b"100") or excluded(path) or not language(path):
            continue
        previous = Counter()
        if old_mode.startswith(b":100"):
            old = git("cat-file", "blob", old_id)
            previous.update(identity(item) for item in prose(old_path, old))
        source = git("cat-file", "blob", new_id)
        for item in prose(path, source):
            key = identity(item)
            if previous[key]:
                previous[key] -= 1
            else:
                failures += 1
                line = source.count(b"\n", 0, item.start) + 1
                print(f"{path}:{line}: new comment")
    return int(bool(failures))


def inventory(head, path):
    entries = git("ls-tree", "-r", "-z", tree(head), "--", path)
    if not entries:
        print(f"No tracked files match {path}", file=sys.stderr)
        return 2
    for entry in entries.split(b"\0")[:-1]:
        metadata, raw_path = entry.split(b"\t", 1)
        mode, _, oid = metadata.split()
        name = raw_path.decode()
        if not mode.startswith(b"100") or excluded(name) or not language(name):
            continue
        source = git("cat-file", "blob", oid)
        for item in prose(name, source):
            line = source.count(b"\n", 0, item.start) + 1
            print(f"{name}:{line}: {item.text}")
    return 0


if __name__ == "__main__":
    cli = argparse.ArgumentParser(
        description="Reject new prose comments between Git trees."
    )
    action = cli.add_mutually_exclusive_group(required=True)
    action.add_argument("--base", help="Reject additions relative to this Git tree")
    action.add_argument(
        "--list", metavar="PATH", help="List candidates under a tracked path"
    )
    cli.add_argument("--head", default="HEAD")
    args = cli.parse_args()
    try:
        if args.list is not None:
            sys.exit(inventory(args.head, args.list))
        sys.exit(check(args.base, args.head))
    except subprocess.CalledProcessError:
        sys.exit(2)
