"""A change cannot leave the application less type checked than it found it.

Deleting an entry from a registry leaves every checker green, because it has
less to check. The comparison is with the registry the change started from, so
no second list of files needs maintenance. The same comparison covers how strictly
Pyright checks them, switching a rule off being as quiet as dropping a file, and how
often the code escapes the checker with ``Any`` or an ignore comment.
"""

import importlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.type_escapes import Escapes, escapes
from tests.paths import BACKEND_DIR

SCRIPT = BACKEND_DIR / "scripts/check_type_scope.py"
CORE = "backend/packages/printstash-core"
SOURCE = "".join(f"value_{number}: int = {number}\n" for number in range(20))


def _git(repository: Path, *arguments: str) -> None:
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            *arguments,
        ],
        cwd=repository,
        check=True,
        capture_output=True,
    )


def _register(repository: Path, registry: str, *entries: str) -> None:
    (repository / "backend" / registry).write_text(json.dumps({"include": entries}))


@pytest.fixture
def repository(tmp_path: Path) -> Path:
    for file in (
        "backend/app/jobs.py",
        "backend/app/legacy.py",
        "backend/app/work/one.py",
        "backend/app/work/two.py",
        f"{CORE}/src/core.py",
    ):
        path = tmp_path / file
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"# {file}\n{SOURCE}")
    _register(tmp_path, "pyrightconfig.json", "app/jobs.py", "app/work")
    _register(tmp_path, "ty-required.json", "app/jobs.py")
    (tmp_path / CORE / "pyproject.toml").write_text(
        '[tool.pyright]\ninclude = ["src"]\n'
    )
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-qm", "base")
    _git(tmp_path, "tag", "base")
    return tmp_path


def _check(repository: Path, base: str = "base") -> subprocess.CompletedProcess[str]:
    _git(repository, "add", "-A")
    _git(repository, "commit", "-qm", "change", "--allow-empty")
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--base", base],
        cwd=repository / "backend",
        capture_output=True,
        text=True,
        timeout=60,
    )


class TestMain:
    @pytest.mark.parametrize("file", ["worker.py", "worker.pyi"])
    def test_requires_coverage_for_new_app_files(self, repository, file):
        _write(repository, file, "value: int = 1\n")

        result = _check(repository)

        assert result.returncode == 1, result.stdout + result.stderr
        assert f"backend/app/{file}" in result.stdout
        assert "pyrightconfig.json" in result.stdout
        assert f"add app/{file} to include" in result.stdout
        assert "ty-required.json" in result.stdout

    @pytest.mark.parametrize(
        ("file", "extra"),
        [
            pytest.param("work/three.py", (), id="pyright-directory"),
            pytest.param("queue.py", ("app/queue.py",), id="ty-file"),
        ],
    )
    def test_accepts_either_required_checker(self, repository, file, extra):
        _write(repository, file, SOURCE)
        _register(repository, "ty-required.json", "app/jobs.py", *extra)

        result = _check(repository)

        assert result.returncode == 0, result.stdout + result.stderr

    @pytest.mark.parametrize("original", ["work/one.py", "legacy.py"])
    def test_requires_coverage_at_the_destination(self, repository, original):
        app = repository / "backend/app"
        (app / original).rename(app / "moved.py")

        result = _check(repository)

        assert result.returncode == 1, result.stdout + result.stderr
        assert "backend/app/moved.py" in result.stdout
        assert "pyrightconfig.json" in result.stdout
        assert (
            "Restore coverage" in result.stdout or "add app/moved.py" in result.stdout
        )

    def test_pyright_rejects_an_incompatible_return_in_a_new_sibling(self, repository):
        _write(repository, "work/three.py", 'def count() -> int:\n    return "three"\n')
        scope = _check(repository)
        assert scope.returncode == 0, scope.stdout + scope.stderr

        result = subprocess.run(
            [sys.executable, str(BACKEND_DIR / "scripts/check_pyright.py")],
            cwd=repository / "backend",
            capture_output=True,
            text=True,
            timeout=60,
        )

        assert result.returncode == 1, result.stdout + result.stderr
        assert "three.py:2:" in result.stdout
        assert "(reportReturnType)" in result.stdout

    @pytest.mark.parametrize(
        ("registry", "kept", "lost"),
        [
            ("ty-required.json", ["app/work"], ["app/jobs.py"]),
            (
                "pyrightconfig.json",
                ["app/jobs.py", "app/work/one.py"],
                ["app/work/two.py"],
            ),
        ],
        ids=["dropped-file", "narrowed-folder"],
    )
    def test_names_what_a_smaller_registry_stops_checking(
        self, repository, registry, kept, lost
    ):
        _register(repository, registry, *kept)

        result = _check(repository)

        assert result.returncode == 1, result.stdout + result.stderr
        assert result.stdout.splitlines() == [
            f"backend/{registry} no longer covers backend/{file}" for file in lost
        ]

    def test_the_core_package_answers_to_the_same_rule(self, repository):
        (repository / CORE / "pyproject.toml").write_text(
            '[tool.pyright]\ninclude = ["other"]\n'
        )

        result = _check(repository)

        assert result.returncode == 1, result.stdout + result.stderr
        assert f"no longer covers {CORE}/src/core.py" in result.stdout

    def test_a_deleted_registry_covers_nothing(self, repository):
        (repository / "backend/ty-required.json").unlink()

        result = _check(repository)

        assert result.returncode == 1, result.stdout + result.stderr
        assert "no longer covers backend/app/jobs.py" in result.stdout

    def test_a_deleted_module_leaves_with_its_entry(self, repository):
        (repository / "backend/app/jobs.py").unlink()
        _register(repository, "ty-required.json", "app/work")
        _register(repository, "pyrightconfig.json", "app/work")

        result = _check(repository)

        assert result.returncode == 0, result.stdout + result.stderr

    @pytest.mark.parametrize(
        ("entry", "status"),
        [("app/queue.py", 0), ("app/work/one.py", 1)],
        ids=["registered", "forgotten"],
    )
    def test_a_renamed_module_stays_checked(self, repository, entry, status):
        (repository / "backend/app/jobs.py").rename(repository / "backend/app/queue.py")
        _register(repository, "ty-required.json", entry)
        _register(repository, "pyrightconfig.json", "app/queue.py", "app/work")

        result = _check(repository)

        assert result.returncode == status, result.stdout + result.stderr

    def test_accepts_a_larger_registry(self, repository):
        _register(repository, "ty-required.json", "app/jobs.py", "app/work")

        result = _check(repository)

        assert result.returncode == 0, result.stdout + result.stderr

    def test_fails_without_the_commit_to_compare_with(self, repository):
        result = _check(repository, base="absent")

        assert result.returncode == 2, result.stdout + result.stderr
        assert "Traceback" not in result.stderr


def _configure(repository: Path, settings: dict) -> None:
    (repository / "backend/pyrightconfig.json").write_text(
        json.dumps({"include": ["app"]} | settings)
    )


STRICT = {"typeCheckingMode": "strict"}
BASIC = {"typeCheckingMode": "basic"}


class TestStrictness:
    @pytest.mark.parametrize(
        ("before", "after", "lowered"),
        [
            pytest.param(
                STRICT, BASIC, "typeCheckingMode from strict to basic", id="mode"
            ),
            pytest.param(
                BASIC,
                {"typeCheckingMode": "off"},
                "typeCheckingMode from basic to off",
                id="mode-off",
            ),
            pytest.param(
                {}, BASIC, "typeCheckingMode from standard to basic", id="implicit-mode"
            ),
            pytest.param(
                BASIC,
                BASIC | {"reportAssignmentType": False},
                "reportAssignmentType from error to none",
                id="rule-off",
            ),
            pytest.param(
                BASIC,
                BASIC | {"reportAssignmentType": "warning"},
                "reportAssignmentType from error to warning",
                id="rule-warning",
            ),
            pytest.param(
                BASIC | {"reportUnusedImport": True},
                BASIC,
                "reportUnusedImport from error to none",
                id="extra-rule-dropped",
            ),
            pytest.param(
                BASIC,
                STRICT | {"reportAssignmentType": False},
                "reportAssignmentType from error to none",
                id="rule-off-behind-a-stricter-mode",
            ),
            *(
                pytest.param(
                    BASIC, BASIC | {name: False}, f"{name} from true to false", id=name
                )
                for name in (
                    "analyzeUnannotatedFunctions",
                    "disableBytesTypePromotions",
                    "strictParameterNoneValue",
                )
            ),
        ],
    )
    def test_names_the_setting_a_change_lowers(
        self, repository, before, after, lowered
    ):
        _configure(repository, before)
        _check(repository)
        _git(repository, "tag", "-f", "base")
        _configure(repository, after)

        result = _check(repository)

        assert result.returncode == 1, result.stdout + result.stderr
        assert (
            result.stdout
            == f"backend/pyrightconfig.json lowers {lowered}: restore the earlier level\n"
        )

    @pytest.mark.parametrize(
        ("before", "after"),
        [
            pytest.param(BASIC, STRICT, id="mode"),
            pytest.param(
                BASIC, STRICT | {"reportUnknownMemberType": False}, id="partly-strict"
            ),
            pytest.param(BASIC, BASIC | {"reportMissingTypeStubs": False}, id="no-op"),
            pytest.param(BASIC, BASIC | {"reportUnusedImport": "warning"}, id="rule"),
            pytest.param(
                BASIC | {"reportAssignmentType": False}, BASIC, id="exemption-dropped"
            ),
            pytest.param(
                BASIC | {"analyzeUnannotatedFunctions": False},
                BASIC,
                id="unannotated-functions",
            ),
        ],
    )
    def test_accepts_a_stricter_configuration(self, repository, before, after):
        _configure(repository, before)
        _check(repository)
        _git(repository, "tag", "-f", "base")
        _configure(repository, after)

        result = _check(repository)

        assert result.returncode == 0, result.stdout + result.stderr

    def test_the_core_package_keeps_its_mode(self, repository):
        registry = repository / CORE / "pyproject.toml"
        registry.write_text(registry.read_text() + 'typeCheckingMode = "off"\n')

        result = _check(repository)

        assert result.returncode == 1, result.stdout + result.stderr
        assert result.stdout == (
            f"{CORE}/pyproject.toml lowers typeCheckingMode from standard to off: "
            "restore the earlier level\n"
        )

    @pytest.mark.parametrize(
        "settings",
        [{"typeCheckingMode": "strictt"}, {"reportAssignmentType": "eror"}],
        ids=["mode", "rule"],
    )
    def test_refuses_a_level_it_cannot_compare(self, repository, settings):
        _configure(repository, settings)

        result = _check(repository)

        assert result.returncode == 2, result.stdout + result.stderr
        assert "Traceback" not in result.stderr

    @pytest.mark.parametrize("bundle", [None, "renamed"], ids=["moved", "reformatted"])
    def test_says_what_to_adapt_when_pyright_changes_shape(
        self, tmp_path, monkeypatch, bundle
    ):
        monkeypatch.syspath_prepend(str(BACKEND_DIR / "scripts"))
        strictness = importlib.import_module("type_strictness")
        monkeypatch.setattr(strictness, "files", lambda _: tmp_path)
        if bundle is not None:
            (tmp_path / "dist/dist").mkdir(parents=True)
            (tmp_path / "dist/dist/pyright-internal.js").write_text(bundle)

        with pytest.raises(strictness.SelectionError, match="adapt mode_levels"):
            strictness.lowered("settings", {}, BASIC)


def _write(repository: Path, file: str, source: str) -> None:
    (repository / "backend/app" / file).write_text(source)


def _start_from(repository: Path, file: str, source: str) -> None:
    _write(repository, file, source)
    _check(repository)
    _git(repository, "tag", "-f", "base")


ONE_ANY = "from typing import Any\n\nfirst: Any = 1\n"
DICT_ALIAS = "from typing import Any, TypedDict\nPayload = dict[str, 'Any']\n"
TYPED_DICT = "from typing import Any, TypedDict\nPayload = TypedDict('Payload', {'item': 'Any'})\n"


class TestEscapes:
    @pytest.mark.parametrize(
        ("source", "expected"),
        [
            pytest.param(DICT_ALIAS, 1, id="implicit-dict"),
            pytest.param(DICT_ALIAS.rstrip() + " | None", 1, id="union-left"),
            pytest.param(
                "from typing import Any\nPayload = int | None | list['Any']",
                1,
                id="union-right",
            ),
            pytest.param(
                "from collections.abc import Mapping as M\nfrom typing import Any\nPayload = M[str, 'Any']",
                1,
                id="mapping",
            ),
            pytest.param(
                "import collections.abc as c\nimport typing as t\nPayload = c.Sequence['t.Any'] | int",
                1,
                id="sequence",
            ),
            pytest.param(TYPED_DICT, 1, id="typed-dict"),
            pytest.param(
                "import typing_extensions as t\n"
                "Payload = t.Annotated[dict[str, 't.Any'], 't.Any']",
                1,
                id="annotated-generic",
            ),
            pytest.param(
                "from typing import Any, TypedDict\n"
                "Payload = TypedDict('P', {**fields, 'x': 'Any', 'y': 'Any'})",
                2,
                id="multiple-fields",
            ),
            pytest.param(
                "import typing as t\nPayload = t.Dict[str, list['t.Any']]",
                1,
                id="qualified-generic",
            ),
            pytest.param(
                'Payload = list["dict[str, t.Any]"]\nimport typing_extensions as t',
                1,
                id="forward-import",
            ),
            pytest.param(
                "import typing_extensions as t\n"
                "Payload = t.TypedDict('Any', {'t.Any': 'list[t.Any]', 'b': t.Any}, total=False)",
                2,
                id="qualified-fields",
            ),
            pytest.param(
                "from typing import Any as A, TypedDict as TD\n"
                "Payload = TD('A', {'A': \"dict[str, 'A']\"})",
                1,
                id="renamed-field-type",
            ),
            pytest.param(
                "import typing as t\nPayload = t.TypedDict('P', {'x': 't.Any'})",
                1,
                id="qualified-typing",
            ),
        ],
    )
    def test_counts_quoted_types_in_assignments(self, source, expected):
        assert escapes(source) == Escapes(any=expected)

    @pytest.mark.parametrize(
        "body",
        [
            "Payload = {'item': 'Any'}",
            "Payload = 'dict[str, Any]'",
            "Payload = values['Any']",
            "Payload = values[str, 'Any']",
            "Payload = values['Any'] | flags",
            "Payload = values['Any'] | dict[str, int]",
            "Payload = dict[str, int] | other['Any']",
            "from other import Mapping\nPayload = Mapping[str, 'Any']",
            "Payload = dict[str, Literal['Any']] | None",
            "Payload = t.__dict__['Any']",
            "Payload = dict[str, Literal['Any']]",
            "Payload = dict[str, Annotated[str, 'Any']]",
            "Payload = TypedDict('Any', {'Any': str}, total=False)",
            "Payload = TypedDict('P', {'x': \"Literal['Any']\", 'y': Annotated[str, 'Any']})",
            "Payload = TypedDict('P', {})",
            "Payload = TypedDict('P', {'x': 'Any['})",
            "Payload = other.TypedDict('P', {'x': 'Any'})",
            "import app.other as other\nPayload = other.TypedDict('P', {'x': 'Any'})",
            "from .typing import TypedDict\nPayload = TypedDict('P', {'x': 'Any'})",
            "from other import TypedDict\nPayload = TypedDict('P', {'x': 'Any'})",
            "from other import Dict\nPayload = Dict[str, 'Any']",
            "def f(t): Payload = t.Dict[str, 'Any']",
            "def f(TypedDict): return TypedDict('P', {'x': 'Any'})",
            "def f(t): return t.TypedDict('P', {'x': 'Any'})",
            "def f(dict): Payload = dict[str, 'Any']",
            "dict = values\nPayload = dict[str, 'Any']",
            "Any = str\nPayload = dict[str, 'Any']",
            "TypedDict = factory\nPayload = TypedDict('P', {'x': 'Any'})",
        ],
    )
    def test_ignores_data_or_shadowed_types(self, body):
        source = "import typing as t\nfrom typing import Annotated, Any, Literal, TypedDict\n"

        assert escapes(source + body) == Escapes()

    def test_counts_casts_across_comprehension(self):
        source = """
from typing import Any, cast
direct = cast("Any", None)
c = cast
a = c("Any", None)
xs = [cast for cast in [1, 2]]
b = cast("Any", None)
"""

        assert escapes(source) == Escapes(any=3)

    @pytest.mark.parametrize(
        "binding",
        [
            "from typing import cast as original\nc = original",
            "import typing_extensions as t\nc = t.cast",
            "import app.shared as shared\nc = shared.cast",
            "from printstash_core.shared import cast\nc = cast",
            "from typing import Final, cast\nc: Final = cast",
            "import typing as t\nc: t.Final = t.cast",
        ],
    )
    def test_resolves_cast_alias(self, binding):
        source = f"from typing import Any\n{binding}\nalias = c\nc = str\n"

        assert escapes(source + "alias(typ='Any', val=None)") == Escapes(any=1)

    @pytest.mark.parametrize(
        "body",
        [
            "c = cast\nc = str\nc('Any', None)",
            "c = cast\nc: object = str\nc('Any', None)",
            "c = cast\ndef c(label, value): return value\nc('Any', 1)",
            "c = cast\nclass c: pass\nc('Any', 1)",
            "c = cast\ndef f(c): return c('Any', None)",
            "c = str\ndef f(): c = cast\nc('Any', None)",
            "import unrelated\nc = unrelated.cast\nc('Any', None)",
            "c = cast\nc(str, 'Any')",
        ],
    )
    def test_rejects_non_cast_alias(self, body):
        source = f"from typing import Any, cast\n{body}"

        assert escapes(source) == Escapes()

    @pytest.mark.parametrize(
        ("expression", "expected"),
        [
            ("[cast for cast in cast('list[Any]', [])]", 1),
            ("{cast('Any', x) for cast in funcs}", 0),
            ("{cast('Any', x): cast('Any', y) for cast in funcs}", 0),
            ("(x for cast in funcs if cast('Any', 1) for x in cast('Any', xs))", 0),
        ],
    )
    def test_scopes_comprehension_cast(self, expression, expected):
        source = f"from typing import Any, cast\n{expression}"

        assert escapes(source) == Escapes(any=expected)

    @pytest.mark.parametrize(
        ("binding", "marker", "expected"),
        [
            ("from typing import TypeAlias as TA", "TA", 1),
            ("import typing_extensions as t", "t.TypeAlias", 1),
            ("from unrelated import TypeAlias", "TypeAlias", 0),
            ("from typing import TypeAlias as TA\nTA = str", "TA", 0),
        ],
    )
    def test_resolves_type_alias_marker(self, binding, marker, expected):
        source = f'from typing import Any\n{binding}\nT: {marker} = "list[Any]"'

        assert escapes(source) == Escapes(any=expected)

    @pytest.mark.parametrize(
        ("binding", "annotation", "expected"),
        [
            ("from typing import Literal as L", 'L["Any"]', 0),
            ("from typing import Annotated as A, cast as c", "A[str, c(Any, data)]", 1),
            ("import typing as t", 't.Annotated[str, t.cast("Any", data)]', 1),
            ("from typing_extensions import Annotated as A", 'A[str, "Any"]', 0),
            ("import typing as t", 't.Annotated["Any", "Any"]', 1),
            ("import typing_extensions as t", """'t.Literal["Any"]'""", 0),
            ("from typing import Annotated as A", """'A["Any", "Any"]'""", 1),
            ("from typing import Literal as L\nL = list", 'L["Any"]', 1),
            ("import unrelated as t", 't.Literal["Any"]', 1),
        ],
    )
    def test_reads_only_type_arguments(self, binding, annotation, expected):
        source = f'from typing import Any\n{binding}\nval: {annotation} = "Any"'

        assert escapes(source) == Escapes(any=expected)

    @pytest.mark.parametrize(
        ("body", "expected"),
        [
            ("value = cast('Any', None)", 0),
            ("def f(self): return cast('Any', None)", 1),
            ("async def f(self, cast): return cast('Any', None)", 0),
            ("def f(self): cast = str; return cast('Any', None)", 0),
            ("def f(self, x=cast('Any', None)): pass", 0),
            ("f = lambda: cast('Any', None)", 1),
            ("xs = [cast('Any', x) for x in items]", 1),
        ],
    )
    def test_scopes_class_cast(self, body, expected):
        source = f"from typing import Any, cast\nclass C:\n    cast = str\n    {body}"

        assert escapes(source) == Escapes(any=expected)

    @pytest.mark.parametrize(
        ("definition", "expected"),
        [
            ("def f(Any: 'Any', /, *, x: L['Any']) -> 'Any': return Any", 2),
            ("async def f(L: L['Any']) -> L['Any']: x: L['Any']", 1),
            ("def f(TA): T: TA = 'Any'", 0),
            ("def f[T = Any](x: T): pass", 1),
            ("def f[T = 'Any'](x: T): pass", 1),
            ("def f(*, cast=cast('Any', None)): return cast('Any', None)", 1),
            ("def f(t): return t.cast('t.Any', None)", 0),
            ("def f(x: 'Any['): raise AssertionError", 0),
            ("def f() -> cast('Any', object): pass", 1),
            ("def f(x: cast(str, 'Any')): pass", 0),
        ],
    )
    def test_scopes_signature(self, definition, expected):
        source = (
            "import typing as t\n"
            "from typing import Any, Literal as L, TypeAlias as TA, cast\n"
            f"{definition}"
        )

        assert escapes(source) == Escapes(any=expected)

    def test_reads_many_committed_paths_in_one_git_process(
        self, repository, monkeypatch
    ):
        names = {f"work/part {i}.py" for i in range(32)} | {"work/a\nb.pyi"}
        for name in names:
            _write(repository, name, ONE_ANY)
        _git(repository, "add", ".")
        _git(repository, "commit", "-qm", "multiple annotations")
        _write(repository, "work/part 0.py", SOURCE)
        monkeypatch.syspath_prepend(str(BACKEND_DIR / "scripts"))
        scope = importlib.import_module("check_type_scope")
        processes = []
        run = subprocess.run

        def record(arguments, **kwargs):
            processes.append(arguments[0])
            return run(arguments, **kwargs)

        monkeypatch.setattr(subprocess, "run", record)
        paths = {f"backend/app/{name}" for name in names}
        counts = scope.escapes_at(repository, "HEAD", paths)

        assert {file: item.any for file, item in counts.items()} == dict.fromkeys(
            paths, 1
        )
        assert processes == ["git"]

    @pytest.mark.parametrize(
        ("source", "what"),
        [
            pytest.param(ONE_ANY, "Any", id="name"),
            pytest.param(
                'def read() -> "Payload": ...\nfrom typing import Any as Payload\n',
                "Any",
                id="late-any",
            ),
            pytest.param(
                'def read(v: "list[t.Any]"): ...\nimport typing_extensions as t\n',
                "Any",
                id="late-typing",
            ),
            pytest.param(
                "from typing import Any as Whatever\nfirst: Whatever = 1\n",
                "Any",
                id="another-name",
            ),
            pytest.param(
                "import typing\nfirst: typing.Any = 1\n", "Any", id="attribute"
            ),
            pytest.param(
                "import typing as t\ndef one() -> list[t.Any]: ...\n",
                "Any",
                id="attribute-of-another-name",
            ),
            pytest.param(
                "from typing_extensions import Any\nfirst: Any = 1\n",
                "Any",
                id="backport",
            ),
            pytest.param(
                "def one():\n    from typing import Any\n    first: Any = 1\n",
                "Any",
                id="local-import",
            ),
            pytest.param(
                "from typing import Any\ndef one(first: 'dict[str, Any]'): ...\n",
                "Any",
                id="quoted-parameter",
            ),
            pytest.param(
                "from typing import Any\nasync def one() -> list['Any']: ...\n",
                "Any",
                id="quoted-argument-of-a-type",
            ),
            pytest.param(
                "from typing import Any, cast\nfirst = cast('Any', 1)\n",
                "Any",
                id="quoted-cast",
            ),
            pytest.param(
                "from typing import Any, cast as convert\nfirst = convert('list[Any]', [])\n",
                "Any",
                id="quoted-aliased-cast",
            ),
            pytest.param(
                "from typing_extensions import Any, cast as convert\n"
                "first = convert(typ='Any', val=1)\n",
                "Any",
                id="quoted-keyword-cast",
            ),
            pytest.param(
                "import typing as t\nfirst = t.cast(typ='t.Any', val=1)\n",
                "Any",
                id="quoted-qualified-keyword-cast",
            ),
            pytest.param(
                "from typing import Any\nimport app.shared as shared\n"
                "first = shared.cast('Any', 1)\n",
                "Any",
                id="quoted-reexported-cast",
            ),
            pytest.param(
                "from typing import Any, TypeAlias\nOne: TypeAlias = 'Any'\n",
                "Any",
                id="quoted-alias",
            ),
            pytest.param(
                "from typing import Any\ntype One = 'Any'\n",
                "Any",
                id="quoted-type-statement",
            ),
            pytest.param(
                "from typing import Any\ndef one[T: 'Any'](first: T): ...\n",
                "Any",
                id="quoted-bound",
            ),
            pytest.param(
                "from typing import Any\nclass One(list['Any']): ...\n",
                "Any",
                id="quoted-base",
            ),
            pytest.param(
                "from app.db.models import Any\nfirst: Any = 1\n",
                "Any",
                id="through-our-module",
            ),
            pytest.param(
                "# pyright: reportAttributeAccessIssue=false\nfirst = 1\n",
                "ignore comments",
                id="rule-off-for-the-file",
            ),
            pytest.param(
                "# pyright: basic\nfirst = 1\n",
                "ignore comments",
                id="mode-lowered-for-the-file",
            ),
            pytest.param(
                "import typing\n@typing.no_type_check\ndef one(): ...\n",
                "ignore comments",
                id="no-type-check",
            ),
            pytest.param(
                "from typing import no_type_check as bypass\n@bypass\ndef one(): ...\n",
                "ignore comments",
                id="unchecked-function-alias",
            ),
            pytest.param(
                "from typing_extensions import no_type_check as unchecked\n"
                "@unchecked\nclass One: ...\n",
                "ignore comments",
                id="unchecked-class-alias",
            ),
            pytest.param(
                "first: int = ''  # type: ignore[assignment]\n",
                "ignore comments",
                id="type-ignore",
            ),
            pytest.param(
                "first: int = ''  # noqa: E1  # pyright: ignore\n",
                "ignore comments",
                id="pyright-ignore",
            ),
            pytest.param(
                "first: int = ''  # ty:ignore[invalid-assignment]\n",
                "ignore comments",
                id="ty-ignore",
            ),
        ],
    )
    def test_refuses_one_more_escape(self, repository, source, what):
        _write(repository, "jobs.py", source)

        result = _check(repository)

        assert result.returncode == 1, result.stdout + result.stderr
        growth, total, advice = result.stdout.splitlines()
        assert growth == f"backend/app/jobs.py: 0 -> 1 {what}"
        assert total == f"backend/app gains 1 {what}"
        assert advice.startswith("Give each new value the type it has")

    @pytest.mark.parametrize(
        "source",
        [
            pytest.param("from typing import Any\n", id="import"),
            pytest.param(
                "from typing import Any, cast as convert\nfirst = convert(str, 'Any')\n",
                id="cast-string-value",
            ),
            pytest.param(
                "from typing import Any\nfrom unrelated import cast\nfirst = cast('Any', 1)\n",
                id="unrelated-cast",
            ),
            pytest.param(
                "from typing import Any\n"
                "def first(value):\n    from typing import cast as convert\n    return convert(str, value)\n"
                "def second(convert):\n    return convert('Any', 1)\n",
                id="other-functions-cast",
            ),
            pytest.param(
                "from typing import Any\nimport typing as t\n"
                "def second(t):\n    return t.cast('Any', 1)\n",
                id="shadowed-module-cast",
            ),
            pytest.param(
                "from typing import Any\nimport unrelated as t\nfirst = t.cast('Any', 1)\n",
                id="unrelated-module-cast",
            ),
            pytest.param(
                "from typing import no_type_check as bypass\n"
                "class Checked:\n    bypass = True\n"
                "first = Checked.bypass\n",
                id="unused-unchecked-alias",
            ),
            pytest.param(
                "from helpers import no_type_check as mark\n@mark\ndef one(): ...\n",
                id="unrelated-unchecked-alias",
            ),
            pytest.param(
                "from rhino3dm import Any, MeshType\nfirst = Any, MeshType.Any\n",
                id="another-library",
            ),
            pytest.param(
                "from typing import Any, Literal\nfirst: Literal['Any'] = 'Any'\n",
                id="literal",
            ),
            pytest.param(
                "from typing import Annotated, Any\n"
                "first: Annotated[str, 'Any'] = 'Any'\n",
                id="metadata",
            ),
            pytest.param(
                "from typing import Any\nfirst: Literal = {'a b': 'Any'}\n",
                id="plain-string",
            ),
            pytest.param("first = '# type: ignore'\n", id="comment-in-a-string"),
            pytest.param("# pyright: strict, reportAny=error\n", id="stricter-file"),
            pytest.param("# This type ignores its Any argument.\n", id="prose"),
        ],
    )
    def test_accepts_what_no_checker_reads_as_an_escape(self, repository, source):
        _write(repository, "jobs.py", source)

        result = _check(repository)

        assert result.returncode == 0, result.stdout + result.stderr

    def test_names_only_the_files_that_grew(self, repository):
        _start_from(repository, "jobs.py", ONE_ANY + "second: Any = 2\n")
        _write(repository, "jobs.py", ONE_ANY)
        _write(repository, "work/one.py", ONE_ANY)
        _write(repository, "work/three.py", ONE_ANY)

        result = _check(repository)

        assert result.returncode == 1, result.stdout + result.stderr
        assert result.stdout.splitlines()[:-1] == [
            "backend/app/work/one.py: 0 -> 1 Any",
            "backend/app/work/three.py: 0 -> 1 Any",
            "backend/app gains 1 Any",
        ]

    def test_accepts_an_escape_that_replaces_another(self, repository):
        _start_from(repository, "work/one.py", ONE_ANY)
        _write(repository, "work/one.py", SOURCE)
        _write(repository, "work/three.py", ONE_ANY)

        result = _check(repository)

        assert result.returncode == 0, result.stdout + result.stderr

    @pytest.mark.parametrize(
        ("source", "what", "name"),
        [
            pytest.param(ONE_ANY, "Any", "receipt.py", id="any"),
            pytest.param(DICT_ALIAS, "Any", "receipt.py", id="implicit-dict"),
            pytest.param(TYPED_DICT, "Any", "receipt.py", id="typed-dict"),
            pytest.param(
                "v: int = ''  # type: ignore\n",
                "ignore comments",
                "receipt.pyi",
                id="ignore",
            ),
        ],
    )
    def test_rejects_offsetting_escapes_across_owners(
        self, repository, source, what, name
    ):
        for folder in ("ingestion", "work"):
            (repository / "backend/app/modules" / folder).mkdir(parents=True)
        _register(repository, "pyrightconfig.json", "app")
        _start_from(repository, "modules/ingestion/uploads.py", source)
        _write(repository, "modules/ingestion/uploads.py", SOURCE)
        _write(repository, f"modules/work/{name}", source)

        result = _check(repository)

        assert result.returncode == 1, result.stdout + result.stderr
        assert f"app.modules.work gains 1 {what}" in result.stdout
        assert f"backend/app/modules/work/{name}: 0 -> 1 {what}" in result.stdout
        assert "app.modules.ingestion gains" not in result.stdout

    @pytest.mark.parametrize("extra", [False, True], ids=["move", "growth"])
    def test_accounts_for_a_renamed_module_in_its_new_owner(self, repository, extra):
        _register(repository, "pyrightconfig.json", "app")
        _start_from(repository, "work/one.py", ONE_ANY + SOURCE)
        app = repository / "backend/app"
        (app / "media").mkdir()
        (app / "work/one.py").rename(app / "media/moved.py")
        if extra:
            _write(repository, "media/moved.py", ONE_ANY + SOURCE + "second: Any = 2\n")

        result = _check(repository)

        assert result.returncode == int(extra), result.stdout + result.stderr
        if extra:
            assert "backend/app/media/moved.py: 1 -> 2 Any" in result.stdout

    def test_an_ignore_comment_does_not_pay_for_an_any(self, repository):
        _start_from(repository, "jobs.py", "first: int = ''  # type: ignore\n")
        _write(repository, "jobs.py", ONE_ANY)

        result = _check(repository)

        assert result.returncode == 1, result.stdout + result.stderr
        assert "backend/app gains 1 Any" in result.stdout

    def test_compares_a_renamed_module_with_itself(self, repository):
        _start_from(repository, "work/one.py", ONE_ANY + SOURCE)
        (repository / "backend/app/work/one.py").unlink()
        _write(repository, "work/first.py", ONE_ANY + SOURCE + "second: Any = 2\n")

        result = _check(repository)

        assert result.returncode == 1, result.stdout + result.stderr
        assert "backend/app/work/first.py: 1 -> 2 Any" in result.stdout

    def test_leaves_code_outside_the_application_alone(self, repository):
        (repository / "backend/tests").mkdir()
        (repository / "backend/tests/one.py").write_text(ONE_ANY)

        result = _check(repository)

        assert result.returncode == 0, result.stdout + result.stderr

    def test_says_which_module_it_cannot_read(self, repository):
        _write(repository, "jobs.py", "def one(:\n")

        result = _check(repository)

        assert result.returncode == 2, result.stdout + result.stderr
        assert "cannot read backend/app/jobs.py at HEAD" in result.stderr
        assert "Traceback" not in result.stderr

    def test_says_which_module_is_not_utf_8(self, repository):
        (repository / "backend/app/jobs.py").write_bytes(b"first = '\xe9'\n")

        result = _check(repository)

        assert result.returncode == 2, result.stdout + result.stderr
        assert "cannot read backend/app/jobs.py at HEAD" in result.stderr


def _scope(repository: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT.with_name("repository_scope.py")), *args],
        cwd=repository,
        capture_output=True,
        text=True,
    )


class TestRepositoryScope:
    def test_compares_committed_selections(self, repository):
        _register(repository, "ty-required.json", "app/jobs.py", "app/legacy.py")
        _write(repository, "work/stub.pyi", "n: int\n")
        _git(repository, "add", ".")
        _git(repository, "commit", "-qm", "register module and add stub")

        result = _scope(repository, "base", "HEAD")

        assert result.returncode == 0, result.stderr
        older, newer = json.loads(result.stdout)["snapshots"]
        for snapshot, ref in [(older, "base"), (newer, "HEAD")]:
            sha = subprocess.check_output(
                ["git", "rev-parse", ref], cwd=repository, text=True
            ).strip()
            assert snapshot["commit"] == sha
            assert "unselected_paths" not in snapshot
            assert "type_escapes" not in snapshot
        assert older["types"] == dict(
            files=4, pyright=3, ty=1, both=1, selected=3, unselected=1
        )
        assert newer["types"] == dict(
            files=5, pyright=4, ty=2, both=1, selected=5, unselected=0
        )

    def test_lists_only_committed_gaps(self, repository):
        _write(repository, "untracked.py", "raise RuntimeError()")
        _register(repository, "ty-required.json", "app")
        _git(repository, "add", ".")

        result = _scope(repository, "--unselected")

        assert result.returncode == 0, result.stderr
        data = json.loads(result.stdout)
        assert data["schema_version"] == 1
        assert len(data["snapshots"]) == 1
        assert data["snapshots"][0]["unselected_paths"] == ["backend/app/legacy.py"]

    def test_attributes_transferred_escapes_to_the_committed_owner(self, repository):
        _start_from(repository, "jobs.py", ONE_ANY)
        _write(repository, "jobs.py", SOURCE)
        module = repository / "backend/app/modules/library"
        module.mkdir(parents=True)
        _write(repository, "modules/library/service.py", "x: int = ''  # ty: ignore\n")
        _write(repository, "modules/library/contract.pyi", ONE_ANY)
        _git(repository, "add", ".")
        _git(repository, "commit", "-qm", "move an annotation to the Library stub")
        _write(repository, "modules/library/contract.pyi", "x: int\n")
        _write(repository, "legacy.py", ONE_ANY)
        _git(repository, "add", ".")

        result = _scope(repository, "--escapes", "--unselected", "base", "HEAD")

        assert result.returncode == 0, result.stderr
        before, after = json.loads(result.stdout)["snapshots"]
        assert before["type_escapes"] == {
            "app.jobs": {"any": 1, "ignores": 0, "files": 1}
        }
        assert after["type_escapes"] == {
            "app.modules.library": {"any": 1, "ignores": 1, "files": 2}
        }
        assert after["architecture"] == before["architecture"]
        assert "backend/app/modules/library/contract.pyi" in after["unselected_paths"]

    @pytest.mark.parametrize(
        ("options", "ignores"),
        [
            ("reportAttributeAccessIssue = error", 0),
            ("reportAttributeAccessIssue = true", 0),
            ("strict, reportAttributeAccessIssue=false", 1),
            ("strict, reportAttributeAccessIssue = warning, reportCallIssue=none", 1),
            ("strict, reportAttributeAccessIssue = error, reportCallIssue=true", 0),
        ],
    )
    def test_counts_pyright_directives_by_owner(self, repository, options, ignores):
        _write(repository, "jobs.py", f"# pyright: {options}\n{SOURCE}")
        _git(repository, "commit", "-qam", "configure module diagnostics")

        result = _scope(repository, "--escapes")

        assert result.returncode == 0, result.stderr
        [snapshot] = json.loads(result.stdout)["snapshots"]
        expected = {"any": 0, "ignores": 1, "files": 1}
        assert snapshot["type_escapes"] == ({"app.jobs": expected} if ignores else {})

    def test_names_a_broken_stub_in_the_escape_report(self, repository):
        _write(repository, "work/broken.pyi", "def unfinished(\n")
        _git(repository, "add", ".")
        _git(repository, "commit", "-qm", "broken stub")

        result = _scope(repository, "--escapes")

        assert result.returncode == 2
        assert "app/work/broken.pyi" in result.stderr
        assert not result.stdout

    def test_counts_architectural_dependencies(self, repository):
        _write(repository, "jobs.py", "from app.legacy import _state\n")
        _write(
            repository,
            "legacy.py",
            "import app.jobs\n_state = 1\nraise RuntimeError()\n",
        )
        _git(repository, "commit", "-qam", "import dependencies")

        result = _scope(repository, "base", "HEAD")

        assert result.returncode == 0, result.stderr
        before, after = json.loads(result.stdout)["snapshots"]
        assert before["architecture"] == dict(private_uses=0, mutual_owner_pairs=0)
        assert after["architecture"] == dict(private_uses=1, mutual_owner_pairs=1)

    @pytest.mark.parametrize("unknown", ["missing-revision", "HEAD^{tree}", "--help"])
    def test_refuses_unreadable_history(self, repository, unknown):
        result = _scope(repository, "--", "base", unknown)

        assert result.returncode == 2
        assert not result.stdout
        assert unknown in result.stderr
        assert "commit" in result.stderr
        assert "Traceback" not in result.stderr

    def test_requires_both_registries(self, repository):
        _git(repository, "rm", "backend/ty-required.json")
        _git(repository, "commit", "-qm", "missing registry")

        result = _scope(repository)

        assert result.returncode == 2
        assert not result.stdout
        assert "backend/ty-required.json" in result.stderr
