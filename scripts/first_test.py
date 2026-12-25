"""Print a scoped test command from APP-MAP or the critical capability manifest."""

import argparse
import ast
import json
import re
import shlex
from collections.abc import Iterator
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PAIR = re.compile(
    r"- \*\*(.+?)\*\* — \[(\w+)\]\(([^)]+)\)([^\[]*)"
    r"\bStart\s+with\s+\[([^\]]+)\]\(([^)]+)\)\."
)
TEST_LINK = re.compile(
    r"\]\((?:backend/tests/[^)]+\.py|frontend/[^)]+\.test\.tsx?)\)\.$"
)


def words(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", text.lower()))


def matches_term(term: str, vocabulary: set[str], owner: str, test: str) -> bool:
    if "/" in term or "." in term:
        return any(path == term or path.endswith("/" + term) for path in (owner, test))
    tokens = words(term)
    return bool(tokens) and tokens <= vocabulary


@dataclass(frozen=True)
class Workflow:
    action: str
    symbol: str
    owner: str
    description: str
    name: str
    test: str

    def target(self) -> "WorkflowTest":
        return workflow_test(self.symbol, self.owner, self.name, self.test)


def workflow_pairs() -> Iterator[Workflow]:
    markdown = (ROOT / "APP-MAP.md").read_text(encoding="utf-8")
    section = markdown.split("### First tests by workflow\n", 1)
    if len(section) != 2:
        raise ValueError("Missing First tests by workflow in APP-MAP.md")
    normalized = re.sub(r"\bStart\s+with\s+(?=\[)", "Start with ", section[1])
    for line in normalized.splitlines():
        if re.match(r" {0,3}#{1,3}(?:[ \t]|$)", line):
            break
        if pair := PAIR.fullmatch(line):
            yield Workflow(*pair.groups())
        elif re.search(r"\bStart\s+with\s*\[", line) or (
            line.startswith("- **") and line.count("](") == 2 and TEST_LINK.search(line)
        ):
            raise ValueError(
                f"Malformed first test in APP-MAP.md ({line.partition(' — ')[0]}). "
                "Use Start with [test](path)."
            )


def mapped_test(query: str, *, descriptions: bool = False) -> Workflow | None:
    terms = query.replace("→", " ").split()
    if not terms:
        return None
    matches = []
    for row in workflow_pairs():
        vocabulary = words(f"{row.action} {row.symbol} {row.owner} {row.name}")
        if descriptions:
            if not any(len(word) >= 3 for word in words(query) & vocabulary):
                continue
            vocabulary.update(words(row.description))
        if all(matches_term(term, vocabulary, row.owner, row.test) for term in terms):
            matches.append(row)
    if len(matches) > 1:
        exact = [row for row in matches if row.action.casefold() == query.casefold()]
        if not exact and query.isidentifier():
            exact = [row for row in matches if row.symbol == query]
        if len(exact) == 1:
            return exact[0]
        raise ValueError("Ambiguous query: " + ", ".join(row.action for row in matches))
    return matches[0] if matches else None


def source(path: str) -> str:
    file = ROOT / path
    if (
        not path.startswith(("backend/", "frontend/", "browser-extension/tests/"))
        or not re.fullmatch(r"[\w./-]+", path)
        or file.relative_to(ROOT).as_posix() != path
        or file.resolve() != file
        or not file.is_file()
    ):
        raise ValueError(f"Invalid or missing target: {path}")
    return file.read_text(encoding="utf-8")


def python_module(path: str) -> ast.Module:
    try:
        return ast.parse(source(path), filename=path)
    except SyntaxError as exc:
        raise ValueError(f"Cannot parse {path} with this Python version") from exc


def disabled_markers(module: ast.Module) -> set[str]:
    roots = {"pytest.mark"}
    for node in module.body:
        if isinstance(node, ast.Import):
            roots.update(
                f"{item.asname}.mark"
                for item in node.names
                if item.name == "pytest" and item.asname
            )
        elif (
            isinstance(node, ast.ImportFrom)
            and node.module == "pytest"
            and not node.level
        ):
            roots.update(
                item.asname or item.name for item in node.names if item.name == "mark"
            )
    markers = {
        f"{root}.{method}" for root in roots for method in ("skip", "skipif", "xfail")
    }
    for node in module.body:
        if isinstance(node, ast.Assign) and disabled_mark(node.value, markers):
            markers.update(t.id for t in node.targets if isinstance(t, ast.Name))
    return markers


def disabled_mark(mark: ast.expr, markers: set[str]) -> bool:
    if isinstance(mark, (ast.List, ast.Tuple)):
        return any(disabled_mark(item, markers) for item in mark.elts)
    name = mark.func if isinstance(mark, ast.Call) else mark
    return ast.unparse(name) in markers


def disabled(scope: ast.Module | ast.ClassDef, markers: set[str]) -> bool:
    if isinstance(scope, ast.ClassDef) and any(
        disabled_mark(item, markers) for item in scope.decorator_list
    ):
        return True
    for node in scope.body:
        if not isinstance(node, ast.Assign):
            continue
        names = {t.id for t in node.targets if isinstance(t, ast.Name)}
        if (
            "__test__" in names
            and isinstance(node.value, ast.Constant)
            and not node.value.value
        ):
            return True
        if "pytestmark" in names and disabled_mark(node.value, markers):
            return True
    return False


def pytest_function(
    path: str, name: str, group: str | None = None
) -> tuple[str, ast.FunctionDef | ast.AsyncFunctionDef] | None:
    return _pytest_case(python_module(path), name, group)


def _pytest_case(
    module: ast.Module, name: str, group: str | None
) -> tuple[str, ast.FunctionDef | ast.AsyncFunctionDef] | None:
    markers = disabled_markers(module)
    if disabled(module, markers):
        return None
    scopes = [("", module.body)] if group is None else []
    classes = set()
    for node in module.body:
        if not isinstance(node, ast.ClassDef) or not node.name.startswith("Test"):
            continue
        if group is not None and group != node.name:
            continue
        if node.name in classes:
            return None
        classes.add(node.name)
        if disabled(node, markers) or any(
            isinstance(child, ast.FunctionDef) and child.name in {"__init__", "__new__"}
            for child in node.body
        ):
            continue
        scopes.append((f"{node.name}::", node.body))
    matches = [
        (prefix + fn.name, fn)
        for prefix, body in scopes
        for fn in body
        if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) and fn.name == name
    ]
    if len(matches) != 1 or any(
        disabled_mark(item, markers) for item in matches[0][1].decorator_list
    ):
        return None
    return matches[0]


_JS_TEXT = re.compile(
    r"""(?P<quoted>"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*')"""
    r"|//[^\n]*|/\*.*?\*/|[`{}]",
    re.DOTALL,
)
_TEMPLATE_TEXT = re.compile(r"\\.|\$\{|`", re.DOTALL)


def declaration_source(path: str) -> str:
    """Discard comments and template examples, including nested interpolations."""
    text = source(path)
    output = []
    position = 0
    stack = []
    while True:
        in_template = stack and stack[-1] == "`"
        token = (_TEMPLATE_TEXT if in_template else _JS_TEXT).search(text, position)
        if token is None:
            if stack:
                raise ValueError(f"Unclosed template in {path}")
            return "".join(output) + text[position:]
        value = token[0]
        if not stack:
            output.append(text[position : token.start()])
            output.append(" " if value.startswith(("/", "`")) else value)
        if value == "`":
            if in_template:
                stack.pop()
            else:
                stack.append("`")
        elif stack and value in ("${", "{"):
            stack.append("}")
        elif stack and value == "}":
            stack.pop()
        position = token.end()


_SUITE_TOKEN = re.compile(
    _JS_TEXT.pattern + r"|\\[()]"
    r"|(?P<skip>(?<![\w$.])(?:(?:test\s*\.\s*)?(?:describe|suite)\s*\.\s*(?:skip|fixme|todo)|xdescribe))"
    r"(?P<table>\s*\.\s*(?:each|for))?\s*\(|[()]",
    re.DOTALL,
)


def _suite_end(tokens: Iterator[re.Match[str]], path: str) -> int:
    depth = 1
    for token in tokens:
        if token["skip"] or token[0] == "(":
            depth += 1
        elif token[0] == ")":
            depth -= 1
            if not depth:
                return token.end()
    raise ValueError(f"Unclosed skipped suite in {path}")


def active_test_source(path: str) -> str:
    text = declaration_source(path)
    output = []
    start = 0
    tokens = _SUITE_TOKEN.finditer(text)
    for token in tokens:
        if not token["skip"]:
            continue
        output.append(text[start : token.start()])
        start = _suite_end(tokens, path)
        if token["table"]:
            group = next(tokens, None)
            if group is None or group[0] != "(" or text[start : group.start()].strip():
                raise ValueError(f"Missing parameterized suite declaration in {path}")
            start = _suite_end(tokens, path)
    return "".join(output) + text[start:]


def defines(owner: str, symbol: str) -> bool:
    if owner.endswith(".py"):
        module = python_module(owner)
        return any(
            isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name == symbol
            for node in module.body
        )
    return bool(
        re.search(
            rf"(?m)^[ \t]*(?:export )?(?:async )?(?:function|class|const) {re.escape(symbol)}\b",
            declaration_source(owner),
        )
    )


@dataclass(frozen=True)
class WorkflowTest:
    project: str
    path: str
    selector: str
    suite: bool = False

    def command(self) -> str:
        if self.project == "backend":
            return (
                f"cd backend && ./scripts/test.sh fast {self.path}::{self.selector} -q"
            )
        return f"cd {self.project} && pnpm exec vitest run {self.path} -t {shlex.quote(self.selector)}"


def workflow_test(symbol: str, owner: str, name: str, test: str) -> WorkflowTest:
    if not defines(owner, symbol):
        raise ValueError(f"Missing owner {symbol} in {owner}")
    backend_sources = (
        "backend/app/",
        "backend/packages/printstash-core/src/printstash_core/",
    )
    if owner.startswith(backend_sources) and re.fullmatch(
        r"backend/tests/(unit|integration)/[\w/]+/test_\w+\.py", test
    ):
        method = pytest_function(test, name)
        if not re.fullmatch(r"test_\w+", name) or method is None:
            raise ValueError(f"Missing unique test {name} in {test}")
        node, _ = method
        target = test.removeprefix("backend/")
        return WorkflowTest("backend", target, node)
    package = re.fullmatch(
        r"(frontend(?:/packages/[\w-]+)?)/(src/[\w/-]+\.test\.tsx?)", test
    )
    if package and owner.startswith(package[1] + "/src/"):
        declaration = rf"""(?m)^\s*(it|test|describe)\(\s*(['"]){re.escape(name)}\2,"""
        matches = re.findall(declaration, active_test_source(test))
        if not re.fullmatch(r"[\w -]+", name) or len(matches) != 1:
            raise ValueError(f"Missing unique test {name} in {test}")
        return WorkflowTest(
            package[1], package[2], name, suite=matches[0][0] == "describe"
        )
    raise ValueError(f"Unsupported test target: {test}")


MANIFEST = "critical-capabilities.json"


@dataclass(frozen=True)
class CriticalTest:
    capability: str
    runtime: str
    path: str
    selector: str
    requirements: str
    run: str
    action: str = ""

    def matches(self, terms: list[str]) -> bool:
        vocabulary = words(
            f"{self.capability} {self.runtime} {self.path} {self.selector} {self.action}"
        )
        return all(
            matches_term(term, vocabulary, self.path, self.selector) for term in terms
        )


def pytest_target(
    capability: str, path: str, node: str, suites: list[str]
) -> CriticalTest:
    target = re.fullmatch(
        r"backend/tests/(repo|unit|integration|contract|e2e)/(?:\w+/)*test_\w+\.py",
        path,
    )
    if not target or not re.fullmatch(r"Test\w*::test_\w+", node):
        raise ValueError(f"Invalid pytest target {path}::{node}")
    if not suites or not all(
        isinstance(s, str) and re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", s)
        for s in suites
    ):
        raise ValueError(f"Invalid suites for {node}")
    group, method = node.split("::")
    match = pytest_function(path, method, group)
    if match is None or not any(
        ast.unparse(d) == "pytest.mark.critical" for d in match[1].decorator_list
    ):
        raise ValueError(f"Missing unique critical node {node} in {path}")
    services = sorted(s for s in suites if s.startswith("services-"))
    lane = {"repo": "pr", "unit": "fast", "integration": "fast"}.get(
        target[1], target[1]
    )
    if services:
        lane = "full-resources"
    requirements = f"requires Docker for {', '.join(services)}" if services else ""
    run = shlex.join(
        ["./scripts/test.sh", lane, f"{path.removeprefix('backend/')}::{node}", "-q"]
    )
    return CriticalTest(
        capability, "pytest", path, node, requirements, "cd backend && " + run
    )


def selects_spec(config: str, path: str) -> bool:
    text = source("frontend/" + config)
    text = re.sub(r"(?m)^\s*//.*$", "", text)
    dirs = re.findall(r"""\btestDir:\s*["'](\./tests/[\w/-]+)["']""", text)
    if len(dirs) != 1 or re.search(r"\btestMatch\s*:", text):
        return False
    directory = Path("frontend") / dirs[0]
    if not Path(path).is_relative_to(directory):
        return False
    relative = Path(path).relative_to(directory)
    if not re.search(r"\btestIgnore\s*:", text):
        return True
    ignores = re.findall(r"\btestIgnore\s*:\s*(\[[^\]]*\])", text)
    if len(ignores) != 1:
        return False
    patterns = ast.literal_eval(ignores[0])
    return all(
        isinstance(pattern, str) and not relative.full_match(pattern)
        for pattern in patterns
    )


def playwright_target(
    capability: str, path: str, title: str, config: str
) -> CriticalTest:
    if not re.fullmatch(
        r"frontend/tests/e2e-real/(?:[\w-]+/)*[\w-]+\.spec\.ts", path
    ) or not re.fullmatch(r"playwright\.[\w-]+\.config\.ts", config):
        raise ValueError(f"Invalid Playwright target for {capability}")
    if not selects_spec(config, path):
        raise ValueError(f"Cannot verify {path} is selected by {config}")
    if (
        not title.isprintable()
        or not title.startswith("@critical ")
        or not title.strip().removeprefix("@critical")
    ):
        raise ValueError(f"Invalid Playwright title for {capability}")
    declaration = rf"""(?m)^[ \t]*test\(\s*(["']){re.escape(title)}\1\s*,"""
    spec_source = active_test_source(path)
    if len(re.findall(declaration, spec_source)) != 1:
        raise ValueError(f"Missing unique Playwright test in {path}")
    spec = path.removeprefix("frontend/").replace(".", r"\.") + "$"
    grep = re.escape(title).replace(r"\ ", " ") + r"(?= @|$)"
    run = shlex.join(
        [
            "pnpm",
            "exec",
            "playwright",
            "test",
            spec,
            f"--config={config}",
            "--grep",
            grep,
        ]
    )
    return CriticalTest(
        capability,
        "playwright",
        path,
        title,
        "requires browser, backend and private ports",
        "cd frontend && " + run,
    )


def critical_tests() -> list[CriticalTest]:
    document = json.loads((ROOT / MANIFEST).read_text(encoding="utf-8"))
    match document:
        case {
            "schema_version": 1,
            "lane": "scripts/test-critical.sh",
            "capabilities": [*rows],
        } if rows and type(document["schema_version"]) is int:
            pass
        case _:
            raise ValueError("Invalid manifest header")
    tests = []
    seen = set()
    for row in rows:
        match row:
            case {"id": str(capability), "required": True, "tests": [*targets]} if (
                targets and re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", capability)
            ):
                pass
            case _:
                raise ValueError("Invalid capability")
        if capability in seen:
            raise ValueError(f"Duplicate capability {capability}")
        seen.add(capability)
        action = row.get("action", "")
        if not isinstance(action, str) or not re.fullmatch(r"[a-z0-9 ]*", action):
            raise ValueError(f"Invalid action for {capability}")
        for target in targets:
            match target:
                case {
                    "runtime": "pytest",
                    "path": str(path),
                    "node": str(node),
                    "suites": list(suites),
                }:
                    test = pytest_target(capability, path, node, suites)
                case {
                    "runtime": "playwright",
                    "path": str(path),
                    "title": str(title),
                    "config": str(config),
                }:
                    test = playwright_target(capability, path, title, config)
                case _:
                    raise ValueError(f"Invalid test for {capability}")
            test = replace(test, action=action)
            if test in tests:
                raise ValueError(f"Duplicate test for {capability}")
            tests.append(test)
    return tests


def critical_lookup(query: str, *, exact_only: bool) -> CriticalTest | None:
    try:
        tests = critical_tests()
    except (ValueError, SyntaxError, OSError, RuntimeError) as error:
        raise ValueError(f"{MANIFEST}: {error}") from error
    terms = query.split()
    exact = [test for test in tests if test.capability == terms[0]]
    if exact_only and not exact:
        return None
    if exact:
        selector = query.removeprefix(terms[0]).strip()
        matches = [test for test in exact if test.selector == selector]
        if not matches:
            matches = [test for test in exact if test.matches(terms[1:])]
    else:
        matches = [test for test in tests if test.matches(terms)]
        stem = "-".join(terms).lower()
        by_filename = [
            test
            for test in matches
            if Path(test.path).name.removesuffix(".spec.ts") == stem
        ]
        if by_filename:
            matches = by_filename
    if not matches:
        return None
    if len(matches) > 1:
        ids = sorted({test.capability for test in matches})
        if len(ids) > 1:
            raise ValueError("Ambiguous query. Try a capability ID: " + ", ".join(ids))
        hints = sorted({test.runtime for test in matches})
        if len(hints) != len(matches):
            hints = sorted({Path(test.path).name for test in matches})
        if len(hints) != len(matches):
            hints = sorted(shlex.quote(test.selector) for test in matches)
        raise ValueError(
            f"Ambiguous query. After {ids[0]} add one of: " + ", ".join(hints)
        )
    return matches[0]


def nearby_workflows(query: str) -> list[str]:
    terms = words(query)
    if len(terms) < 2 or "/" in query or "." in query:
        return []
    ranked = []
    for row in workflow_pairs():
        action = words(row.action)
        if not terms & action:
            continue
        overlap = terms & (action | words(f"{row.symbol} {row.name} {row.description}"))
        if len(overlap) >= 2:
            ranked.append((-len(overlap), -len(terms & action), row.action))
    return [action for _, _, action in sorted(ranked)[:3]]


def web_test_scopes(path: str) -> dict[str, str]:
    from find_tests import WEB_DECLARATION

    text = active_test_source(path)
    declarations = {
        match.start("open"): match for match in WEB_DECLARATION.finditer(text)
    }
    results: dict[str, str] = {}
    parents: list[str] = []
    for token in _SUITE_TOKEN.finditer(text):
        if token[0] == "(":
            declaration = declarations.get(token.start())
            group = ""
            if declaration:
                if declaration["suite"]:
                    group = declaration["title"][1:-1]
                else:
                    results[declaration["title"][1:-1]] = " ".join(parents)
            parents.append(group)
        elif token[0] == ")" and parents:
            parents.pop()
    return results


def candidate_locations(query: str) -> list[str]:
    from find_tests import CANDIDATE_ERRORS, Candidate, ranked_tests, web_cases

    parsed = lru_cache(maxsize=1)(python_module)

    @lru_cache(maxsize=1)
    def web_file(path: str) -> tuple[str, dict[str, list[int]], dict[str, list[int]]]:
        active = active_test_source(path)
        return active, web_cases(active), web_cases(source(path))

    @lru_cache(maxsize=512)
    def active_label(case: Candidate) -> str | None:
        try:
            if case.path.endswith(".py"):
                method = _pytest_case(parsed(case.path), case.title, case.group)
                if (
                    method is None
                    or method[1].lineno != case.line
                    or not case.matches_python(method[1])
                ):
                    return None
                return method[0]
            active, enabled, declared = web_file(case.path)
            declarations = enabled.get(case.title, [])
            if (
                len(declared.get(case.title, [])) != 1
                or len(declarations) != 1
                or not case.matches_web(active, declarations[0])
            ):
                return None
            return case.title
        except CANDIDATE_ERRORS:
            return None

    locations = []
    for case in ranked_tests(ROOT, query, web_test_scopes, active_label):
        label = active_label(case)
        if label is None:
            continue
        locations.append(f"{case.path}:{case.line}  {label}")
        if len(locations) == 5:
            break
    return locations


def lookup(query: str) -> tuple[str, str]:
    if not query:
        raise ValueError("No matching first test for an empty query")
    mapped = mapped_test(query)
    single_word = query.isalnum() and (ROOT / MANIFEST).is_file()
    if not mapped or single_word or re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)+", query):
        critical = critical_lookup(query, exact_only=bool(mapped) and not single_word)
        if critical:
            if mapped and single_word and query != critical.capability:
                raise ValueError(
                    f"Ambiguous query: {mapped.action} or {critical.capability}"
                )
            note = f" ({critical.requirements})" if critical.requirements else ""
            return f"{critical.capability} — {critical.path}{note}", critical.run
    if not mapped and len(words(query)) > 1:
        mapped = mapped_test(query, descriptions=True)
    if not mapped:
        message = f"No matching first test in APP-MAP.md or {MANIFEST}"
        if options := nearby_workflows(query):
            message += ". Related workflows: " + ", ".join(options)
        elif (
            len(words(query)) > 1
            and not re.search(r"[./]", query)
            and (locations := candidate_locations(query))
        ):
            message += ". Candidate tests to inspect:\n" + "\n".join(locations)
        raise ValueError(message)
    heading = f"{mapped.action} — {mapped.owner} ({mapped.symbol})"
    if query != mapped.action:
        heading += mapped.description.rstrip()
        related = [
            row.action
            for row in workflow_pairs()
            if row.owner == mapped.owner
            and row.symbol == mapped.symbol
            and row != mapped
        ]
        if related:
            heading += " Also: " + ", ".join(related)
    return heading, mapped.target().command()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "query",
        nargs="+",
        help="action words, symbol, repository path or capability ID",
    )
    parser.add_argument(
        "--find", action="store_true", help="show candidate test locations only"
    )
    args = parser.parse_args()
    try:
        query = " ".join(args.query).strip().removeprefix("./")
        if args.find:
            locations = candidate_locations(query)
            if not locations:
                raise ValueError("No matching test candidates")
            print("\n".join(locations))
            return
        heading, run = lookup(query)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print(f"{heading}\n{run}")


if __name__ == "__main__":
    main()
