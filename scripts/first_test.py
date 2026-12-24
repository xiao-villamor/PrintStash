"""Print a scoped test command from an explicit owner/test pair in APP-MAP."""

import argparse
import ast
import re
import shlex
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PAIR = re.compile(
    r"- \*\*(.+?)\*\* — \[(\w+)\]\(([^)]+)\)[^\[]*"
    r"Start with \[([^\]]+)\]\(([^)]+)\)\."
)


def words(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", text.lower()))


def matches_term(term: str, vocabulary: set[str], owner: str, test: str) -> bool:
    if "/" in term or "." in term:
        return any(path == term or path.endswith("/" + term) for path in (owner, test))
    tokens = words(term)
    return bool(tokens) and tokens <= vocabulary


def lookup(query: str) -> tuple[str, str, str, str, str]:
    markdown = (ROOT / "APP-MAP.md").read_text(encoding="utf-8")
    section = markdown.split("### First tests by workflow\n", 1)
    if len(section) != 2:
        raise ValueError("Missing First tests by workflow in APP-MAP.md")
    matches = []
    for line in section[1].splitlines():
        if line.startswith("#"):
            break
        if not (pair := PAIR.fullmatch(line)):
            continue
        action, symbol, owner, name, test = pair.groups()
        vocabulary = words(f"{action} {symbol} {owner} {name}")
        if query and all(
            matches_term(term, vocabulary, owner, test) for term in query.split()
        ):
            matches.append((action, symbol, owner, name, test))
    if not matches:
        raise ValueError("No matching first test in APP-MAP.md")
    if len(matches) > 1:
        raise ValueError("Ambiguous query: " + ", ".join(row[0] for row in matches))
    return matches[0]


def source(path: str) -> str:
    file = ROOT / path
    if (
        not path.startswith(("backend/", "frontend/"))
        or not re.fullmatch(r"[\w./-]+", path)
        or file.resolve() != file
        or not file.is_file()
    ):
        raise ValueError(f"Invalid or missing APP-MAP target: {path}")
    return file.read_text(encoding="utf-8")


def defines(owner: str, symbol: str) -> bool:
    text = source(owner)
    if owner.endswith(".py"):
        try:
            module = ast.parse(text, filename=owner)
        except SyntaxError as exc:
            raise ValueError(f"Cannot parse {owner} with this Python version") from exc
        return any(
            isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name == symbol
            for node in module.body
        )
    return bool(
        re.search(
            rf"(?m)^[ \t]*(?:export )?(?:async )?(?:function|class|const) {re.escape(symbol)}\b",
            text,
        )
    )


def command(owner: str, name: str, test: str) -> str:
    if owner.startswith("backend/app/") and re.fullmatch(
        r"backend/tests/(unit|integration)/[\w/]+/test_\w+\.py", test
    ):
        if not re.fullmatch(r"test_\w+", name) or not re.search(
            rf"(?m)^\s*(?:async )?def {name}\(", source(test)
        ):
            raise ValueError(f"Missing test {name} in {test}")
        target = test.removeprefix("backend/")
        return f"cd backend && ./scripts/test.sh fast {target} -k {name} -q"
    package = re.fullmatch(
        r"(frontend(?:/packages/[\w-]+)?)/(src/[\w/-]+\.test\.tsx?)", test
    )
    if package and owner.startswith(package[1] + "/src/"):
        if not re.fullmatch(r"[\w -]+", name) or not re.search(
            rf'(?m)^\s*(?:it|test|describe)\("{name}",', source(test)
        ):
            raise ValueError(f"Missing test {name} in {test}")
        return f"cd {package[1]} && pnpm exec vitest run {package[2]} -t {shlex.quote(name)}"
    raise ValueError(f"Unsupported test target: {test}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "query", nargs="+", help="action words, symbol or repository path"
    )
    args = parser.parse_args()
    try:
        action, symbol, owner, name, test = lookup(
            " ".join(args.query).strip().removeprefix("./")
        )
        if not defines(owner, symbol):
            raise ValueError(f"Missing owner {symbol} in {owner}")
        run = command(owner, name, test)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print(f"{action} — {owner} ({symbol})\n{run}")


if __name__ == "__main__":
    main()
