"""Module boundaries cannot regress through private, deferred or mutual imports.

Owner contracts matter even without a file cycle: two owners that import each
other through unrelated files can no longer change or be tested independently.
"""

import json
import shutil
import subprocess
import sys

import pytest

from scripts.architecture import (
    ONE_WAY_OWNERS,
    check_boundaries,
    cyclic_edges,
    graph_for,
    implicit_api_exports,
    imports,
    inspect,
    module_name,
    outside_private_uses,
    owner,
    violations,
)
from tests.paths import BACKEND_DIR

LIBRARY_READS = (
    "app/modules/library/reads.py",
    "from app.modules.identity.auth import current_user\n",
)

LIBRARY_UPLOADS = (
    "app/modules/library/document_uploads.py",
    "from app.modules.storage.storage_backend.runtime import get_backend\n",
)

BACKUP_DELETION = (
    "app/modules/backups/backup/deletion.py",
    "from app.modules.storage.storage_deletion import process_storage_delete_intents\n",
)


def write_modules(root, *modules):
    for relative, source in modules:
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source)


class TestImports:
    @pytest.mark.parametrize(
        ("source", "kind"),
        [
            (
                "from importlib import import_module\n"
                "m = import_module('app.modules.printing.provider')\nm._helper()",
                "runtime",
            ),
            (
                "import importlib as il\ndef run():\n"
                "    il.import_module('app.modules.printing.provider')._helper()",
                "deferred",
            ),
            (
                "from importlib import import_module as load\nif TYPE_CHECKING:\n"
                "    m = load('app.modules.printing.provider')\n    m._helper()",
                "type",
            ),
            (
                "from importlib import import_module as load\n"
                "m = load(name='app.modules.printing.provider')\nm._helper()",
                "runtime",
            ),
            (
                "import importlib\n"
                "m: object = importlib.import_module('app.modules.printing.provider')\nm._helper()",
                "runtime",
            ),
        ],
        ids=["assigned", "inline", "named-alias", "keyword", "annotated"],
    )
    def test_tracks_literal_import_module(self, source, kind):
        target = "app.modules.printing.provider"
        dependencies = imports(source, "app.modules.library.commands")

        assert {(d.symbol, d.kind) for d in dependencies if d.target == target} == {
            ("", kind),
            ("_helper", kind),
        }
        assert {
            d.private_key for d in outside_private_uses(dependencies, {target})
        } == {"app.modules.library.commands -> app.modules.printing.provider._helper"}

    @pytest.mark.parametrize(
        "source",
        [
            "from other import import_module\nimport_module('app.other')",
            "import other as il\nil.import_module('app.other')",
            "import importlib as il\ndef f(il): il.import_module('app.other')",
            "from importlib import import_module as load\nload = other\nload('app.other')",
            "from importlib import import_module as load\ndef load(name): pass\nload('app.other')",
            "import importlib as il\nclass il: pass\nil.import_module('app.other')",
            "def f(): import importlib as il\nil.import_module('app.other')",
            "if TYPE_CHECKING: import importlib\nimportlib.import_module('app.other')",
            "import importlib\nimportlib.import_module('app.' + name)",
            "import importlib\nimportlib.import_module('.app.other', current)",
            "import importlib\nimportlib.import_module('...app.other', 'app')",
        ],
        ids=[
            "other",
            "object",
            "parameter",
            "rebound",
            "function",
            "class",
            "local",
            "type",
            "computed",
            "computed-package",
            "above-root",
        ],
    )
    def test_ignores_unresolved_import_module(self, source):
        dependencies = imports(source, "app.modules.library.commands")

        assert not {d for d in dependencies if d.target.startswith("app.")}

    def test_records_standalone_import_module(self):
        dependencies = imports(
            "import importlib\ndef run(): importlib.import_module('app.modules.media.native_camera')",
            "app.modules.media.worker_template",
        )

        assert {
            d.kind
            for d in dependencies
            if d.target == "app.modules.media.native_camera"
        } == {"deferred"}

    def test_scopes_import_module_result(self):
        dependencies = imports(
            "import importlib\n"
            "m = importlib.import_module('app.modules.printing.provider')\n"
            "def f(m): m._shadow()\n"
            "def g(): m._helper()\n"
            "m = other()\nm._rebound()",
            "app.modules.library.commands",
        )

        assert violations(dependencies) == {
            "app.modules.library.commands -> app.modules.printing.provider._helper"
        }

    @pytest.mark.parametrize(
        "source",
        [
            "from app.modules.library import operations\noperations.settings.enabled",
            "import app.modules.library.operations as ops\nops.settings.enabled",
            "def run():\n    from app.modules.library import operations\n    return operations.settings.enabled",
            "from app.modules.library.operations import settings",
        ],
        ids=["module", "alias", "deferred", "direct"],
    )
    def test_rejects_an_operations_unexported_dependency(self, source):
        dependencies = imports(source, "app.api.v1.library")
        sources = {
            "app.modules.library.operations": "from app.core.config import settings"
        }

        result = implicit_api_exports(dependencies, sources)

        assert result == {
            "app.api.v1.library -> app.modules.library.operations.settings"
        }

    def test_allows_an_explicit_public_error_contract(self):
        dependencies = imports(
            "from app.modules.library.operations import OperationError",
            "app.api.v1.library",
        )
        sources = {
            "app.modules.library.operations": (
                "from app.core.errors import OperationError\n"
                "__all__ = ['OperationError']"
            )
        }

        result = implicit_api_exports(dependencies, sources)

        assert result == set()

    def test_allows_an_operation_defined_by_its_owner(self):
        dependencies = imports(
            "from app.modules.library import operations\noperations.update()",
            "app.api.v1.library",
        )
        sources = {"app.modules.library.operations": "def update():\n    pass"}

        result = implicit_api_exports(dependencies, sources)

        assert result == set()

    def test_detects_a_deferred_cycle(self):
        dependencies = imports(
            "def run():\n    from app.modules.b import command", "app.modules.a"
        )
        dependencies |= imports("from app.modules.a import run", "app.modules.b")

        cycles = cyclic_edges(
            graph_for(dependencies, {"app.modules.a", "app.modules.b"})
        )

        assert cycles == {
            "app.modules.a -> app.modules.b",
            "app.modules.b -> app.modules.a",
        }

    def test_excludes_type_only_dependencies_from_cycles(self):
        dependencies = imports(
            "if TYPE_CHECKING:\n    from app.modules.b import command", "app.modules.a"
        )
        dependencies |= imports("from app.modules.a import run", "app.modules.b")

        cycles = cyclic_edges(
            graph_for(dependencies, {"app.modules.a", "app.modules.b"})
        )

        assert cycles == set()

    def test_rejects_a_private_cross_module_import(self):
        dependencies = imports(
            "from app.modules.storage.backend import _client",
            "app.modules.library.commands",
        )

        assert violations(dependencies) == {
            "app.modules.library.commands -> app.modules.storage.backend._client"
        }

    def test_allows_private_implementation_inside_its_owner(self):
        dependencies = imports(
            "from app.modules.storage.backend import _client",
            "app.modules.storage.ownership",
        )

        assert violations(dependencies) == set()

    def test_rejects_private_access_through_a_module_alias(self):
        dependencies = imports(
            "from app.modules.storage import backend as store\nstore._client()",
            "app.modules.library.commands",
        )

        assert violations(dependencies) == {
            "app.modules.library.commands -> app.modules.storage.backend._client"
        }

    @pytest.mark.parametrize(
        ("use", "kind"),
        [
            ("(local,) = (store,)\nlocal._client()", "runtime"),
            ("store, local = other, store\nlocal._client()", "runtime"),
            ("(local := store)._client()", "runtime"),
            ("(local := store).public()\nlocal._client()", "runtime"),
            ("enabled and (store := other())\nstore._client()", "runtime"),
            ("enabled or (store := other())\nstore._client()", "runtime"),
            ("(store := other()) if enabled else None\nstore._client()", "runtime"),
            ("local = store\nlocal._client()", "runtime"),
            ("with store._client() as store: pass", "runtime"),
            ("with other() as local: store._client()", "runtime"),
            (
                "from contextlib import suppress\n"
                "with suppress(FileNotFoundError), open('missing') as store: pass\n"
                "store._client()",
                "runtime",
            ),
            (
                "async def f():\n"
                "    from app.modules.storage import backend as store\n"
                "    async with suppressor(), connect() as store: pass\n"
                "    store._client()",
                "deferred",
            ),
            (
                "class C:\n    store = other\n    def f(self): return store._client()",
                "deferred",
            ),
            ("def f():\n    local = store\n    return local._client()", "deferred"),
            ("if TYPE_CHECKING:\n    local = store\n    local._client()", "type"),
            ("def f(store: store._client): return store._shadow()", "deferred"),
            ("def f(store: 'store._client'): return store._shadow()", "type"),
            ("def f() -> 'list[store._client]': ...", "type"),
            ("value: 'store._client'", "type"),
            ("def f(items: list['store._client']): ...", "type"),
            ("value: dict[str, 'store._client']", "type"),
            ("value: Annotated['store._client', 'hint']", "type"),
            ("value: Callable[['store._client'], int]", "type"),
            ("def f(store=store._client()): return store._shadow()", "runtime"),
            ("def f(*, store=store._client()): return store._shadow()", "runtime"),
            ("def f(first, local=store): local._client()", "deferred"),
            ("def f(store=store, /): store._client()", "deferred"),
            ("async def f(*, local=store, required): local._client()", "deferred"),
            ("f = lambda local=store: local._client()", "deferred"),
            (
                "class C:\n    p = store\n    def f(self, local=p): local._client()",
                "deferred",
            ),
            ("if TYPE_CHECKING:\n    def f(local=store): local._client()", "type"),
        ],
        ids=[
            "unpacked",
            "simultaneous",
            "walrus",
            "after-walrus",
            "short-circuit-and",
            "short-circuit-or",
            "conditional-expression",
            "module",
            "with-manager",
            "with-different-binding",
            "with-suppressed-entry",
            "async-with-suppressed-entry",
            "method",
            "function",
            "type",
            "annotation",
            "quoted-parameter",
            "quoted-return",
            "quoted-variable",
            "generic-argument",
            "mapping-value",
            "annotated-type",
            "callable-parameter",
            "default",
            "keyword-default",
            "module-default",
            "same-name-default",
            "keyword-module-default",
            "lambda-default",
            "class-default",
            "type-default",
        ],
    )
    def test_tracks_direct_module_alias(self, use, kind):
        source = f"from app.modules.storage import backend as store\n{use}"

        dependencies = imports(source, "app.modules.library.commands")

        assert violations(dependencies) == {
            "app.modules.library.commands -> app.modules.storage.backend._client"
        }
        assert {d.kind for d in dependencies if d.symbol == "_client"} == {kind}

    @pytest.mark.parametrize(
        "body",
        [
            "from app.modules.storage import backend as store\n"
            "    def call(): return store._value",
            "def call(): return store._value\n"
            "    from app.modules.storage import backend as store",
            "call = lambda: store._value\n"
            "    from app.modules.storage import backend as store",
            "def call():\n"
            "        def inner(): return store._value\n"
            "        return inner()\n"
            "    from app.modules.storage import backend as store",
            "def call(): return store._value\n"
            "    from app.modules.storage import backend as store\n"
            "    call()\n"
            "    store = other",
            "from app.modules.storage import backend as store\n"
            "    def call(saved=store): return saved._value\n"
            "    store = other",
        ],
        ids=[
            "earlier",
            "later",
            "lambda",
            "nested",
            "used-before-replacement",
            "default",
        ],
    )
    def test_tracks_captured_module(self, body):
        source = f"def demo(other):\n    {body}\n    return call()"

        dependencies = imports(source, "app.modules.library.commands")

        assert {(d.target, d.kind) for d in dependencies if d.symbol == "_value"} == {
            ("app.modules.storage.backend", "deferred")
        }

    @pytest.mark.parametrize(
        ("definition", "use"),
        [
            ("def call(store): return store._value", "return call(other)"),
            ("def call(): store = other; return store._value", "return call()"),
            ("def call(): return store._value", "store = other\n    return call()"),
            ("call = lambda: store._value", "store = other\n    return call()"),
        ],
        ids=["parameter", "local", "replaced", "lambda-replaced"],
    )
    def test_ignores_shadowed_capture(self, definition, use):
        source = (
            f"def demo(other):\n    {definition}\n"
            "    from app.modules.storage import backend as store\n"
            f"    {use}"
        )

        dependencies = imports(source, "app.modules.library.commands")

        assert not {d for d in dependencies if d.symbol == "_value"}

    def test_tracks_capture_across_exclusive_branches(self):
        source = (
            "def demo(other, enabled):\n"
            "    from app.modules.storage import backend as store\n"
            "    def call(): return store._value\n"
            "    if enabled:\n"
            "        store = other\n"
            "        return call()\n"
            "    else:\n"
            "        return call()"
        )
        deps = imports(source, "app.modules.library.commands")
        assert {(d.target, d.kind) for d in deps if d.symbol == "_value"} == {
            ("app.modules.storage.backend", "deferred")
        }

    def test_ignores_capture_replaced_before_first_use(self):
        source = (
            "def demo(other):\n"
            "    from app.modules.storage import backend as store\n"
            "    def call(): return store._value\n"
            "    store = other\n"
            "    return call()"
        )

        assert violations(imports(source, "app.modules.library.commands")) == set()

    def test_tracks_qualified_module_default(self):
        source = (
            "import app.modules.storage.backend\n"
            "def f(local=app.modules.storage.backend): return local._client()\n"
            "def g(local=app.modules.storage.backend.options): return local._other()\n"
            "def h(app):\n"
            "    def inner(local=app.modules.storage.backend): return local._shadow()"
        )

        dependencies = imports(source, "app.modules.library.commands")

        assert [(d.target, d.symbol, d.kind) for d in dependencies if d.symbol] == [
            ("app.modules.storage.backend", "_client", "deferred")
        ]

    @pytest.mark.parametrize(
        "use",
        [
            "with other() as store: store._client()",
            "with other() as (store, _): pass\nstore._client()",
            "with other() as store, store._client(): pass",
            "async def f():\n    async with other() as store: store._client()",
            "(store,) = (other(),)\nstore._client()",
            "(store,) = unknown()\nstore._client()",
            "local, *rest = (*values, store)\nlocal._client()",
            "(store := other())._client()\nstore._later()",
            "def f(store): return (local := store)._client()",
            "def f(store): (local,) = (store,); return local._client()",
            "(local,) = (store,)\nlocal.public()",
            "(local := store).public()",
            "def f(store): return store._client()",
            "def f(store, other=store): return store._client()",
            "def f(store=external): return store._client()",
            "def outer(store):\n    def f(local=store): local._client()",
            "def f(local=store): local = other(); local._client()",
            "async def f(store, /): return store._client()",
            "def f(*, store): return store._client()",
            "def f(*store): return store._client()",
            "def f(**store): return store._client()",
            "f = lambda store: store._client()",
            "def f(store):\n    local = store\n    return local._client()",
            "local = store\nlocal = other()\nlocal._client()",
            "local = store\nimport unrelated as local\nlocal._client()",
            "def f(): local = store\ndef g(): return local._client()",
            "class Scope:\n    local = store\nlocal._client()",
            "if TYPE_CHECKING:\n    local = store\nelse:\n    local._client()",
        ],
        ids=[
            "with-binding",
            "with-unpacked",
            "with-next-manager",
            "async-with-binding",
            "unpacked-call",
            "unknown-iterable",
            "starred-source",
            "walrus-reassigned",
            "walrus-parameter",
            "unpacked-parameter",
            "unpacked-public",
            "walrus-public",
            "parameter",
            "required-before-default",
            "unrelated-default",
            "outer-parameter",
            "reassigned-default",
            "positional",
            "keyword",
            "args",
            "kwargs",
            "lambda",
            "parameter-copy",
            "reassigned",
            "reimported",
            "sibling",
            "class",
            "type-branch",
        ],
    )
    def test_ignores_shadowed_module_alias(self, use):
        source = f"from app.modules.storage import backend as store\n{use}"

        assert violations(imports(source, "app.modules.library.commands")) == set()

    @pytest.mark.parametrize(
        "use",
        [
            pytest.param("m = p if flag else q\nm._client()", id="assigned"),
            pytest.param("(p if flag else q)._client()", id="direct"),
            pytest.param("m = p or q\nm._client()", id="or"),
            pytest.param("((flag and p) or q)._client()", id="nested"),
        ],
    )
    def test_tracks_conditional_module_values(self, use):
        source = f"from app.modules.storage import backend as p, capacity as q\n{use}"

        dependencies = imports(source, "app.modules.library.commands")

        assert {(d.target, d.kind) for d in dependencies if d.symbol == "_client"} == {
            ("app.modules.storage.backend", "runtime"),
            ("app.modules.storage.capacity", "runtime"),
        }

    @pytest.mark.parametrize(
        ("use", "kind"),
        [
            pytest.param("m = flag and p\nm._client()", "runtime", id="and"),
            pytest.param(
                "def f(q): return (p if flag else q)._client()",
                "deferred",
                id="shadowed-parameter",
            ),
            pytest.param(
                "(p if flag else consume(p := q))._client()",
                "runtime",
                id="separate-branches",
            ),
            pytest.param(
                "(p or consume(p := q))._client()", "runtime", id="short-circuit"
            ),
        ],
    )
    def test_tracks_only_returned_module_values(self, use, kind):
        source = f"from app.modules.storage import backend as p, capacity as q\n{use}"

        dependencies = imports(source, "app.modules.library.commands")

        assert {(d.target, d.kind) for d in dependencies if d.symbol == "_client"} == {
            ("app.modules.storage.backend", kind)
        }

    @pytest.mark.parametrize(
        "selection",
        [
            pytest.param(
                "from app.modules.storage import backend as p\nm = p if TYPE_CHECKING else q",
                id="bare",
            ),
            pytest.param(
                "from app.modules.storage import backend as p\nm = p if typing.TYPE_CHECKING else q",
                id="qualified",
            ),
            pytest.param(
                "if TYPE_CHECKING:\n    from app.modules.storage import backend as p\nm = p or q",
                id="type-only-operand",
            ),
        ],
    )
    def test_preserves_conditional_value_types(self, selection):
        source = (
            "from app.modules.storage import capacity as q\n"
            f"{selection}\n"
            "state: m._Ledger\n"
            "m._client()"
        )

        dependencies = imports(source, "app.modules.library.commands")

        assert {
            (d.target, d.symbol, d.kind)
            for d in dependencies
            if d.symbol.startswith("_")
        } == {
            ("app.modules.storage.backend", "_Ledger", "type"),
            ("app.modules.storage.capacity", "_Ledger", "runtime"),
            ("app.modules.storage.capacity", "_client", "runtime"),
        }

    @pytest.mark.parametrize(
        "use",
        [
            pytest.param(
                "m = p if flag else q\nm = other()\nm._client()", id="rebound"
            ),
            pytest.param("(first() if p else second())._client()", id="test-only"),
            pytest.param("(p if flag else q).public()", id="public"),
            pytest.param("def f(p, q): return (p or q)._client()", id="shadowed"),
        ],
    )
    def test_ignores_non_private_module_uses(self, use):
        source = f"from app.modules.storage import backend as p, capacity as q\n{use}"

        assert violations(imports(source, "app.modules.library.commands")) == set()

    @pytest.mark.parametrize(
        "use",
        [
            pytest.param("message = 'p._Private'", id="string"),
            pytest.param("value: 'p._Private['", id="invalid"),
            pytest.param("value: Literal['p._Private']", id="literal"),
            pytest.param("value: list[Literal['p._Private']]", id="nested-literal"),
            pytest.param(
                "from typing import Literal as Lit\nvalue: Lit['p._Private']",
                id="alias-literal",
            ),
            pytest.param(
                "value: \"typing.Literal['p._Private']\"", id="quoted-literal"
            ),
            pytest.param("value: Annotated[int, 'p._Private']", id="metadata"),
            pytest.param("value: '1 / 0'", id="never-evaluated"),
        ],
    )
    def test_ignores_annotation_data(self, use):
        source = f"from app.modules.storage import backend as p\n{use}"

        dependencies = imports(source, "app.modules.library.commands")

        assert violations(dependencies) == set()

    def test_detects_private_type_after_guard(self):
        source = (
            "if TYPE_CHECKING:\n"
            "    from app.modules.storage import capacity as storage\n"
            "def f(value: storage._Ledger) -> storage._Reader: ...\n"
            "state: storage._Ledger\n"
            "entry: 'storage._Entry'\n"
            "storage._unbound()"
        )

        dependencies = imports(source, "app.modules.library.commands")

        assert {
            (d.symbol, d.kind) for d in dependencies if d.symbol.startswith("_")
        } == {("_Ledger", "type"), ("_Reader", "type"), ("_Entry", "type")}

    @pytest.mark.parametrize(
        "branches, expected",
        [
            ("if configured:\n    store = alternative()", {"backend"}),
            (
                "if configured:\n    store = alternative()\nelse:\n    store = third()",
                set(),
            ),
            (
                "if configured:\n    from app.modules.storage import capacity as store",
                {"backend", "capacity"},
            ),
        ],
    )
    def test_preserves_conditional_module_binding(self, branches, expected):
        source = f"from app.modules.storage import backend as store\n{branches}\nstore._client()"

        dependencies = imports(source, "app.modules.library.commands")

        assert {
            d.target.rsplit(".", 1)[-1] for d in dependencies if d.symbol == "_client"
        } == expected

    @pytest.mark.parametrize(
        "cases, expected",
        [
            ("case 1: store = local", {"capacity"}),
            ("case _ if ready: store = local", {"capacity"}),
            ("case 1: pass\n    case _: store = local", {"capacity"}),
            ("case 1: store = local\n    case _: store = other", set()),
            ("case store: pass", set()),
            ("case (1 | _) as store: pass", set()),
            ("case store if ready: pass", set()),
            ("case [store]: pass", {"capacity"}),
            (
                "case 1: from app.modules.storage import backend as store\n"
                "    case _: store = local",
                {"backend"},
            ),
        ],
        ids=[
            "no-match",
            "guard-fails",
            "earlier-exit",
            "all-reassigned",
            "capture",
            "irrefutable-alternative",
            "guarded-capture",
            "partial-capture",
            "reimport",
        ],
    )
    def test_tracks_match_exits(self, cases, expected):
        source = (
            "from app.modules.storage import capacity as store\n"
            f"match value:\n    {cases}\n"
            "store._Ledger"
        )

        dependencies = imports(source, "app.modules.library.commands")

        assert {
            d.target.rsplit(".", 1)[-1] for d in dependencies if d.symbol == "_Ledger"
        } == expected

    @pytest.mark.parametrize(
        "pattern",
        ["[store]", "[*store]", "{**store}", "1 as store"],
        ids=["sequence", "star", "mapping", "as"],
    )
    def test_scopes_match_captures(self, pattern):
        source = (
            "from app.modules.storage import capacity as store\n"
            "match store._subject:\n"
            f"    case {pattern} if store._guard: store._local\n"
            "    case store._pattern if store._ready: store._other"
        )

        dependencies = imports(source, "app.modules.library.commands")

        assert {d.symbol for d in dependencies if d.symbol.startswith("_")} == {
            "_subject",
            "_pattern",
            "_ready",
            "_other",
        }

    @pytest.mark.parametrize(
        "use",
        [
            "match store:\n    case store: store._Ledger",
            "match store:\n    case alias if alias._Ledger: pass",
            "[store._Ledger for store in (store,)]",
            "{alias._Ledger for alias in [other, store]}",
            "[alias._Ledger for row in rows for alias in {store}]",
            "for store in (store,): store._Ledger",
        ],
        ids=["same-name", "guard", "tuple", "list", "nested", "loop"],
    )
    def test_tracks_captured_module_values(self, use):
        source = f"from app.modules.storage import capacity as store\n{use}"

        dependencies = imports(source, "app.modules.library.commands")

        assert {d.target for d in dependencies if d.symbol == "_Ledger"} == {
            "app.modules.storage.capacity"
        }

    @pytest.mark.parametrize(
        "expression",
        [
            "[store._Ledger for store in store._items if store._ready]",
            "{store._Ledger for _, *store in store._items}",
            "{store._key: store._Ledger for store in store._items}",
            "(store._Ledger for store in store._items for item in store._nested)",
            "[store._Ledger for item in items for store in store._items]",
            "[item for item in items if store._items]",
            "alias = store\n[alias._items for store in items]",
            "class C:\n    store = local\n    xs = [store._items for x in store._local]",
        ],
        ids=[
            "list",
            "unpacked-set",
            "dict",
            "generator",
            "second-target",
            "free",
            "saved-alias",
            "class",
        ],
    )
    def test_scopes_comprehension_targets(self, expression):
        source = (
            "from app.modules.storage import capacity as store\n"
            f"{expression}\n"
            "store._after"
        )

        dependencies = imports(source, "app.modules.library.commands")

        assert {d.symbol for d in dependencies if d.symbol.startswith("_")} == {
            "_items",
            "_after",
        }

    @pytest.mark.parametrize(
        "loop",
        [
            "for storage in locals_: storage._shadow()",
            "for _, *storage in locals_: storage._shadow()",
            "async for storage in locals_: storage._shadow()",
            "for item in locals_: storage = item",
            "while ready: storage = local",
        ],
        ids=["target", "unpacked", "async", "body", "while"],
    )
    def test_tracks_loop_bindings(self, loop):
        source = (
            "async def f(locals_):\n"
            "    from app.modules.storage import capacity as storage\n"
            f"    {loop}\n"
            "    else: storage._empty()\n"
            "    storage._Ledger\n"
        )

        dependencies = imports(source, "app.modules.library.commands")

        assert {d.symbol for d in dependencies if d.symbol.startswith("_")} == {
            "_empty",
            "_Ledger",
        }

    @pytest.mark.parametrize(
        "body, expected",
        [
            ("for item in items: break\nelse: storage = local", {"_Ledger"}),
            ("for item in items: run()\nelse: storage = local", set()),
            (
                "for item in items:\n    for sub in item: break\nelse: storage = local",
                set(),
            ),
            (
                "try:\n    from app.modules.storage import capacity as storage\n"
                "    run()\nexcept ValueError: saved = storage\n"
                "saved._Ledger",
                {"_Ledger"},
            ),
        ],
    )
    def test_tracks_alternative_exits(self, body, expected):
        if body.startswith("for"):
            body = f"from app.modules.storage import capacity as storage\n{body}\nstorage._Ledger"
        dependencies = imports(body, "app.modules.library.commands")

        assert {d.symbol for d in dependencies if d.symbol == "_Ledger"} == expected

    @pytest.mark.parametrize(
        "branches, expected",
        [
            ("try: run()\nexcept Exception: storage = local", {"_Ledger"}),
            ("try: storage = load()\nexcept Exception: pass", {"_Ledger"}),
            (
                "try: run()\nexcept ValueError: storage = local\n"
                "except TypeError: storage._handler()\nelse: storage._success()",
                {"_handler", "_success", "_Ledger"},
            ),
            (
                "try: run()\nexcept Exception: storage = local\n"
                "finally:\n    storage._cleanup()\n    storage = local",
                {"_cleanup"},
            ),
            ("try: storage = load()\nexcept Exception: storage = local", set()),
            (
                "try: run()\nexcept Exception: storage = local\nelse: storage = local",
                set(),
            ),
            (
                "try: run()\nexcept Exception as storage: storage._shadow()",
                {"_Ledger"},
            ),
            ("try: run()\nexcept* Exception: storage = local", {"_Ledger"}),
        ],
        ids=[
            "success",
            "failure",
            "siblings",
            "finally",
            "both",
            "else",
            "name",
            "group",
        ],
    )
    def test_tracks_try_bindings(self, branches, expected):
        source = (
            "from app.modules.storage import capacity as storage\n"
            f"{branches}\n"
            "storage._Ledger"
        )

        dependencies = imports(source, "app.modules.library.commands")

        assert {d.symbol for d in dependencies if d.symbol.startswith("_")} == expected

    def test_preserves_type_only_branches(self):
        source = (
            "if TYPE_CHECKING:\n"
            "    from app.modules.storage import capacity as storage\n"
            "    try: run()\n"
            "    except Exception: storage = local\n"
            "    for storage in locals_: storage._shadow()\n"
            "state: storage._Ledger\n"
            "storage._runtime()"
        )

        dependencies = imports(source, "app.modules.library.commands")

        assert {
            (d.symbol, d.kind) for d in dependencies if d.symbol.startswith("_")
        } == {("_Ledger", "type")}

    def test_preserves_outer_module_binding(self):
        source = (
            "from app.modules.storage import backend as store\n"
            "def f(store):\n"
            "    import unrelated as store\n"
            "    return store._shadow()\n"
            "def g(): return store._client()\n"
            "store._open()"
        )

        dependencies = imports(source, "app.modules.library.commands")

        assert violations(dependencies) == {
            "app.modules.library.commands -> app.modules.storage.backend._client",
            "app.modules.library.commands -> app.modules.storage.backend._open",
        }

    def test_rejects_private_access_through_a_qualified_import(self):
        dependencies = imports(
            "import app.modules.storage.backend\napp.modules.storage.backend._client()",
            "app.modules.library.commands",
        )

        assert violations(dependencies) == {
            "app.modules.library.commands -> app.modules.storage.backend._client"
        }

    def test_aliases_do_not_leak_between_source_files(self):
        imports("from app.modules.storage import backend as data", "app.api.first")

        dependencies = imports("data._client()", "app.api.second")

        assert violations(dependencies) == set()

    def test_rejects_imports_from_another_owners_private_file(self):
        dependencies = imports(
            "from app.modules.storage._client import connect",
            "app.modules.library.commands",
        )

        assert violations(dependencies) == {
            "app.modules.library.commands -> app.modules.storage._client.connect"
        }

    @pytest.mark.parametrize(
        ("source", "kind"),
        [
            ("from app.modules.library import access", "runtime"),
            ("def run():\n    from app.modules.library import access", "deferred"),
            ("if TYPE_CHECKING:\n    from app.modules.library import access", "type"),
        ],
        ids=["module-level", "function", "type-checking"],
    )
    def test_classifies_how_an_import_executes(self, source, kind):
        dependencies = imports(source, "app.modules.identity.tokens")

        assert {dependency.kind for dependency in dependencies} == {kind}

    def test_resolves_relative_imports(self):
        dependencies = imports("from . import writes", "app.modules.library.reads")
        dependencies |= imports(
            "from .reads import query", "app.modules.library.writes"
        )

        graph = graph_for(
            dependencies, {"app.modules.library.reads", "app.modules.library.writes"}
        )

        assert graph["app.modules.library.reads"] == {"app.modules.library.writes"}

    def test_a_syntax_error_names_its_file(self, tmp_path):
        write_modules(tmp_path, ("app/broken.py", "def run(:\n"))

        with pytest.raises(SyntaxError) as error:
            inspect(tmp_path)

        assert error.value.filename == str(tmp_path / "app/broken.py")


class TestMutualOwnerDependencies:
    @pytest.mark.parametrize(
        ("statement", "kind"),
        [
            ("from app.api.session_cookie import extract_access_token", "runtime"),
            ("def read(): from app.api import session_cookie", "deferred"),
            ("if TYPE_CHECKING: from app import api", "type"),
        ],
    )
    def test_keeps_session_transport_below_api(self, tmp_path, statement, kind):
        write_modules(
            tmp_path,
            (
                "app/api/login.py",
                "from app.core.session_cookie import set_session_cookie",
            ),
            ("app/core/security.py", statement),
        )

        [entry] = inspect(tmp_path)["mutual_owner_dependencies"]

        assert entry.startswith("app.core -> app.api reverses app.api -> app.core")
        assert f"[{kind}]" in entry

    def test_allows_a_one_way_owner_to_serve_its_dependents(self, tmp_path):
        write_modules(
            tmp_path,
            LIBRARY_READS,
            ("app/modules/identity/auth.py", "def current_user():\n    pass\n"),
            ("app/modules/identity/tokens.py", "from app.db.session import get\n"),
        )

        result = inspect(tmp_path)

        assert result["mutual_owner_dependencies"] == []

    @pytest.mark.parametrize(
        ("source", "reference"),
        [
            (
                "from app.modules.library.access import can_read\n",
                "app.modules.library.access.can_read [runtime]",
            ),
            (
                "def run():\n    from app.modules.library.access import can_read\n",
                "app.modules.library.access.can_read [deferred]",
            ),
            (
                "from typing import TYPE_CHECKING\n"
                "if TYPE_CHECKING:\n"
                "    from app.modules.library.access import Reader\n",
                "app.modules.library.access.Reader [type]",
            ),
            (
                "from ..library.access import can_read\n",
                "app.modules.library.access.can_read [runtime]",
            ),
            (
                "import app.modules.library.access as access\n",
                "app.modules.library.access [runtime]",
            ),
            ("from app.modules import library\n", "app.modules.library [runtime]"),
        ],
        ids=["runtime", "deferred", "type-only", "relative", "alias", "package"],
    )
    def test_rejects_a_reverse_dependency_across_distinct_files(
        self, tmp_path, source, reference
    ):
        write_modules(
            tmp_path, LIBRARY_READS, ("app/modules/identity/tokens.py", source)
        )

        result = inspect(tmp_path)

        assert result["mutual_owner_dependencies"] == [
            "app.modules.identity -> app.modules.library reverses "
            "app.modules.library -> app.modules.identity: "
            f"app/modules/identity/tokens.py imports {reference}; "
            "reverse app/modules/library/reads.py imports "
            "app.modules.identity.auth.current_user [runtime]"
        ]

    def test_reports_a_mutual_owner_pair_without_a_file_cycle(self, tmp_path):
        write_modules(
            tmp_path,
            LIBRARY_READS,
            ("app/modules/identity/auth.py", "def current_user():\n    pass\n"),
            ("app/modules/library/access.py", "def can_read():\n    pass\n"),
            (
                "app/modules/identity/tokens.py",
                "from app.modules.library.access import can_read\n",
            ),
        )

        result = inspect(tmp_path)

        assert result["cyclic_dependencies"] == []
        assert len(result["mutual_owner_dependencies"]) == 1

    def test_shows_the_strongest_reverse_evidence(self, tmp_path):
        write_modules(
            tmp_path,
            (
                "app/modules/library/access.py",
                "if TYPE_CHECKING:\n    from app.modules.identity.auth import User\n",
            ),
            (
                "app/modules/library/reads.py",
                "def run():\n    from app.modules.identity.auth import current_user\n",
            ),
            (
                "app/modules/library/writes.py",
                "from app.modules.identity import auth\n",
            ),
            ("app/modules/identity/tokens.py", "from app.modules.library import x\n"),
        )

        [entry] = inspect(tmp_path)["mutual_owner_dependencies"]

        assert entry.endswith(
            "reverse app/modules/library/writes.py "
            "imports app.modules.identity.auth [runtime]"
        )

    @pytest.mark.parametrize(
        ("relative", "dependency", "expected"),
        [
            (
                "app/db/models.py",
                "from app.modules.library.access import Reader\n",
                "app.db -> app.modules.library",
            ),
            (
                "app/core/security.py",
                "def run():\n    from app.modules.library import access\n",
                "app.core -> app.modules.library",
            ),
            (
                "app/core/security.py",
                "from app.modules.storage.files import Store\n",
                "app.core -> app.modules.storage",
            ),
            (
                "app/core/browser_device_auth.py",
                "from app.modules.ingestion.provider_connections import credential_matches\n",
                "app.core -> app.modules.ingestion",
            ),
            (
                "app/runtime/maintenance.py",
                "from app.modules.storage.migration_journal import retains_source\n",
                "app.runtime -> app.modules.storage",
            ),
            (
                "app/schemas/inference.py",
                "from app.modules.inference.endpoint import EndpointParameters\n",
                "app.schemas -> app.modules.inference",
            ),
        ],
        ids=[
            "db-library",
            "core-library",
            "core-storage",
            "core-ingestion",
            "runtime-storage",
            "schemas-inference",
        ],
    )
    def test_rejects_each_declared_reverse_direction(
        self, tmp_path, relative, dependency, expected
    ):
        consumer = expected.rpartition(" -> ")[2].rpartition(".")[2]
        write_modules(
            tmp_path,
            (
                f"app/modules/{consumer}/reads.py",
                "from app.db.session import get\nfrom app.core.config import settings\n"
                "from app.runtime.maintenance import active\n"
                "from app.schemas.inference import EndpointProposal\n",
            ),
            (relative, dependency),
        )

        [entry] = inspect(tmp_path)["mutual_owner_dependencies"]

        assert entry.startswith(f"{expected} reverses ")

    def test_rejects_schema_dependencies_from_models(self, tmp_path):
        write_modules(
            tmp_path,
            ("app/schemas/expenses.py", "from app.db.models import ExpenseCategory"),
            ("app/db/models.py", "from app.schemas.expenses import ExpenseScope"),
        )
        [entry] = inspect(tmp_path)["mutual_owner_dependencies"]
        assert entry.startswith("app.db -> app.schemas reverses app.schemas -> app.db")
        assert "app.schemas.expenses.ExpenseScope [runtime]" in entry

    @pytest.mark.parametrize(
        ("wrapper", "kind"),
        [
            ("{}", "runtime"),
            ("def read():\n    {}", "deferred"),
            ("if TYPE_CHECKING:\n    {}", "type"),
        ],
    )
    @pytest.mark.parametrize(
        ("provider", "consumer", "module", "reference"),
        [
            ("media", "derivatives", "parser", "sliced_reads"),
            ("analytics", "library", "metric_reads", "model_views"),
            ("analytics", "administration", "operational_insights", "runtime_config"),
            ("derivatives", "library", "producers", "volume_metadata"),
            ("inference", "search", "model_cache", "configuration"),
            ("library", "administration", "model_views", "runtime_config"),
            ("printing", "library", "costing", "multipart_models"),
            ("notifications", "administration", "notifications", "runtime_config"),
            ("sources", "administration", "edits", "runtime_config"),
            ("storage", "ingestion", "migration_census", "artifact_uploads"),
            ("work", "ingestion", "jobs", "staging_leases"),
            ("work", "derivatives", "contracts", "kinds"),
            ("work", "administration", "sources", "config_repository"),
        ],
        ids=[
            "media",
            "analytics",
            "analytics-administration",
            "derivatives",
            "inference-search",
            "library-administration",
            "printing",
            "notifications",
            "sources-administration",
            "storage-ingestion",
            "work",
            "work-derivatives",
            "work-administration",
        ],
    )
    def test_rejects_reverse_module_imports(
        self, tmp_path, wrapper, kind, provider, consumer, module, reference
    ):
        write_modules(
            tmp_path,
            (
                f"app/modules/{consumer}/read.py",
                f"from app.modules.{provider} import {module}",
            ),
            (
                f"app/modules/{provider}/policy.py",
                wrapper.format(f"from app.modules.{consumer} import {reference}"),
            ),
        )
        [entry] = inspect(tmp_path)["mutual_owner_dependencies"]
        assert entry.startswith(
            f"app.modules.{provider} -> app.modules.{consumer} reverses "
        )
        assert f"{reference} [{kind}]" in entry

    @pytest.mark.parametrize(
        "arguments",
        [
            "'.library.volume_metadata', 'app.modules'",
            "name='.library.volume_metadata', package='app.modules'",
            "'..library.volume_metadata', package='app.modules.derivatives'",
        ],
    )
    def test_rejects_relative_dynamic_reverse_imports(self, tmp_path, arguments):
        write_modules(
            tmp_path,
            (
                "app/modules/library/read.py",
                "from app.modules.derivatives import facts",
            ),
            (
                "app/modules/derivatives/facts.py",
                f"from importlib import import_module as load\nload({arguments})",
            ),
        )

        [entry] = inspect(tmp_path)["mutual_owner_dependencies"]
        assert entry.startswith(
            "app.modules.derivatives -> app.modules.library reverses "
        )
        assert "app.modules.library.volume_metadata [runtime]" in entry

    @pytest.mark.parametrize(
        "dependent",
        [LIBRARY_UPLOADS, BACKUP_DELETION],
        ids=["library", "backups"],
    )
    def test_allows_an_owner_to_use_storage(self, tmp_path, dependent):
        write_modules(tmp_path, dependent)

        result = inspect(tmp_path)

        assert result["mutual_owner_dependencies"] == []

    @pytest.mark.parametrize(
        ("wrapper", "kind"),
        [
            ("{}", "runtime"),
            ("def read():\n    {}", "deferred"),
            ("if TYPE_CHECKING:\n    {}", "type"),
        ],
        ids=["runtime", "deferred", "type-only"],
    )
    @pytest.mark.parametrize(
        ("dependent", "imported", "evidence"),
        [
            (
                LIBRARY_UPLOADS,
                "app.modules.library.collection_covers",
                "app.modules.storage.storage_backend.runtime.get_backend",
            ),
            (
                BACKUP_DELETION,
                "app.modules.backups.backup.receipt_cleanup",
                "app.modules.storage.storage_deletion.process_storage_delete_intents",
            ),
        ],
        ids=["library", "backups"],
    )
    def test_rejects_storage_imports_back_into_its_dependents(
        self, tmp_path, dependent, imported, evidence, wrapper, kind
    ):
        package, _, module = imported.rpartition(".")
        write_modules(
            tmp_path,
            dependent,
            (
                "app/modules/storage/storage_utils.py",
                wrapper.format(f"from {package} import {module}"),
            ),
        )
        consumer = owner(imported)

        [entry] = inspect(tmp_path)["mutual_owner_dependencies"]

        assert entry == (
            f"app.modules.storage -> {consumer} reverses "
            f"{consumer} -> app.modules.storage: "
            f"app/modules/storage/storage_utils.py imports {imported} [{kind}]; "
            f"reverse {dependent[0]} imports {evidence} [runtime]"
        )

    def test_checks_only_declared_pairs_without_a_base(self, tmp_path):
        write_modules(
            tmp_path,
            ("app/modules/storage/inventory.py", "from app.modules.sources import x\n"),
            ("app/modules/sources/uploads.py", "from app.modules.storage import y\n"),
        )

        result = inspect(tmp_path)

        assert result["mutual_owner_dependencies"] == []

    def test_ignores_imports_within_one_owner(self, tmp_path):
        write_modules(
            tmp_path,
            (
                "app/modules/identity/auth.py",
                "from app.modules.identity import tokens\n",
            ),
            ("app/modules/identity/tokens.py", "def run():\n    from . import auth\n"),
        )

        result = inspect(tmp_path)

        assert result["mutual_owner_dependencies"] == []

    def test_contracts_name_existing_owners(self):
        owners = {
            owner(module_name(path, BACKEND_DIR))
            for path in (BACKEND_DIR / "app").rglob("*.py")
        }
        named = set(ONE_WAY_OWNERS).union(*ONE_WAY_OWNERS.values())

        assert named <= owners


MODULES = {
    "app",
    "app.core",
    "app.core.config",
    "app.modules.backups",
    "app.modules.backups._journal",
    "app.modules.backups._journal.entries",
    "app.modules.backups.backup",
    "app.modules.backups.backup.creation",
    "app.modules.backups.backup.targets",
    "app.modules.backups.queries",
}


class TestOutsidePrivateUses:
    @pytest.mark.parametrize(
        ("source", "consumer", "used"),
        [
            (
                "from app.core.config import _overlay",
                "app.modules.media.mesh_isolation",
                "app.core.config._overlay",
            ),
            (
                "from app.core.config import settings\nsettings._frozen",
                "app.modules.backups.backup.targets",
                "app.core.config.settings._frozen",
            ),
            (
                "def run():\n    from .backup.targets import _get_target",
                "app.modules.backups.queries",
                "app.modules.backups.backup.targets._get_target",
            ),
            (
                "from app.modules.backups import backup\nbackup._entries",
                "app.modules.backups.queries",
                "app.modules.backups.backup._entries",
            ),
            (
                "from .targets import _get_target",
                "app.modules.backups.backup.creation",
                "app.modules.backups.backup.targets._get_target",
            ),
            (
                "from app.modules.backups.queries import _page",
                "app.modules.backups.backup.creation",
                "app.modules.backups.queries._page",
            ),
            (
                "from ._journal import _pending",
                "app.modules.backups.queries",
                "app.modules.backups._journal._pending",
            ),
            (
                "from app.modules.backups._journal import entries",
                "app.modules.media.mesh_isolation",
                "app.modules.backups._journal.entries",
            ),
            (
                "from app.modules.backups import _journal",
                "app.modules.media.mesh_isolation",
                "app.modules.backups._journal",
            ),
        ],
        ids=[
            "core",
            "member",
            "sibling-of-a-subpackage",
            "package-itself",
            "same-package",
            "from-a-subpackage",
            "name-inside-a-private-module",
            "through-a-private-module",
            "private-module-itself",
        ],
    )
    def test_reports_a_use_from_outside_the_owner(self, source, consumer, used):
        uses = outside_private_uses(imports(source, consumer), MODULES)

        assert {use.private_key for use in uses} == {f"{consumer} -> {used}"}

    @pytest.mark.parametrize(
        ("source", "consumer"),
        [
            (
                "from app.modules.backups._journal.entries import run",
                "app.modules.backups.queries",
            ),
            ("from . import _journal", "app.modules.backups.queries"),
            (
                "from app.modules.backups._journal import entries",
                "app.modules.backups.backup.creation",
            ),
            (
                "from app.core.config import Mode\nMode._value2member_map_",
                "app.modules.backups.queries",
            ),
            (
                "from app.core import config\nconfig.__name__",
                "app.modules.backups.queries",
            ),
            ("import numpy\nnumpy._core", "app.modules.backups.queries"),
        ],
        ids=[
            "neighbour-of-a-private-package",
            "private-module-from-its-package",
            "private-module-from-a-subpackage",
            "enum",
            "dunder",
            "third-party",
        ],
    )
    def test_allows_a_use_inside_the_owner(self, source, consumer):
        assert outside_private_uses(imports(source, consumer), MODULES) == set()

    @pytest.mark.parametrize("package", [False, True], ids=["module", "package"])
    def test_counts_a_use_alike_when_its_module_becomes_a_package(
        self, tmp_path, package
    ):
        owner_file = "app/work/a/__init__.py" if package else "app/work/a.py"
        write_modules(
            tmp_path,
            (owner_file, "_state = {}\n"),
            ("app/work/b.py", "from app.work.a import _state\n"),
        )
        modules = {
            module_name(path, tmp_path) for path in (tmp_path / "app").rglob("*.py")
        }
        source = (tmp_path / "app/work/b.py").read_text()

        uses = outside_private_uses(imports(source, "app.work.b"), modules)

        assert {use.private_key for use in uses} == {"app.work.b -> app.work.a._state"}


class TestCommittedBoundaries:
    OWNER = ("app/core/config.py", "_overlay = _frozen = {}\n")
    USE = "from app.core.config import _overlay\n"
    MUTUAL_PAIR = (
        ("app/modules/alpha/reader.py", "import app.modules.beta.storage"),
        ("app/modules/beta/tasks.py", "import app.modules.alpha.client"),
    )

    @pytest.fixture
    def compare(self, tmp_path):
        root = tmp_path / "backend"

        def git(*arguments):
            return subprocess.run(
                ["git", *arguments],
                cwd=tmp_path,
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()

        def snapshot(*modules):
            shutil.rmtree(root, ignore_errors=True)
            write_modules(root, ("app/core/__init__.py", ""), self.OWNER, *modules)
            git("add", "-A")
            return git("write-tree")

        def run(before, after, *, mutual=False):
            base = snapshot(*before)
            private, pairs = check_boundaries(root, base, snapshot(*after))
            return pairs if mutual else private

        git("init", "-q")
        return run

    @pytest.mark.parametrize(
        "reverse",
        [
            "from app.modules import alpha as client",
            "def run():\n    from ..alpha import client",
            "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    import app.modules.alpha",
        ],
        ids=["alias", "deferred", "type"],
    )
    def test_rejects_a_new_pair_across_unrelated_files(self, compare, reverse):
        before = [("app/modules/alpha/reader.py", "import app.modules.beta.storage")]
        after = [*before, ("app/modules/beta/tasks.py", reverse)]
        [error] = compare(before, after, mutual=True)
        assert "app.modules.alpha <-> app.modules.beta" in error
        assert "app/modules/alpha/reader.py" in error
        assert "app/modules/beta/tasks.py" in error

    def test_allows_another_import_within_an_existing_pair(self, compare):
        after = [
            *self.MUTUAL_PAIR,
            ("app/modules/alpha/extra.py", "import app.modules.beta"),
        ]
        assert compare(self.MUTUAL_PAIR, after, mutual=True) == []

    def test_allows_removing_a_mutual_pair(self, compare):
        assert compare(self.MUTUAL_PAIR, self.MUTUAL_PAIR[:1], mutual=True) == []

    def test_reports_each_added_use(self, compare):
        before = [("app/modules/media/one.py", self.USE)]
        after = [*before, ("app/modules/media/two.py", self.USE)]

        assert compare(before, after) == [
            "app.modules.media.two -> app.core.config._overlay"
        ]

    @pytest.mark.parametrize(
        "after",
        [
            [("app/modules/media/one.py", f"{USE}VALUE = 1\n")],
            [("app/modules/media/moved.py", USE)],
            [("app/modules/media/one.py", "")],
            [],
        ],
        ids=["unrelated-edit", "moved", "removed", "deleted-file"],
    )
    def test_allows_debt_that_stays_or_shrinks(self, compare, after):
        assert compare([("app/modules/media/one.py", self.USE)], after) == []

    def test_keeps_a_use_when_its_module_becomes_a_package(self, compare):
        user = ("app/modules/media/two.py", "from .one import _state\n")
        before = [("app/modules/media/one.py", "_state = {}\n"), user]
        after = [("app/modules/media/one/__init__.py", "_state = {}\n"), user]

        assert compare(before, after) == []

    def test_rejects_another_modules_same_private_name(self, compare):
        path = "app/modules/media/one.py"
        owners = [
            ("app/modules/media/two.py", "_state = {}\n"),
            ("app/modules/media/three.py", "_state = {}\n"),
        ]
        before = [*owners, (path, "from .two import _state")]
        after = [*owners, (path, "from .three import _state")]
        assert compare(before, after) == [
            "app.modules.media.one -> app.modules.media.three._state"
        ]

    def test_does_not_trade_one_private_name_for_another(self, compare):
        path = "app/modules/media/one.py"
        other = "from app.core.config import _frozen\n"

        assert compare([(path, self.USE)], [(path, other)]) == [
            "app.modules.media.one -> app.core.config._frozen"
        ]


class TestMain:
    def test_a_missing_base_says_how_to_fetch_it(self):
        result = subprocess.run(
            [sys.executable, "scripts/architecture.py", "--base", "missing"],
            cwd=BACKEND_DIR,
            capture_output=True,
            text=True,
            timeout=60,
        )

        assert result.returncode == 2
        assert "git fetch origin main" in result.stderr


class TestArchitecture:
    def test_keeps_native_sessions_in_the_inference_owner(self):
        consumers = set()
        for path in (BACKEND_DIR / "app").rglob("*.py"):
            name = ".".join(path.relative_to(BACKEND_DIR).with_suffix("").parts)
            for dependency in imports(path.read_text(), name):
                if dependency.target.split(".")[0] == "onnxruntime":
                    consumers.add(dependency.source)
        assert consumers
        assert all(name.startswith("app.modules.inference.") for name in consumers)

    @pytest.mark.parametrize("package", ["api", "bootstrap"])
    def test_allows_transport_in_infrastructure(self, tmp_path, package):
        write_modules(
            tmp_path,
            (
                f"app/{package}/adapter.py",
                "from starlette import requests\nfrom app import api, bootstrap",
            ),
        )

        result = inspect(tmp_path)

        assert result["transport_dependencies"] == []

    def test_allows_non_transport_modules(self, tmp_path):
        write_modules(
            tmp_path,
            (
                "app/modules/library/commands.py",
                "import app.apiary, app.bootstrap_tools, fastapi_utils\n"
                "from app import apiary, bootstrap_tools\n"
                "from starlette import datastructures, requests_extra",
            ),
        )

        result = inspect(tmp_path)

        assert result["transport_dependencies"] == []

    @pytest.mark.parametrize(
        ("source", "target"),
        [
            ("from starlette import requests", "starlette.requests"),
            ("from starlette import responses as reply", "starlette.responses"),
            (
                "def run():\n    from starlette import exceptions",
                "starlette.exceptions",
            ),
            (
                "from typing import TYPE_CHECKING\n"
                "if TYPE_CHECKING:\n    from starlette import websockets",
                "starlette.websockets",
            ),
            ("from app import api as routes", "app.api"),
            ("from app import bootstrap", "app.bootstrap"),
        ],
        ids=["requests", "alias", "deferred", "type-only", "api", "bootstrap"],
    )
    def test_rejects_transport_from_imports(self, tmp_path, source, target):
        write_modules(tmp_path, ("app/runtime/worker.py", source))

        result = inspect(tmp_path)

        assert result["transport_dependencies"] == [f"app.runtime.worker -> {target}"]

    @pytest.mark.parametrize(
        "dependency",
        [
            "fastapi",
            "fastapi.responses",
            "starlette.exceptions",
            "starlette.requests",
            "app.api.errors",
            "app.bootstrap",
        ],
        ids=[
            "framework",
            "response",
            "http-error",
            "request",
            "inbound-adapter",
            "bootstrap",
        ],
    )
    def test_rejects_transport_imports_in_product_operations(
        self, tmp_path, dependency
    ):
        module = tmp_path / "app" / "modules" / "library" / "commands.py"
        module.parent.mkdir(parents=True)
        module.write_text(f"def run():\n    import {dependency}\n")

        result = inspect(tmp_path)

        assert result["transport_dependencies"] == [
            f"app.modules.library.commands -> {dependency}"
        ]

    def test_storage_contracts_do_not_initialize_adapters(self):
        result = subprocess.run(
            [
                sys.executable,
                "-c",
                "import sys; "
                "import app.modules.storage.storage_backend.contracts; "
                "assert not any(name in sys.modules for name in ("
                "'app.modules.storage.storage_backend.runtime',"
                "'app.modules.storage.storage_backend.local',"
                "'app.modules.storage.storage_backend.s3'))",
            ],
            cwd=BACKEND_DIR,
            capture_output=True,
            text=True,
            timeout=30,
        )

        assert result.returncode == 0, result.stderr

    def test_application_respects_its_recorded_boundaries(self):
        baseline = json.loads((BACKEND_DIR / "architecture-debt.json").read_text())

        assert not any(baseline.values()), (
            "Resolved debt must not acquire new exceptions."
        )

        current = inspect(BACKEND_DIR)

        assert current.pop("mutual_owner_dependencies") == []
        assert current == baseline, (
            "Remove resolved debt; new private dependencies or cycles are prohibited."
        )

    def test_no_application_import_uses_the_removed_service_directory(self):
        current = inspect(BACKEND_DIR)

        assert current["legacy_imports"] == []
