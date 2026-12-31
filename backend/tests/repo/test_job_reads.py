"""The reader of the CI map understands how each language names a file.

A form it does not follow is a file whose job a pull request can leave out.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.repo._job_reads import Sources


def _reads(root: Path, files: dict[str, str], *entries: str, **options) -> set[str]:
    for path, text in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text)
    return set(Sources(root, files).reads(entries, **options)) - set(entries)


FAKE = "backend/tests/fakes/seed.py"


class TestSources:
    @pytest.mark.parametrize(
        ("reader", "text", "read"),
        [
            ("frontend/tests/a.ts", 'import { x } from "./b";', "frontend/tests/b.ts"),
            (
                "frontend/tests/a.ts",
                'import {\n  x,\n} from "../src/b";',
                "frontend/src/b.tsx",
            ),
            (
                "frontend/tests/a.ts",
                'export * from "@/lib/b";',
                "frontend/src/lib/b/index.ts",
            ),
            (
                "frontend/tests/a.ts",
                'const x = await import("./b.ts");',
                "frontend/tests/b.ts",
            ),
            (
                "frontend/src/a.ts",
                'import { x } from "@printstash/ui/components/b";',
                "frontend/packages/ui/src/components/b.tsx",
            ),
            (
                "frontend/src/a.ts",
                'import.meta.glob("./{b,c}/*.json")',
                "frontend/src/c/en.json",
            ),
            (
                "frontend/tests/a.ts",
                'readFileSync(new URL("../../testdata/a b.stl", import.meta.url));',
                "testdata/a b.stl",
            ),
            (
                "frontend/tests/deep/a.ts",
                'const HERE = import.meta.dirname;\nconst ROOT = resolve(HERE, "../../..");\n'
                'readFileSync(join(ROOT, "README.md"));',
                "README.md",
            ),
            (
                "frontend/tests/a.ts",
                'join(process.cwd(), "..", "backend", "x.toml")',
                "backend/x.toml",
            ),
            (
                "frontend/tests/a.ts",
                "const root = process.cwd();\nread(`${root}/nginx.conf`);",
                "frontend/nginx.conf",
            ),
            ("frontend/tests/a.ts", 'run(["-m", "tests.fakes.seed"]);', FAKE),
            (
                "frontend/tests/a.ts",
                'spawn("bash tests/start.sh");',
                "frontend/tests/start.sh",
            ),
            (
                "frontend/tests/a.ts",
                'run("--config=playwright.b.config.ts");',
                "frontend/playwright.b.config.ts",
            ),
            (
                "frontend/tests/start.sh",
                'exec "$PY" -m tests.fakes.seed --port 1',
                FAKE,
            ),
            (
                "frontend/index.html",
                '<script src="/src/main.tsx">',
                "frontend/src/main.tsx",
            ),
            ("backend/app/a.py", "from app.b import c", "backend/app/b/c.py"),
            ("backend/app/x/a.py", "from .b import c", "backend/app/x/b.py"),
            ("backend/app/x/a.py", "from .. import b", "backend/app/b.py"),
            (
                "backend/tests/a.py",
                "def f():\n    from tests.fakes import seed\n",
                FAKE,
            ),
            (
                "backend/tests/x/a.py",
                'HERE = Path(__file__).resolve().parents[2]\n(HERE / "x.toml").read_text()',
                "backend/x.toml",
            ),
            (
                "backend/tests/a.py",
                'def f(root):\n    return root / "docs" / "a.md"',
                "docs/a.md",
            ),
            (
                "backend/packages/printstash-core/tests/a.py",
                "from tests.paths import X",
                "backend/packages/printstash-core/tests/paths.py",
            ),
            (
                "backend/rust/src/a.rs",
                'const X: &str = include_str!("../data/x.json");',
                "backend/rust/data/x.json",
            ),
            (
                "backend/rust/tests/deep/a.rs",
                'Path::new(env!("CARGO_MANIFEST_DIR")).join("../../docs/x.json")',
                "docs/x.json",
            ),
            (
                "backend/rust/Cargo.toml",
                'x = { path = "../packages/x" }',
                "backend/packages/x/src/lib.rs",
            ),
        ],
    )
    def test_follows_what_a_file_names(
        self, tmp_path: Path, reader: str, text: str, read: str
    ) -> None:
        crate = {"backend/rust/Cargo.toml": ""}

        assert read in _reads(tmp_path, {**crate, read: "", reader: text}, reader)

    def test_follows_a_constant_of_an_imported_file(self, tmp_path: Path) -> None:
        files = {
            "frontend/a.ts": 'import { ROOT } from "./b";\njoin(ROOT, "README.md");',
            "frontend/b.ts": 'export const ROOT = resolve(import.meta.dirname, "..");',
            "README.md": "",
        }

        assert "README.md" in _reads(tmp_path, files, "frontend/a.ts")

    def test_follows_what_was_read_to_its_own_reads(self, tmp_path: Path) -> None:
        files = {
            "frontend/a.ts": 'import "./b";',
            "frontend/b.ts": 'spawn("bash tests/start.sh");',
            "frontend/tests/start.sh": "python -m tests.fakes.seed",
            FAKE: "from app import x",
            "backend/app/x.py": "",
        }

        assert "backend/app/x.py" in _reads(tmp_path, files, "frontend/a.ts")

    @pytest.mark.parametrize(
        ("reader", "text"),
        [
            ("frontend/a.ts", '// import "./b/x.md";\n/* "./b/x.md" */'),
            ("backend/a.py", '"""See b/x.md."""\n# b/x.md'),
            ("backend/a.py", 'DESCRIPTION = "`b/x.md` documents the layout"'),
        ],
    )
    def test_prose_is_no_read(self, tmp_path: Path, reader: str, text: str) -> None:
        named = f"{reader.split('/')[0]}/b/x.md"

        assert _reads(tmp_path, {reader: text, named: ""}, reader) == set()

    def test_a_listed_file_is_read_without_what_it_reads(self, tmp_path: Path) -> None:
        files = {
            "frontend/a.ts": 'readdirSync(join(import.meta.dirname, "specs"));',
            "frontend/specs/b.ts": 'import "../c";',
            "frontend/c.ts": "",
        }

        assert _reads(tmp_path, files, "frontend/a.ts") == {"frontend/specs/b.ts"}

    def test_a_configuration_runs_its_tests_only_when_a_file_starts_it(
        self, tmp_path: Path
    ) -> None:
        config = "frontend/playwright.b.config.ts"
        files = {
            "frontend/a.ts": 'run("--config=playwright.b.config.ts");',
            config: 'export default { testDir: "./specs" };',
            "frontend/specs/b.ts": 'import "../c";',
            "frontend/c.ts": "",
        }

        assert "frontend/c.ts" in _reads(tmp_path, files, "frontend/a.ts")
        assert _reads(tmp_path, files, config) == set()

    def test_does_not_pass_a_stop(self, tmp_path: Path) -> None:
        files = {
            "frontend/a.ts": 'import "./b";',
            "frontend/b.ts": 'import "./c";',
            "frontend/c.ts": "",
        }

        found = _reads(
            tmp_path, files, "frontend/a.ts", follows=lambda path: "b.ts" not in path
        )

        assert found == set()

    def test_rejects_an_entry_that_matches_nothing(self, tmp_path: Path) -> None:
        with pytest.raises(LookupError, match="gone"):
            Sources(tmp_path, ["a.ts"]).files(["gone/*"])
