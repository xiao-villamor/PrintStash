"""Keeping `printstash-core` a library rather than part of the application.

`printstash-core` holds the logic that has no business knowing about FastAPI, a
database, or a cloud SDK: G-code parsing, mesh rasterising, URL safety, provider
wire clients. That boundary is what makes the package testable in isolation and
installable without the application's dependency tree — and it is the kind of
boundary that erodes one convenient import at a time.

An `import app...` inside it would not fail any other test. It would simply make
the package depend on the application, and the coupling would be discovered much
later by whoever tried to reuse it.

So this walks the AST of every module and asserts the forbidden roots are absent,
with a narrower list for the testkit (which may know about FastAPI, since it
serves fakes over HTTP) and a check that the runtime package declares no
*mandatory* dependency on the optional infrastructure ones.
"""

from __future__ import annotations

import ast
import unicodedata
from pathlib import Path

import pytest

from scripts.architecture import imports, module_name
from tests.paths import BACKEND_DIR, CORE_PACKAGE_ROOT

CORE_ROOT = CORE_PACKAGE_ROOT
RUNTIME_ROOT = CORE_ROOT / "src" / "printstash_core"
TESTKIT_ROOT = CORE_ROOT / "src" / "printstash_core_testkit"
FORBIDDEN_ROOTS = {
    "app",
    "fastapi",
    "sqlmodel",
    "sqlalchemy",
    "boto3",
    "stripe",
    "workos",
    "psycopg",
    "asyncpg",
    "aiosqlite",
    "pymysql",
    "mysql",
    "sqlite3",
}
TESTKIT_FORBIDDEN_ROOTS = FORBIDDEN_ROOTS - {"fastapi"}


def _package_imports(source_path: Path, root: Path = CORE_ROOT / "src") -> set[str]:
    dependencies = imports(
        source_path.read_text(encoding="utf-8"),
        module_name(source_path, root),
        package=source_path.name == "__init__.py",
        filename=str(source_path),
    )
    return {entry.target.partition(".")[0].lower() for entry in dependencies}


class TestImportBoundaries:
    @pytest.mark.parametrize(
        ("source", "expected"),
        [
            ("from app import models", {"app"}),
            ("from .app import models", {"example"}),
            ("import sqlalchemy.orm", {"sqlalchemy"}),
            (
                "import importlib as lib\nlib.import_module('app.db')",
                {"importlib", "app"},
            ),
            (
                "from importlib import import_module as load\ndef run(): return load('sqlmodel')",
                {"importlib", "sqlmodel"},
            ),
            (
                "from importlib import import_module as load\ndef run(load): return load('app')",
                {"importlib"},
            ),
            ("example = 'importlib.import_module(1)'", set()),
        ],
    )
    def test_recognizes_package_dependencies(self, tmp_path, source, expected):
        path = tmp_path / "example" / "commands.py"
        path.parent.mkdir()
        path.write_text(source)
        assert _package_imports(path, tmp_path) == expected

    @pytest.mark.parametrize(
        "source_path",
        sorted(RUNTIME_ROOT.rglob("*.py")),
    )
    def test_core_package_has_no_forbidden_imports(self, source_path: Path) -> None:
        imported_roots = _package_imports(source_path)
        assert imported_roots.isdisjoint(FORBIDDEN_ROOTS)

    @pytest.mark.parametrize("source_path", sorted(TESTKIT_ROOT.rglob("*.py")))
    def test_testkit_has_no_application_or_infrastructure_imports(
        self,
        source_path: Path,
    ) -> None:
        imported_roots = _package_imports(source_path)
        assert imported_roots.isdisjoint(TESTKIT_FORBIDDEN_ROOTS)

    def test_runtime_package_has_no_mandatory_dependencies(self) -> None:
        """The wheel remains importable without any optional integration extras."""
        import tomllib

        metadata = tomllib.loads(
            (CORE_ROOT / "pyproject.toml").read_text(encoding="utf-8")
        )
        assert metadata["project"]["dependencies"] == []


class _ScopedReferences(ast.NodeVisitor):
    def __init__(self) -> None:
        self.names: dict[str, str] = {}
        self.class_outer: dict[str, str] | None = None

    def reference(self, expr: ast.expr) -> str | None:
        if isinstance(expr, ast.Name):
            return self.names.get(expr.id)
        if isinstance(expr, ast.Attribute) and (parent := self.reference(expr.value)):
            return f"{parent}.{expr.attr}"
        return None

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        for alias in node.names:
            name = alias.asname or alias.name
            self.names.pop(name, None)
            if not node.level and node.module:
                self.names[name] = f"{node.module}.{alias.name}"

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            root = alias.name.split(".", 1)[0]
            self.names[alias.asname or root] = alias.name if alias.asname else root

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        outer, enclosing = self.names, self.class_outer
        self.class_outer = outer if enclosing is None else enclosing
        self.names = self.class_outer.copy()
        self.generic_visit(node)
        self.names, self.class_outer = outer, enclosing
        self.names.pop(node.name, None)

    def _visit_scope(
        self, node: ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda
    ) -> None:
        outer, enclosing = self.names, self.class_outer
        for value in (*node.args.defaults, *node.args.kw_defaults):
            if value is not None:
                self.visit(value)
        if not isinstance(node, ast.Lambda):
            outer.pop(node.name, None)
        self.names = (outer if enclosing is None else enclosing).copy()
        self.class_outer = None
        self.visit_body(node)
        self.names, self.class_outer = outer, enclosing

    def visit_body(self, node: ast.AST) -> None:
        self.generic_visit(node)

    def binding(self, value: ast.expr) -> str | None:
        return self.reference(value)

    def visit_Assign(self, node: ast.Assign | ast.AnnAssign) -> None:
        binding = self.binding(node.value) if node.value is not None else None
        if node.value is not None:
            self.visit(node.value)
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        for target in targets:
            self.visit(target)
            if binding and isinstance(target, ast.Name):
                self.names[target.id] = binding
        if isinstance(node, ast.AnnAssign):
            self.visit(node.annotation)

    visit_AnnAssign = visit_Assign

    visit_FunctionDef = visit_AsyncFunctionDef = visit_Lambda = _visit_scope

    def visit_arguments(self, node: ast.arguments) -> None:
        for arg in (
            *node.posonlyargs,
            *node.args,
            node.vararg,
            *node.kwonlyargs,
            node.kwarg,
        ):
            if arg is not None:
                self.visit(arg)

    def visit_arg(self, node: ast.arg) -> None:
        self.names.pop(node.arg, None)
        self.generic_visit(node)

    def visit_Name(self, node: ast.Name) -> None:
        if isinstance(node.ctx, (ast.Store, ast.Del)):
            self.names.pop(node.id, None)

    def _comprehension(
        self, node: ast.ListComp | ast.SetComp | ast.DictComp | ast.GeneratorExp
    ) -> None:
        outer = self.names.copy()
        for generator in node.generators:
            self.visit(generator.iter)
            self.visit(generator.target)
            for condition in generator.ifs:
                self.visit(condition)
        if isinstance(node, ast.DictComp):
            self.visit(node.key)
            self.visit(node.value)
        else:
            self.visit(node.elt)
        self.names = outer

    visit_ListComp = visit_SetComp = visit_DictComp = visit_GeneratorExp = (
        _comprehension
    )


class _DeleteFilters(_ScopedReferences):
    def __init__(self) -> None:
        super().__init__()
        self.lines: list[int] = []

    def deleted_at(self, expr: ast.expr) -> bool:
        if isinstance(expr, ast.Call) and len(expr.args) == 1:
            func = expr.func
            if (
                self.reference(func) == "sqlmodel.col"
                or (isinstance(func, ast.Name) and func.id == "col")
                or (isinstance(func, ast.Attribute) and func.attr == "col")
            ):
                expr = expr.args[0]
        if isinstance(expr, ast.Name):
            return expr.id == "deleted_at" or self.names.get(expr.id) == "<deleted_at>"
        return isinstance(expr, ast.Attribute) and expr.attr == "deleted_at"

    def is_null(self, expr: ast.expr) -> bool:
        if isinstance(expr, ast.Name):
            return self.names.get(expr.id) == "<null>"
        if isinstance(expr, ast.Constant):
            return expr.value is None
        return (
            isinstance(expr, ast.Call)
            and not expr.args
            and not expr.keywords
            and self.reference(expr.func)
            in {
                "sqlalchemy.null",
                "sqlalchemy.sql.null",
                "sqlalchemy.sql.expression.null",
            }
        )

    def binding(self, value: ast.expr) -> str | None:
        if self.deleted_at(value):
            return "<deleted_at>"
        if self.is_null(value):
            return "<null>"
        return self.reference(value)

    def compares_with_null(self, left: ast.expr, right: ast.expr) -> bool:
        return (self.deleted_at(left) and self.is_null(right)) or (
            self.deleted_at(right) and self.is_null(left)
        )

    def null_keyword(self, keyword: ast.keyword) -> bool:
        if keyword.arg is not None:
            return keyword.arg == "deleted_at" and self.is_null(keyword.value)
        if isinstance(keyword.value, ast.Dict):
            return any(
                isinstance(key, ast.Constant)
                and key.value == "deleted_at"
                and self.is_null(value)
                for key, value in zip(
                    keyword.value.keys, keyword.value.values, strict=True
                )
            )
        return False

    def visit_Call(self, node: ast.Call) -> None:
        if (
            isinstance(node.func, ast.Attribute)
            and node.func.attr == "filter_by"
            and any(map(self.null_keyword, node.keywords))
        ):
            self.lines.append(node.lineno)
        if (
            isinstance(node.func, ast.Attribute)
            and node.func.attr
            in {
                "is_",
                "is_not",
                "isnot",
                "is_distinct_from",
                "is_not_distinct_from",
                "isnot_distinct_from",
            }
            and len(node.args) == 1
            and self.compares_with_null(node.func.value, node.args[0])
        ):
            self.lines.append(node.lineno)
        self.generic_visit(node)

    def visit_Compare(self, node: ast.Compare) -> None:
        match node:
            case ast.Compare(
                left=left, ops=[ast.Eq() | ast.NotEq()], comparators=[right]
            ):
                if self.compares_with_null(left, right):
                    self.lines.append(node.lineno)
        self.generic_visit(node)


def _manual_delete_filters(source: str) -> list[int]:
    if "deleted_at" not in source:
        return []
    filters = _DeleteFilters()
    filters.visit(ast.parse(source))
    return sorted(filters.lines)


class TestSoftDeleteScopes:
    """Soft-delete filtering goes through `app.db.scopes`, never spelled out by hand.

    `live()` and `trashed()` are the single place the rule lives. A query that writes
    `deleted_at.is_(None)` itself is a query that will not follow when the rule
    changes — and there is more to it than one column: `CONTEXT.md` makes live/trashed
    binding vocabulary, and the scopes are its only implementation.

    Two of these had drifted into `app/api/v1/admin.py`. Both were correct on the day
    they were written, which is exactly why a guard is worth more than a review.
    """

    @pytest.mark.parametrize(
        "expression",
        [
            "User.deleted_at.is_(None)",
            "col(Printer.deleted_at).is_(None)",
            "sqlmodel.col(job.deleted_at).is_not(None)",
            "column(File.deleted_at).isnot(None)",
            "Model.deleted_at == None",
            "Model.deleted_at == null()",
            "empty() != renamed",
            "col(Model.deleted_at).is_(sa.null())",
            "renamed.is_not(sa.sql.null())",
            "missing() == Model.deleted_at",
            "Model.deleted_at != absent",
            "col(PrintJob.deleted_at).is_not_distinct_from(None)",
            "select(PrintJob).filter_by(deleted_at=None)",
            "session.query(Model).filter_by(id=1, deleted_at=absent)",
            "query.filter_by(deleted_at=sa.null())",
            "query.filter_by(**{'deleted_at': None})",
            "renamed.isnot_distinct_from(absent)",
            "sa.null().is_distinct_from(column(Model.deleted_at))",
            "empty().is_not_distinct_from(renamed)",
            "col(Model.deleted_at).is_distinct_from(sa.null())",
            "deleted_at.is_(None)",
            "deleted_at == None",
            "renamed.is_not(None)",
            "None != col(Model.deleted_at)",
            "col(\n Model.deleted_at\n).is_( None )",
        ],
    )
    def test_detects_handwritten_scope(self, expression: str) -> None:
        source = (
            "from sqlalchemy import null, null as empty\n"
            "import sqlalchemy as sa\n"
            "missing = sa.null\n"
            "absent = empty()\n"
            "from sqlmodel import col as column\n"
            "deleted_at = col(Model.deleted_at)\n"
            "renamed = column(File.deleted_at)\n"
            f"query.where({expression})"
        )
        assert _manual_delete_filters(source) == [8]

    def test_checks_a_filter_before_rebinding_the_column(self) -> None:
        source = "field = col(Model.deleted_at)\nfield = field.is_(None)"
        assert _manual_delete_filters(source) == [2]

    @pytest.mark.parametrize(
        "expression",
        [
            "live(User)",
            "query.filter_by(created_at=None)",
            "query.filter_by(deleted_at=timestamp)",
            "query.filter_by(**{'created_at': None})",
            "User(deleted_at=None)",
            "from sqlalchemy import null\nnull = other\nModel.deleted_at != null()",
            "from sqlalchemy import null\n[Model.deleted_at == null() for null in funcs]",
            "from other import null\nModel.deleted_at == null()",
            "from sqlalchemy import null\ndef query(null): return Model.deleted_at == null()",
            "import sqlalchemy as sa\nsa = other\nModel.deleted_at.is_(sa.null())",
            "from sqlalchemy import null\nModel.created_at.is_not(null())",
            "field = col(User.deleted_at)\nfield = col(User.id)\nfield.is_(None)",
            "def a(): field = col(User.deleted_at)\ndef b(field): field.is_(None)",
            "trashed(job)",
            "record.deleted_at is None",
            "Model.created_at.is_not_distinct_from(None)",
            "Model.deleted_at.is_distinct_from(timestamp)",
            "from other import null\nnull().is_not_distinct_from(Model.deleted_at)",
            "col(Model.deleted_at) <= cutoff",
            "col(Model.created_at).is_(None)",
            "col(Model.deleted_at).is_(other)",
            "# Model.deleted_at.is_(None)",
            "'col(User.deleted_at).is_(None)'",
        ],
    )
    def test_allows_other_predicates(self, expression: str) -> None:
        assert _manual_delete_filters(expression) == []

    def test_no_production_module_filters_soft_deletes_by_hand(self) -> None:
        offenders = [
            f"{module.relative_to(BACKEND_DIR)}:{line}"
            for module in sorted(APP_ROOT.rglob("*.py"))
            if module != APP_ROOT / "db/scopes.py"
            for line in _manual_delete_filters(module.read_text(encoding="utf-8"))
        ]

        assert not offenders, (
            "these modules filter soft-deleted rows by hand: "
            + ", ".join(offenders)
            + ". Use `live(Model)` / `trashed(Model)` from app.db.scopes."
        )


APP_ROOT = BACKEND_DIR / "app"
ENGINE_ROOT = APP_ROOT / "runtime" / "engine"
# Long-lived supervisors and request-scoped tasks are not background work: they
# end with their process or request and only ever nudge the engine.
BACKGROUND_TASK_OWNERS = {
    "app/runtime/realtime.py": "the event bus's NOTIFY listener",
    "app/modules/printing/printer_hub.py": "printer connection supervisors",
    "app/modules/sources/library_watcher.py": "folder watchers, which nudge",
    "app/modules/telegram/reader.py": "the bot's long poll, a live connection",
    "app/modules/telegram/frames.py": "a slow camera's frame for the next picture",
    "app/bootstrap/telegram.py": "a request of the bot, which must not be cut",
    "app/api/vault_generation.py": "an admission the request itself awaits",
    "app/api/v1/system.py": "a restart of this API process after the response",
    "app/api/live_access.py": "one WebSocket's reader and access check, ended with it",
}


def _imports_dbos_outside_engine(module: Path, source: str) -> bool:
    if ENGINE_ROOT in module.parents:
        return False
    identifiers = unicodedata.normalize("NFKC", source)
    if "dbos" not in identifiers and "importlib" not in identifiers:
        return False
    dependencies = imports(
        source,
        module_name(module, BACKEND_DIR),
        package=module.name == "__init__.py",
        filename=str(module),
    )
    return any(dep.target.partition(".")[0] == "dbos" for dep in dependencies)


ASYNCIO_SCHEDULERS = {"create_task", "ensure_future"}
SCHEDULER_IMPORTS = {
    f"{module}.{name}"
    for module in ("asyncio", "asyncio.tasks")
    for name in ASYNCIO_SCHEDULERS
} | {
    "fastapi.BackgroundTasks",
    "fastapi.background.BackgroundTasks",
    "starlette.background.BackgroundTasks",
}


def _continues_here(node: ast.AST) -> bool:
    if isinstance(node, ast.Continue):
        return True
    if isinstance(node, (ast.For, ast.AsyncFor, ast.While)):
        return any(_continues_here(stmt) for stmt in node.orelse)
    return any(_continues_here(child) for child in ast.iter_child_nodes(node))


def _worker_loop(node: ast.While) -> bool:
    condition = node.test
    if isinstance(condition, ast.UnaryOp) and isinstance(condition.op, ast.Not):
        condition = condition.operand
        names = {
            "is_set",
            "is_stopping",
            "stopping",
            "should_stop",
            "shutdown_requested",
            "stopped",
            "is_stopped",
            "closed",
            "is_closed",
        }
    else:
        names = {"running", "is_running", "should_run", "keep_running"}
    if (
        isinstance(condition, ast.Call)
        and not condition.args
        and not condition.keywords
    ):
        condition = condition.func
    match condition:
        case ast.Name(id=name) | ast.Attribute(attr=name):
            if name.lstrip("_") not in names:
                return False
        case ast.Constant(value=True) if condition is node.test:
            pass
        case _:
            return False
    for statement in node.body:
        if isinstance(statement, (ast.Break, ast.Return, ast.Raise)):
            return False
        if _continues_here(statement):
            return True
    return True


class _SchedulerReferences(_ScopedReferences):
    def __init__(self) -> None:
        super().__init__()
        self.in_worker_loop = False
        self.found = False

    def visit_body(self, node: ast.AST) -> None:
        outer = self.in_worker_loop
        self.in_worker_loop = False
        self.generic_visit(node)
        self.in_worker_loop = outer

    def visit_While(self, node: ast.While) -> None:
        self.visit(node.test)
        outer = self.in_worker_loop
        self.in_worker_loop = outer or _worker_loop(node)
        for statement in node.body:
            self.visit(statement)
        self.in_worker_loop = outer
        for statement in node.orelse:
            self.visit(statement)

    def _is_to_thread(self, expr: ast.expr) -> bool:
        return self.reference(expr) in {
            "asyncio.to_thread",
            "asyncio.threads.to_thread",
        }

    def _thread_result(self, value: ast.expr) -> bool:
        if isinstance(value, ast.Name):
            return self.names.get(value.id) == "<thread_result>"
        return isinstance(value, ast.Call) and self._is_to_thread(value.func)

    def binding(self, value: ast.expr) -> str | None:
        return (
            "<thread_result>" if self._thread_result(value) else self.reference(value)
        )

    def _awaits_thread(self, value: ast.expr) -> bool:
        if self._thread_result(value):
            return True
        return isinstance(value, ast.Call) and (
            any(map(self._awaits_thread, value.args))
            or any(self._awaits_thread(kw.value) for kw in value.keywords)
        )

    def visit_Await(self, node: ast.Await) -> None:
        if self.in_worker_loop and self._awaits_thread(node.value):
            self.found = True
        self.generic_visit(node)

    def visit_Name(self, node: ast.Name) -> None:
        if isinstance(node.ctx, ast.Load) and (
            self.names.get(node.id) in SCHEDULER_IMPORTS
            or (node.id == "BackgroundTasks" and node.id not in self.names)
        ):
            self.found = True
        super().visit_Name(node)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if (
            node.attr in ASYNCIO_SCHEDULERS
            or node.attr == "add_task"
            or self.reference(node) in SCHEDULER_IMPORTS
        ):
            self.found = True
        self.generic_visit(node)


def _schedules_work(tree: ast.AST) -> bool:
    references = _SchedulerReferences()
    references.visit(tree)
    return references.found


class TestBackgroundWorkBoundaries:
    """Background work goes through the ``JobEngine`` port, and only its adapter knows DBOS.

    A job hand-rolled with ``asyncio.create_task`` or ``BackgroundTasks`` is lost
    on a restart, invisible to the Jobs API, runs outside every lane's
    concurrency and is never reconciled. And a module that imports ``dbos``
    directly ties itself to one engine, so the inline test engine no longer
    stands in for it.
    """

    @pytest.mark.parametrize(
        "source",
        [
            "import dbos",
            "from dbos import DBOS",
            "import importlib\nimportlib.import_module('dbos')",
            "import importlib as lib\nlib.import_module('dbos.runtime')",
            "from importlib import import_module as load\nload(name='dbos')",
            "def run():\n"
            "    def call(): return load('dbos')\n"
            "    callback = call\n"
            "    from importlib import import_module as load\n"
            "    return callback()",
        ],
    )
    def test_rejects_dbos_imports_outside_the_engine(self, source: str) -> None:
        assert _imports_dbos_outside_engine(APP_ROOT / "main.py", source)

    @pytest.mark.parametrize(
        ("module", "source"),
        [
            (
                ENGINE_ROOT / "adapter.py",
                "import importlib\nimportlib.import_module('dbos')",
            ),
            (APP_ROOT / "main.py", "import importlib\nrecord('dbos')"),
            (
                APP_ROOT / "main.py",
                "from other import import_module\nimport_module('dbos')",
            ),
        ],
    )
    def test_allows_legitimate_dbos_references(self, module: Path, source: str) -> None:
        assert not _imports_dbos_outside_engine(module, source)

    def test_only_the_engine_adapter_imports_dbos(self) -> None:
        offenders = [
            str(module.relative_to(BACKEND_DIR))
            for module in sorted(APP_ROOT.rglob("*.py"))
            if _imports_dbos_outside_engine(module, module.read_text(encoding="utf-8"))
        ]

        assert not offenders, f"dbos imported outside app/runtime/engine: {offenders}"

    def test_the_core_library_knows_no_engine(self) -> None:
        offenders = [
            str(module)
            for module in sorted(RUNTIME_ROOT.rglob("*.py"))
            if _imports_dbos_outside_engine(module, module.read_text(encoding="utf-8"))
        ]

        assert not offenders

    def test_no_module_schedules_work_behind_the_engines_back(self) -> None:
        offenders = [
            path
            for module in sorted(APP_ROOT.rglob("*.py"))
            if (path := str(module.relative_to(BACKEND_DIR)))
            not in BACKGROUND_TASK_OWNERS
            and _schedules_work(ast.parse(module.read_text(encoding="utf-8")))
        ]

        assert not offenders, (
            "background work must be a job definition run by the JobEngine, not "
            f"create_task/ensure_future/BackgroundTasks or to_thread worker loops: {offenders}"
        )

    def test_every_listed_owner_still_needs_its_exception(self) -> None:
        # An exception that outlived its reason is how the list grows quietly.
        stale = [
            path
            for path in BACKGROUND_TASK_OWNERS
            if not _schedules_work(
                ast.parse((BACKEND_DIR / path).read_text(encoding="utf-8"))
            )
        ]

        assert not stale

    @pytest.mark.parametrize(
        ("source", "schedules"),
        [
            pytest.param("asyncio.create_task(work())", True, id="create-task"),
            pytest.param("loop.ensure_future(work())", True, id="ensure-future"),
            pytest.param(
                "import asyncio as aio\naio.create_task(work())",
                True,
                id="qualified-alias",
            ),
            pytest.param(
                "from asyncio import create_task\ncreate_task(work())",
                True,
                id="named-task",
            ),
            pytest.param(
                "from asyncio import ensure_future\nensure_future(work())",
                True,
                id="named-future",
            ),
            pytest.param(
                "from asyncio import create_task as spawn\n"
                "async def route(): spawn(work())",
                True,
                id="renamed-task",
            ),
            pytest.param(
                "def outer():\n"
                "    from asyncio import ensure_future as spawn\n"
                "    def inner(): spawn(work())",
                True,
                id="local-closure",
            ),
            pytest.param(
                "from asyncio import create_task as spawn\n"
                "def route(spawn): spawn(work())",
                False,
                id="parameter",
            ),
            pytest.param(
                "from asyncio import ensure_future\n"
                "def route():\n"
                "    def ensure_future(value): return value\n"
                "    ensure_future(work())",
                False,
                id="local-function",
            ),
            pytest.param(
                "from asyncio import create_task\n"
                "def route():\n"
                "    create_task = record\n"
                "    create_task(work())",
                False,
                id="local-assignment",
            ),
            pytest.param(
                "from asyncio import create_task\n"
                "def route():\n    from tracker import create_task\n    create_task(work())",
                False,
                id="unrelated-import",
            ),
            pytest.param(
                "def route(tasks: BackgroundTasks): pass", True, id="background-tasks"
            ),
            pytest.param(
                "from fastapi import BackgroundTasks as Tasks\n"
                "def route(tasks: Tasks): pass",
                True,
                id="background-tasks-renamed",
            ),
            pytest.param(
                "from starlette.background import BackgroundTasks as Tasks\n"
                "tasks = Tasks()",
                True,
                id="background-tasks-starlette",
            ),
            pytest.param(
                "import fastapi as api\ndef route(tasks: api.BackgroundTasks): pass",
                True,
                id="background-tasks-qualified",
            ),
            pytest.param(
                "from other import BackgroundTasks as Tasks\ntasks = Tasks()",
                False,
                id="background-tasks-unrelated",
            ),
            pytest.param(
                "from other import BackgroundTasks\ntasks = BackgroundTasks()",
                False,
                id="background-tasks-other-module",
            ),
            pytest.param(
                "from fastapi import BackgroundTasks as Tasks\n"
                "def route(Tasks): return Tasks()",
                False,
                id="background-tasks-shadowed",
            ),
            pytest.param(
                "def other():\n    from asyncio import create_task as spawn\n"
                "def route(): spawn(work())",
                False,
                id="sibling-scope",
            ),
            pytest.param(
                "from asyncio import create_task as spawn\nsubmit = spawn",
                True,
                id="bound-reference",
            ),
            pytest.param(
                "from asyncio.tasks import create_task as spawn\nspawn(work())",
                True,
                id="asyncio-tasks",
            ),
            pytest.param(
                "from asyncio import create_task as spawn\n"
                "def route():\n    [spawn() for spawn in items]\n    spawn(work())",
                True,
                id="comprehension-does-not-leak",
            ),
            pytest.param(
                "from asyncio import create_task as spawn\n"
                "def route(): return [spawn() for spawn in items]",
                False,
                id="shadowed-inside-comprehension",
            ),
            pytest.param(
                "from asyncio import create_task as spawn\n"
                "def route(spawn=spawn): spawn(work())",
                True,
                id="parameter-default",
            ),
            pytest.param(
                "from asyncio import ensure_future as spawn\n"
                "def route(*, spawn=spawn): spawn(work())",
                True,
                id="keyword-default",
            ),
            pytest.param("tasks.add_task(work)", True, id="add-task"),
            pytest.param("asyncio.to_thread(work)", False, id="to-thread"),
            pytest.param(
                "async def route(): await asyncio.to_thread(work)",
                False,
                id="awaited-thread",
            ),
            pytest.param(
                "import asyncio\n"
                "async def worker():\n"
                "    while True:\n"
                "        await asyncio.to_thread(process_next_job)",
                True,
                id="unbounded-thread-worker",
            ),
            pytest.param(
                "import asyncio\n"
                "async def worker():\n"
                "    while True:\n"
                "        await asyncio.to_thread(work)\n"
                "        if more(): continue\n"
                "        break",
                True,
                id="worker-can-continue",
            ),
            pytest.param(
                "import asyncio\n"
                "async def worker():\n"
                "    while True: await asyncio.gather(asyncio.to_thread(work))",
                True,
                id="worker-gather",
            ),
            pytest.param(
                "import asyncio\n"
                "async def worker():\n"
                "    while True:\n"
                "        pending = asyncio.to_thread(work)\n"
                "        await pending",
                True,
                id="worker-pending-thread",
            ),
            pytest.param(
                "from asyncio import to_thread as offload\n"
                "async def worker():\n"
                "    while True:\n"
                "        pending = offload(work)\n"
                "        await gather(pending)",
                True,
                id="worker-pending-gather",
            ),
            pytest.param(
                "import asyncio\n"
                "async def worker():\n"
                "    while True:\n"
                "        pending = asyncio.to_thread(work)\n"
                "        pending = other()\n"
                "        await pending",
                False,
                id="worker-pending-rebound",
            ),
            pytest.param(
                "import asyncio\n"
                "async def once():\n"
                "    pending = asyncio.to_thread(work)\n"
                "    return await pending",
                False,
                id="worker-pending-once",
            ),
            pytest.param(
                "import asyncio\n"
                "async def worker(stop):\n"
                "    while not stop.is_set(): await asyncio.to_thread(work)",
                True,
                id="worker-stop-event",
            ),
            pytest.param(
                "import asyncio\n"
                "async def worker():\n"
                "    while running(): await asyncio.to_thread(drain)",
                True,
                id="worker-running-predicate",
            ),
            pytest.param(
                "import asyncio\nasync def worker():\n"
                "    while not shutdown_requested(): await asyncio.to_thread(take_next_job)",
                True,
                id="worker-shutdown-requested",
            ),
            pytest.param(
                "import asyncio\nasync def worker():\n"
                "    while keep_running(): await asyncio.to_thread(take_next_job)",
                True,
                id="worker-keep-running",
            ),
            pytest.param(
                "import asyncio\nasync def worker():\n"
                "    while True: await asyncio.shield("
                "asyncio.wait_for(asyncio.to_thread(take_next_job), timeout=1))",
                True,
                id="worker-nested-shield",
            ),
            pytest.param(
                "import asyncio as aio\nasync def worker(self):\n"
                "    while not self._shutdown_requested():\n"
                "        pending = aio.to_thread(take_next_job)\n"
                "        await aio.wait_for(fut=aio.shield(pending), timeout=1)",
                True,
                id="worker-nested-pending",
            ),
            pytest.param(
                "import asyncio\nasync def route(items):\n"
                "    while items: await asyncio.shield("
                "asyncio.wait_for(asyncio.to_thread(items.pop), timeout=1))",
                False,
                id="bounded-nested-thread",
            ),
            pytest.param(
                "import asyncio\nasync def route():\n"
                "    while keep_running(): return await asyncio.shield("
                "asyncio.wait_for(asyncio.to_thread(read), timeout=1))",
                False,
                id="foreground-nested-thread",
            ),
            pytest.param(
                "from asyncio import to_thread as offload\n"
                "async def worker(service):\n"
                "    while not service.is_stopping(): await offload(drain)",
                True,
                id="worker-stopping-predicate",
            ),
            pytest.param(
                "import asyncio\n"
                "async def worker(self):\n"
                "    while not self._stopping: await asyncio.to_thread(self.take_next_job)",
                True,
                id="worker-flag-_stopping",
            ),
            pytest.param(
                "import asyncio\n"
                "async def worker(self):\n"
                "    while not self.stopped: await asyncio.to_thread(self.take_next_job)",
                True,
                id="worker-flag-stopped",
            ),
            pytest.param(
                "import asyncio\n"
                "async def worker(self):\n"
                "    while not self.closed: await asyncio.to_thread(self.take_next_job)",
                True,
                id="worker-flag-closed",
            ),
            pytest.param(
                "import asyncio\n"
                "async def worker(self):\n"
                "    while not self.queue.empty(): await asyncio.to_thread(self.take_next_job)",
                False,
                id="worker-flag-queue.empty",
            ),
            pytest.param(
                "import asyncio\n"
                "async def route(reader):\n"
                "    while reader.has_more(): await asyncio.to_thread(reader.advance)",
                False,
                id="request-reader-predicate",
            ),
            pytest.param(
                "import asyncio\n"
                "async def route():\n"
                "    while running(): return await asyncio.to_thread(read)",
                False,
                id="request-predicate-with-return",
            ),
            pytest.param(
                "import asyncio\n"
                "async def once(items):\n"
                "    while True:\n"
                "        for item in items:\n"
                "            if item: continue\n"
                "        return await asyncio.to_thread(work)",
                False,
                id="nested-continue-is-local",
            ),
            pytest.param(
                "from asyncio import create_task as spawn\n"
                "class Worker:\n"
                "    spawn = True\n"
                "    async def run(self): return spawn(work())",
                True,
                id="method-skips-class-binding",
            ),
            pytest.param(
                "import asyncio as aio\n"
                "async def worker():\n"
                "    while True: await aio.to_thread(work)",
                True,
                id="thread-module-alias",
            ),
            pytest.param(
                "import asyncio.threads\n"
                "async def worker():\n    while True: await asyncio.threads.to_thread(work)",
                True,
                id="threads-qualified",
            ),
            pytest.param(
                "import asyncio\nasync def worker():\n"
                "    while True: await asyncio.wait_for(fut=asyncio.threads.to_thread(work), timeout=5)",
                True,
                id="threads-keyword",
            ),
            pytest.param(
                "import asyncio\nasync def worker():\n    while True:\n"
                "        pending = asyncio.to_thread(work)\n"
                "        pending = await pending",
                True,
                id="threads-reassignment",
            ),
            pytest.param(
                "import asyncio as aio\n"
                "async def worker():\n    while True: await aio.threads.to_thread(work)",
                True,
                id="threads-root-alias",
            ),
            pytest.param(
                "from asyncio import threads as pool\n"
                "async def worker():\n    while True: await pool.to_thread(work)",
                True,
                id="threads-from-alias",
            ),
            pytest.param(
                "import asyncio.threads as pool\n"
                "async def worker():\n    while True: await pool.to_thread(work)",
                True,
                id="threads-module-alias",
            ),
            pytest.param(
                "from asyncio.threads import to_thread as run\n"
                "async def worker():\n    while True: await run(work)",
                True,
                id="threads-direct-alias",
            ),
            pytest.param(
                "from asyncio import threads as pool\n"
                "async def worker(pool):\n    while True: await pool.to_thread(work)",
                False,
                id="threads-shadowed",
            ),
            pytest.param(
                "import asyncio\n"
                "async def route(items):\n    while items: await asyncio.threads.to_thread(items.pop)",
                False,
                id="threads-bounded",
            ),
            pytest.param(
                "from asyncio import to_thread as offload\n"
                "async def worker():\n"
                "    while True: await offload(work)",
                True,
                id="thread-import-alias",
            ),
            pytest.param(
                "from asyncio import to_thread\n"
                "async def worker():\n"
                "    while True: await to_thread(work)",
                True,
                id="thread-direct-import",
            ),
            pytest.param(
                "import asyncio\n"
                "async def route(items):\n"
                "    for item in items: await asyncio.to_thread(read, item)\n"
                "    while items: await asyncio.to_thread(read, items.pop())",
                False,
                id="bounded-thread-calls",
            ),
            pytest.param(
                "import asyncio\n"
                "async def worker(asyncio):\n"
                "    while True: await asyncio.to_thread(work)",
                False,
                id="shadowed-module",
            ),
            pytest.param(
                "from asyncio import to_thread as offload\n"
                "async def worker(offload):\n"
                "    while True: await offload(work)",
                False,
                id="shadowed-thread-alias",
            ),
            pytest.param(
                "import tracker as asyncio\n"
                "async def worker():\n"
                "    while True: await asyncio.to_thread(work)",
                False,
                id="unrelated-thread-method",
            ),
            pytest.param(
                "import asyncio\n"
                "async def route():\n"
                "    while True:\n"
                "        async def once(): await asyncio.to_thread(work)\n"
                "        return once",
                False,
                id="nested-function-is-not-loop-body",
            ),
            pytest.param(
                "class Worker:\n"
                "    from asyncio import create_task as spawn\n"
                "    async def run(self): return spawn(work())",
                False,
                id="class-import-is-not-method-binding",
            ),
            pytest.param(
                "import asyncio\n"
                "offload = asyncio.to_thread\n"
                "async def worker():\n"
                "    while True: await offload(work)",
                True,
                id="assigned-thread-alias",
            ),
            pytest.param(
                "import asyncio\n"
                "async def once():\n"
                "    while True:\n"
                "        await asyncio.to_thread(work)\n"
                "        break",
                False,
                id="unconditional-loop-exit",
            ),
            pytest.param("nudge('derivatives.mesh')", False, id="nudge"),
        ],
    )
    def test_recognises_what_counts_as_scheduling_work(
        self, source: str, schedules: bool
    ) -> None:
        assert _schedules_work(ast.parse(source)) is schedules
