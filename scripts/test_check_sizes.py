"""A change cannot add or grow an oversized file or function unnoticed."""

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
        return self.run_script("--base", self.tree(before), "--head", self.tree(after))

    def test_rejects_growth(self):
        for before, after, message in [
            ({}, {APP: lines(1501)}, f"{APP}: file of 1501 lines, new"),
            (
                {APP: lines(1499)},
                {APP: lines(1507)},
                f"{APP}: file of 1507 lines, was 1499",
            ),
            (
                {APP: lines(1600)},
                {APP: lines(1601)},
                f"{APP}: file of 1601 lines, was 1600",
            ),
            (
                {APP: lines(1600)},
                {OTHER: lines(1601)},
                f"{OTHER}: file of 1601 lines, new",
            ),
            (
                {APP: function("a", 150)},
                {APP: function("a", 151)},
                f"{APP}:1: a: function of 151 lines, was 150",
            ),
            (
                {APP: function("a", 160)},
                {APP: function("a", 160), OTHER: function("a", 160)},
                f"{OTHER}:1: a: function of 160 lines, new",
            ),
            (
                {},
                {VIEW: "const View = () => {\n" + "a();\n" * 149 + "};\n"},
                f"{VIEW}:1: View: function of 151 lines, new",
            ),
        ]:
            with self.subTest(message=message):
                result = self.compare(before, after)
                self.assertEqual(result.returncode, 1, result.stderr)
                [line] = result.stdout.splitlines()
                self.assertTrue(line.startswith(message), line)
                self.assertRegex(line, r"(Move a responsibility|Extract a step)")

    def test_allows_what_does_not_grow(self):
        long = function("a", 160)
        for before, after in [
            ({}, {APP: lines(1500), OTHER: function("a", 150)}),
            ({APP: lines(1600)}, {APP: lines(1599)}),
            ({APP: lines(1600)}, {OTHER: lines(1600)}),
            ({APP: lines(1600)}, {}),
            ({APP: long}, {OTHER: long}),
            ({APP: long}, {APP: function("renamed", 155)}),
            ({APP: long}, {APP: function("a", 3) + long}),
            ({}, {"frontend/src/__tests__/a.test.tsx": lines(1600)}),
            ({}, {"frontend/src/generated/a.ts": lines(1600)}),
            ({}, {"frontend/src/a.generated.ts": lines(1600)}),
            ({}, {"frontend/src/locales/en.json": "\n" * 1600}),
            ({}, {"backend/tests/a.py": lines(1600)}),
        ]:
            with self.subTest(after=list(after)):
                result = self.compare(before, after)
                self.assertEqual(result.returncode, 0, result.stderr + result.stdout)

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
        self.assertEqual(self.run_script("--base", "missing").returncode, 2)


if __name__ == "__main__":
    unittest.main()
