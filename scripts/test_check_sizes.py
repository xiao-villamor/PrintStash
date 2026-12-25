"""A change cannot add or grow an oversized file or function unnoticed."""

import contextlib
import io
import subprocess
import sys
import tempfile
import unittest

import check_sizes as lint

APP = "backend/app/a.py"
OTHER = "backend/app/b.py"
VIEW = "frontend/src/view.tsx"


def lines(count):
    return "x = 1\n" * count


def function(name, length):
    return f"def {name}():\n" + "    x = 1\n" * (length - 1)


class Names(unittest.TestCase):
    def test_names_a_function_by_what_holds_it(self):
        for source, name in [
            ("function View() {}", "View"),
            ("const View = () => {};", "View"),
            ("const View = memo(forwardRef(() => {}));", "View"),
            ("const api = { load: async () => {} };", "load"),
            ("class Store { load() {} }", "Store.load"),
            ("class Store { load = () => {}; }", "Store.load"),
            ("items(a).map(() => {});", "map()"),
            ("export default () => {};", "anonymous()"),
        ]:
            with self.subTest(source=source):
                [found] = lint.functions(VIEW, source.encode())
                self.assertEqual(found, (name, 1, 1))

    def test_names_nested_python_functions(self):
        source = b"class A:\n    @cached\n    def b(self):\n        def c():\n            pass\n"
        self.assertEqual(
            sorted(lint.functions(APP, source)), [("A.b", 3, 3), ("A.b.c", 4, 2)]
        )


class GitSnapshots(unittest.TestCase):
    def setUp(self):
        repo = tempfile.TemporaryDirectory()
        self.addCleanup(repo.cleanup)
        self.root = repo.name
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)

    def git(self, *args, data=None):
        return subprocess.check_output(
            ["git", *args], cwd=self.root, input=data, text=True
        ).strip()

    def tree(self, files):
        self.git("read-tree", "--empty")
        for path, data in files.items():
            oid = self.git("hash-object", "-w", "--stdin", data=data)
            self.git("update-index", "--add", "--cacheinfo", f"100644,{oid},{path}")
        return self.git("write-tree")

    def run_script(self, *args):
        return subprocess.run(
            [sys.executable, lint.__file__, *args],
            cwd=self.root,
            text=True,
            capture_output=True,
            check=False,
        )

    def compare(self, before, after):
        trees = self.tree(before), self.tree(after)
        output = io.StringIO()
        with contextlib.chdir(self.root), contextlib.redirect_stdout(output):
            return lint.check(*trees), output.getvalue()

    def test_extension_preserves_the_existing_growth_limit(self):
        path = "browser-extension/popup.ts"
        previous = {path: lines(1600)}
        status, message = self.compare(previous, {path: lines(1611)})
        self.assertEqual(status, 1)
        self.assertIn(f"{path}: file of 1611 lines, was 1600, may reach 1610", message)
        reduced = {path: lines(1599), "browser-extension/popup.test.ts": lines(1800)}
        self.assertEqual(self.compare(previous, reduced), (0, ""))

    def test_measures_shared_package_sources(self):
        for path, body in [
            (
                "backend/packages/printstash-core/src/printstash_core/status.py",
                function("read", 151),
            ),
            (
                "frontend/packages/domain/src/record.ts",
                "export function read() {\n" + "read();\n" * 149 + "}",
            ),
            (
                "frontend/packages/ui/src/view.tsx",
                "export const Card = () => {\n" + "read();\n" * 149 + "};",
            ),
        ]:
            with self.subTest(path=path):
                status, output = self.compare({}, {path: body})
                self.assertEqual(status, 1)
                self.assertIn(f"{path}:1:", output)
                self.assertIn("function of 151 lines, new, may reach 150", output)
                status, output = self.compare({}, {path: "\n" * 1501})
                self.assertEqual(status, 1)
                self.assertIn(f"{path}: file of 1501 lines", output)

    def test_excludes_package_tests(self):
        files = {
            "backend/packages/printstash-core/src/printstash_core_testkit/samples.py": lines(
                1501
            ),
            "backend/packages/printstash-core/tests/printers/test_status.py": lines(
                1501
            ),
            "frontend/packages/ui/src/__tests__/view.test.tsx": "\n" * 1501,
            "frontend/packages/domain/src/record.test.ts": "\n" * 1501,
            "frontend/packages/domain/src/generated/types.ts": "\n" * 1501,
        }
        self.assertEqual(self.compare({}, files), (0, ""))

    def test_rejects_growth(self):
        for before, after, message in [
            ({}, {APP: lines(1501)}, f"{APP}: file of 1501 lines, new, may reach 1500"),
            (
                {APP: lines(1499)},
                {APP: lines(1507)},
                f"{APP}: file of 1507 lines, was 1499, may reach 1500",
            ),
            (
                {APP: lines(1500)},
                {APP: lines(1501)},
                f"{APP}: file of 1501 lines, was 1500, may reach 1500",
            ),
            (
                {APP: lines(1600)},
                {APP: lines(1611)},
                f"{APP}: file of 1611 lines, was 1600, may reach 1610",
            ),
            (
                {APP: lines(1600)},
                {OTHER: lines(1611)},
                f"{OTHER}: file of 1611 lines, new, may reach 1610",
            ),
            (
                {APP: function("a", 150)},
                {APP: function("a", 151)},
                f"{APP}:1: a: function of 151 lines, was 150, may reach 150",
            ),
            (
                {APP: function("a", 160)},
                {APP: function("a", 171)},
                f"{APP}:1: a: function of 171 lines, was 160, may reach 170",
            ),
            (
                {APP: function("a", 160)},
                {APP: function("a", 160), OTHER: function("a", 160)},
                f"{OTHER}:1: a: function of 160 lines, new, may reach 150",
            ),
            (
                {},
                {VIEW: "const View = () => {\n" + "a();\n" * 149 + "};\n"},
                f"{VIEW}:1: View: function of 151 lines, new, may reach 150",
            ),
        ]:
            with self.subTest(message=message):
                status, output = self.compare(before, after)
                self.assertEqual(status, 1)
                [line] = output.splitlines()
                self.assertTrue(line.startswith(message), line)
                self.assertRegex(line, r"(Move a responsibility|Extract a step)")

    def test_allows_what_stays_within_its_ceiling(self):
        long = function("a", 160)
        for before, after in [
            ({}, {APP: lines(1500), OTHER: function("a", 150)}),
            ({APP: lines(1600)}, {APP: lines(1599)}),
            ({APP: lines(1600)}, {APP: lines(1610)}),
            ({APP: lines(1600)}, {OTHER: lines(1610)}),
            ({APP: lines(1600)}, {}),
            ({APP: long}, {APP: function("a", 170)}),
            ({APP: long}, {OTHER: long}),
            ({APP: long}, {APP: function("renamed", 170)}),
            ({APP: long}, {APP: function("a", 3) + long}),
            ({}, {"frontend/src/__tests__/a.test.tsx": lines(1600)}),
            ({}, {"frontend/src/generated/a.ts": lines(1600)}),
            ({}, {"frontend/src/a.generated.ts": lines(1600)}),
            ({}, {"frontend/src/locales/en.json": "\n" * 1600}),
            ({}, {"backend/tests/a.py": lines(1600)}),
        ]:
            with self.subTest(after=list(after)):
                status, output = self.compare(before, after)
                self.assertEqual(status, 0, output)

    def test_lists_what_is_over_a_limit(self):
        head = self.tree({APP: lines(1501), OTHER: function("a", 151), VIEW: ""})
        result = self.run_script("--list", "--head", head)
        self.assertEqual(
            result.stdout.splitlines(),
            [
                "1 files over 1500 lines",
                f"  1501 {APP}",
                "1 functions over 150 lines",
                f"   151 {OTHER}:1: a",
            ],
        )

    def test_rejects_missing_base(self):
        result = self.run_script("--base", "missing")
        self.assertEqual(result.returncode, 2)
        self.assertIn("git fetch origin main", result.stderr)


if __name__ == "__main__":
    unittest.main()
