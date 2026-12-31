"""What the files of a CI job read: imports, paths and modules named in strings.

`reads` follows every file a job starts from to the files it names, and those files to
theirs. A path counts in the form its language resolves it: from the directory of the
file, from an anchor such as `REPO_ROOT` or `import.meta.dirname`, or from the directory
a command starts in. Comments and docstrings are no reads.
"""

import ast
import posixpath
import re
from collections import defaultdict
from collections.abc import Callable, Iterable
from fnmatch import fnmatchcase
from pathlib import Path
from typing import NamedTuple

WORKING_DIRECTORIES = (
    "backend/packages/printstash-core",
    "backend/packages/printstash-3mf",
    "backend/rust",
    "backend",
    "frontend",
    "browser-extension",
    "",
)
"""Where the steps of a workflow start their commands."""

INSPECTORS = (
    "frontend/tests/repo/*",
    "frontend/src/*",
    "backend/tests/repo/*",
    "backend/packages/printstash-core/tests/repo/*",
)
"""Files that read the text of what they name, instead of running it."""

LANES = ("backend/scripts/test.sh", "backend/packages/printstash-core/scripts/test.sh")
"""Scripts that name the tests of every lane. A job passes them its own paths."""

PYTHON_ROOTS = (
    "backend",
    "backend/packages/printstash-core/src",
    "backend/scripts",
    "scripts",
)
SCRIPT_SUFFIXES = (".ts", ".tsx", ".js", ".mjs", ".cjs", ".mts")
TOKEN = re.compile(
    r"""(?P<comment>/\*.*?\*/|(?<![:\w"'`])//[^\n]*)"""
    r"""|(?P<text>"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|`(?:\\.|[^`\\])*`)""",
    re.DOTALL,
)
IMPORTED = re.compile(
    r"""(?:\bfrom|\bimport|\bimport\(|\brequire\()\s*["']([^"'\n]+)["']"""
)
CONSTANT = re.compile(r"\bconst (\w+)(?:: \w+)? = ")
JOIN = re.compile(r"\b(?:path\.)?(?:join|resolve)\(")
LISTED = re.compile(r"\b(?:readdirSync|readdir|cpSync|cp)\(|\btestDir: ")
GLOBBED = re.compile(r"""import\.meta\.glob(?:<[^(]*>)?\(\s*["']([^"']+)["']""")
RUNNER = re.compile(r"\bplaywright\.(?:[\w-]+\.)?config\.ts\b")
MODULE = re.compile(r"\b(?:app|tests|benchmarks|printstash_\w+)(?:\.\w+)+")
WORD = re.compile(r"[^\s\"'`=,;:()\[\]{}<>|&$]+")

NAMING = (
    ast.Module,
    ast.Import,
    ast.ImportFrom,
    ast.BinOp,
    ast.Call,
    ast.Expr,
    ast.Constant,
)
"""The syntax that can name a file, and the module it is in."""

Edges = set[str]


class Named(NamedTuple):
    """What one file reads. A file found in a listed directory is read, not run."""

    followed: frozenset[str]
    listed: frozenset[str]


def _normal(*parts: str) -> str:
    path = posixpath.normpath(posixpath.join(*(part or "." for part in parts)))
    return "" if path == "." else path


class Sources:
    """The files of a checkout, and what each of them reads."""

    def __init__(self, root: Path, tracked: Iterable[str]) -> None:
        self._root = root
        self._files = frozenset(tracked)
        self._inside: dict[str, set[str]] = defaultdict(set)
        for path in self._files:
            for parent in Path(path).parents:
                self._inside["" if str(parent) == "." else parent.as_posix()].add(path)
        self._edges: dict[str, Named] = {}
        self._text: dict[str, str] = {}
        self._codes: dict[str, str] = {}
        self._syntax: dict[str, list[ast.AST]] = {}
        self._names = frozenset(posixpath.basename(path) for path in self._files)
        self._python_names: dict[str, dict[str, str]] = {}
        self._script_names: dict[str, dict[str, str]] = {}

    def files(self, patterns: Iterable[str]) -> list[str]:
        """The files that match a pattern; one that matches none is out of date."""
        found = []
        for pattern in patterns:
            matching = [path for path in self._files if fnmatchcase(path, pattern)]
            if not matching:
                raise LookupError(f"no file matches {pattern}")
            found += matching
        return found

    def text(self, path: str) -> str:
        if path not in self._text:
            self._text[path] = (self._root / path).read_text(encoding="utf-8")
        return self._text[path]

    def _code(self, path: str) -> str:
        """The text of a script without its comments."""
        if path not in self._codes:
            self._codes[path] = TOKEN.sub(
                lambda match: match["text"] or "", self.text(path)
            )
        return self._codes[path]

    def _nodes(self, path: str) -> list[ast.AST]:
        if path not in self._syntax:
            self._syntax[path] = [
                node
                for node in ast.walk(ast.parse(self.text(path)))
                if isinstance(node, NAMING)
            ]
        return self._syntax[path]

    def reads(
        self, entries: Iterable[str], follows: Callable[[str], bool] = lambda path: True
    ) -> dict[str, str]:
        """Every file read from the entries, with the file that names it."""
        entries = list(entries)
        configured = frozenset(path for path in entries if _is_runner(path))
        found = {path: path for path in entries}
        listed: dict[str, str] = {}
        waiting = list(entries)
        while waiting:
            reader = waiting.pop()
            named = self.named_by(reader, configured=reader in configured)
            configured |= {
                path
                for path in named.followed
                if _is_runner(reader) and _is_runner(path)
            }
            for path in sorted(named.followed - found.keys()):
                if follows(path):
                    found[path] = reader
                    waiting.append(path)
            listed |= {path: reader for path in named.listed if follows(path)}
        return listed | found

    def named_by(self, path: str, *, configured: bool = False) -> Named:
        """The files one file reads by itself.

        The configuration a job starts its runner with, and the one that it extends, add
        no tests: the entries of the job already say which ones run.
        """
        if path not in self._edges:
            self._edges[path] = self._named(path)
        followed, listed = self._edges[path]
        if _is_runner(path):
            return Named(followed if configured else followed | listed, frozenset())
        return Named(followed, listed)

    def _named(self, path: str) -> Named:
        imported = self._imported(path) - {path}
        named = set() if path in LANES else self._mentioned(path) - {path}
        listed = self._listed(path) - {path}
        if _inspects(path):
            return Named(frozenset(imported), frozenset(named | listed))
        return Named(frozenset(imported | named), frozenset(listed))

    def _imported(self, path: str) -> Edges:
        if path.endswith(".py"):
            return self._python_imports(path)
        if path.endswith(SCRIPT_SUFFIXES):
            source = self._code(path)
            return set().union(
                *(self._script_module(path, name) for name in IMPORTED.findall(source)),
                *(
                    self._globbed(_directory(path), name)
                    for name in GLOBBED.findall(source)
                ),
            )
        return set()

    def _mentioned(self, path: str) -> Edges:
        if path.endswith(".py"):
            return self._python(path)
        if path.endswith(SCRIPT_SUFFIXES):
            return self._script(path)
        if path.endswith(".rs"):
            return self._rust(path)
        if path.endswith((".sh", ".html")):
            lines = re.sub(r"^\s*#.*$", "", self.text(path), flags=re.MULTILINE)
            return self._command(path, lines)
        if path.endswith("Cargo.toml"):
            named = re.findall(r'\bpath = "([^"]+)"', self.text(path))
            return {
                file
                for name in named
                for file in self._below(_normal(_directory(path), name))
            }
        return set()

    def _listed(self, path: str) -> Edges:
        if path.endswith(".py"):
            names = self._python_anchors(path)
            return set().union(
                *(
                    self._python_listing(node, names, path)
                    for node in self._nodes(path)
                    if isinstance(node, ast.Call)
                )
            )
        if not path.endswith(SCRIPT_SUFFIXES):
            return set()
        source, names = self._code(path), self._script_anchors(path)
        found: Edges = set()
        for match in LISTED.finditer(source):
            rest = source[match.end() :]
            place = _script_place(rest, names, path)
            if place is None and (text := re.match(r"""["']([^"']+)["']""", rest)):
                place = _normal(_directory(path), text[1])
            found |= self._below(place) if place else set()
        return found

    def _below(self, directory: str) -> set[str]:
        return self._inside.get(directory, set()) if directory else set()

    def _loose(self, path: str, name: str) -> Edges:
        """A name whose anchor is unknown: from its own package, or else from another."""
        name = name.removeprefix("file:").split("?")[0]
        if posixpath.basename(name) not in self._names or "/" not in name.strip("/"):
            return set()
        relative = name.lstrip("/")
        own = {_normal(base, relative) for base in (_directory(path), _package(path))}
        others = {_normal(base, relative) for base in WORKING_DIRECTORIES}
        return own & self._files or others & self._files

    def _command(self, path: str, text: str) -> Edges:
        """The files and Python modules a command line, or a string, names."""
        if "/" not in text and "." not in text:
            return set()
        found = self._loose(path, text)
        if "/" in text:
            for word in WORD.findall(text):
                found |= self._loose(path, word)
        found |= {f"frontend/{name}" for name in RUNNER.findall(text)} & self._files
        for module in MODULE.findall(text) if not _inspects(path) else ():
            found |= self._module(module, path)
        return found

    def _module(self, name: str, path: str) -> Edges:
        """A Python module and the packages it is in; an attribute is no module."""
        found: Edges = set()
        for root in (_directory(path), _package(path), *PYTHON_ROOTS):
            parts = name.split(".")
            for size in range(1, len(parts) + 1):
                stem = _normal(root, *parts[:size])
                found |= {f"{stem}.py", f"{stem}/__init__.py"} & self._files
            if found:
                return found
        return found

    def _python_imports(self, path: str) -> Edges:
        found: Edges = set()
        for node in self._nodes(path):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    found |= self._module(alias.name, path)
            elif isinstance(node, ast.ImportFrom):
                found |= self._imported_from(path, node)
        return found

    def _python(self, path: str) -> Edges:
        names = self._python_anchors(path)
        prose = {
            node.value
            for node in self._nodes(path)
            if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
        }
        found: Edges = set()
        joined: set[ast.AST] = set()
        for node in self._nodes(path):
            if isinstance(node, (ast.BinOp, ast.Call)) and node not in joined:
                place = _python_place(node, names, path)
                if place is not None:
                    joined.update(ast.walk(node))
                    found |= {place} & self._files
                elif isinstance(node, ast.BinOp) and (tail := _python_tail(node)):
                    found |= self._loose(path, tail)
            elif (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and node not in prose
                and node not in joined
            ):
                found |= self._command(path, re.sub(r"`[^`]*`", "", node.value))
        return found

    def _imported_from(self, path: str, node: ast.ImportFrom) -> Edges:
        beside = _directory(path)
        for _ in range(node.level - 1):
            beside = _directory(beside)
        if node.level and not node.module:
            names = [alias.name for alias in node.names]
            package = {f"{beside}/__init__.py"} & self._files
            return package.union(*(self._beside(beside, name) for name in names))
        module = node.module or ""
        if node.level:
            return self._beside(beside, module).union(
                *(
                    self._beside(beside, f"{module}.{alias.name}")
                    for alias in node.names
                )
            )
        return self._module(module, path).union(
            *(self._module(f"{module}.{alias.name}", path) for alias in node.names)
        )

    def _beside(self, directory: str, name: str) -> Edges:
        stem = _normal(directory, *name.split("."))
        return {f"{stem}.py", f"{stem}/__init__.py"} & self._files

    def _python_listing(
        self, node: ast.Call, names: dict[str, str], path: str
    ) -> Edges:
        function = node.func
        if not isinstance(function, ast.Attribute):
            return set()
        if function.attr in {"glob", "rglob", "iterdir"}:
            place = _python_place(function.value, names, path)
        elif function.attr == "copytree" and node.args:
            place = _python_place(node.args[0], names, path)
        else:
            return set()
        return self._below(place) if place else set()

    def _python_anchors(self, path: str) -> dict[str, str]:
        """The module constants that hold a place in the checkout."""
        if path in self._python_names:
            return self._python_names[path]
        names = self._python_names[path] = {}
        for node in ast.iter_child_nodes(self._nodes(path)[0]):
            if isinstance(node, ast.ImportFrom) and node.module:
                for source in self._module(node.module, path):
                    if source.removesuffix(".py").endswith(
                        node.module.replace(".", "/")
                    ):
                        known = self._python_anchors(source)
                        names |= {
                            alias.asname or alias.name: known[alias.name]
                            for alias in node.names
                            if alias.name in known
                        }
            elif isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
                place = _python_place(node.value, names, path)
                if place is not None:
                    names[node.targets[0].id] = place
        return names

    def _script(self, path: str) -> Edges:
        source = self._code(path)
        names = self._script_anchors(path)
        found: Edges = set()
        for match in JOIN.finditer(source):
            place = _script_place(source[match.start() :], names, path)
            if place is not None:
                found |= {place} & self._files
        for match in TOKEN.finditer(source):
            literal = match["text"]
            place = _script_place(literal, names, path)
            if place is not None:
                found |= {place} & self._files
            found |= self._command(path, literal[1:-1])
            found |= {_normal(_directory(path), literal[1:-1])} & self._files
        return found

    def _globbed(self, directory: str, pattern: str) -> Edges:
        choices = re.fullmatch(r"(.*)\{([^}]*)\}(.*)", pattern, re.DOTALL)
        if choices:
            head, options, tail = choices.groups()
            return set().union(
                *(
                    self._globbed(directory, f"{head}{option}{tail}")
                    for option in options.split(",")
                )
            )
        return {
            path
            for path in self._files
            if fnmatchcase(path, _normal(directory, pattern))
        }

    def _script_module(self, path: str, name: str) -> Edges:
        if name.startswith("@/"):
            package = (
                "browser-extension"
                if path.startswith("browser-ext")
                else "frontend/src"
            )
            stem = _normal(package, name[2:])
        elif workspace := re.fullmatch(r"@printstash/(\w+)(?:/(.+))?", name):
            stem = _normal(
                "frontend/packages", workspace[1], "src", workspace[2] or "index"
            )
        elif name.startswith("."):
            stem = _normal(_directory(path), name.split("?")[0])
        else:
            return set()
        written = re.sub(r"\.js$", "", stem)
        candidates = {stem, *(f"{written}{suffix}" for suffix in SCRIPT_SUFFIXES)}
        candidates |= {f"{stem}/index{suffix}" for suffix in SCRIPT_SUFFIXES}
        return candidates & self._files

    def _script_anchors(self, path: str) -> dict[str, str]:
        """The constants that hold a place in the checkout, also from an imported file."""
        if path in self._script_names:
            return self._script_names[path]
        names = self._script_names[path] = {}
        source = self._code(path)
        for listed, name in re.findall(
            r"""import (?:type )?\{([^}]*)\} from ["'](\.[^"']+)["']""", source
        ):
            for module in self._script_module(path, name):
                if module.endswith(SCRIPT_SUFFIXES):
                    known = self._script_anchors(module)
                    names |= {
                        word: known[word]
                        for word in re.findall(r"\w+", listed)
                        if word in known
                    }
        for match in CONSTANT.finditer(source):
            place = _script_place(source[match.end() :], names, path)
            if place is not None:
                names[match[1]] = place
        return names

    def _rust(self, path: str) -> Edges:
        """`include_str!` starts at the file, and `CARGO_MANIFEST_DIR` at the crate."""
        crate = next(
            (
                parent.as_posix()
                for parent in Path(path).parents
                if f"{parent.as_posix()}/Cargo.toml" in self._files
            ),
            _directory(path),
        )
        named = re.findall(r'"((?:\\.|[^"\\])*)"', self.text(path))
        found: Edges = set()
        for name in named:
            for base in (_directory(path), crate):
                found |= {_normal(base, name.lstrip("/"))} & self._files
        return found


def _inspects(path: str) -> bool:
    return any(fnmatchcase(path, pattern) for pattern in INSPECTORS)


def _is_runner(path: str) -> bool:
    return bool(re.fullmatch(r"frontend/playwright\.[\w.-]*config\.ts", path))


def _package(path: str) -> str:
    """The directory whose commands run a file."""
    return next(root for root in WORKING_DIRECTORIES if path.startswith(root))


def _directory(path: str) -> str:
    return posixpath.dirname(path)


def _python_place(node: ast.AST, names: dict[str, str], path: str) -> str | None:
    """The place in the checkout an expression names, or None when it starts elsewhere."""
    match node:
        case ast.Name(id="__file__"):
            return path
        case ast.Name(id=name):
            return names.get(name)
        case ast.BinOp(left=left, op=ast.Div(), right=ast.Constant(value=str(text))):
            base = _python_place(left, names, path)
            return None if base is None else _normal(base, text)
        case ast.Call(func=ast.Name(id="Path" | "str"), args=[inner]):
            return _python_place(inner, names, path)
        case ast.Call(func=ast.Attribute(value=inner, attr="resolve" | "absolute")):
            return _python_place(inner, names, path)
        case ast.Call(
            func=ast.Attribute(value=inner, attr="with_name"),
            args=[ast.Constant(value=str(text))],
        ):
            base = _python_place(inner, names, path)
            return None if base is None else _normal(_directory(base), text)
        case ast.Call(func=ast.Attribute(value=inner, attr="joinpath"), args=parts):
            base = _python_place(inner, names, path)
            texts = [part.value for part in parts if isinstance(part, ast.Constant)]
            return None if base is None else _normal(base, *map(str, texts))
        case ast.Attribute(value=inner, attr="parent"):
            base = _python_place(inner, names, path)
            return None if base is None else _directory(base)
        case ast.Subscript(
            value=ast.Attribute(value=inner, attr="parents"),
            slice=ast.Constant(value=int(level)),
        ):
            base = _python_place(inner, names, path)
            for _ in range(level + 1 if base is not None else 0):
                base = _directory(base or "")
            return base
    return None


def _python_tail(node: ast.BinOp) -> str | None:
    """The constant end of a path whose start is not known here."""
    parts: list[str] = []
    current: ast.AST = node
    while isinstance(current, ast.BinOp) and isinstance(current.op, ast.Div):
        if not isinstance(current.right, ast.Constant):
            break
        parts.insert(0, str(current.right.value))
        current = current.left
    return "/".join(parts) or None


def _arguments(source: str) -> list[str]:
    """The arguments of the call whose opening parenthesis comes just before."""
    depth, start, found = 0, 0, []
    index = 0
    while index < len(source):
        if text := TOKEN.match(source, index):
            index = text.end()
            continue
        letter = source[index]
        if letter in ")]}" and depth == 0:
            return [part for part in [*found, source[start:index]] if part.strip()]
        depth += (letter in "([{") - (letter in ")]}")
        if letter == "," and depth == 0:
            found.append(source[start:index])
            start = index + 1
        index += 1
    return []


def _script_place(source: str, names: dict[str, str], path: str) -> str | None:
    """The place in the checkout an expression starts with, or None."""
    source = source.lstrip()
    if re.match(r"(?:import\.meta\.dirname|__dirname)\b", source):
        return _directory(path)
    if re.match(r"import\.meta\.url\b", source):
        return path
    if re.match(r"process\.cwd\(\)", source):
        return path.split("/")[0]
    if call := re.match(r"(?:path\.)?(join|resolve)\(", source):
        first, *rest = _arguments(source[call.end() :]) or [""]
        base = _script_place(first, names, path)
        if base is None and call[1] == "resolve":
            base = path.split("/")[0] if (text := _plain(first)) else None
            base = _normal(base, text) if base is not None and text else None
        for part in rest:
            text = _plain(part)
            if base is None or text is None:
                return None
            base = _normal(base, text)
        return base
    if call := re.match(r"(?:path\.)?dirname\(", source):
        inner = _script_place(source[call.end() :], names, path)
        return None if inner is None else _directory(inner)
    if call := re.match(r"(?:fileURLToPath|readFileSync)\(", source):
        return _script_place(source[call.end() :], names, path)
    if call := re.match(r"new URL\(", source):
        parts = _arguments(source[call.end() :])
        if (
            len(parts) == 2
            and "import.meta.url" in parts[1]
            and (text := _plain(parts[0]))
        ):
            return _normal(_directory(path), text)
        return None
    if template := re.match(r"`\$\{([^}]+)\}/([^`$]*)`", source):
        base = _script_place(template[1], names, path)
        return None if base is None else _normal(base, template[2])
    if name := re.match(r"(\w+)\b(?!\()", source):
        return names.get(name[1])
    return None


def _plain(source: str) -> str | None:
    text = re.fullmatch(r"""\s*["'`]([^"'`$]*)["'`]\s*""", source)
    return text[1] if text else None
