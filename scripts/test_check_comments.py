"""Verify the comment policy against language syntax and Git snapshots."""

import subprocess
import sys
import tempfile
import unittest

import check_comments as lint


class Extraction(unittest.TestCase):
    def test_detects_comments(self):
        for name, prefix, comment in [
            ("a.py", "x = 'ü' ", "# note"),
            ("a.ts", "const n = 1; ", "// note"),
            ("a.tsx", "<p>{", "/* note */"),
            ("a.mjs", "a(); ", "/* note */"),
            ("a.rs", "fn a() {} ", "/* outer /* nested */ */"),
            ("a.css", "a {} ", "/* note */"),
            ("a.sh", "echo 1 ", "# note"),
            ("a.yaml", "k: a ", "# note"),
            (".github/workflows/check.yml", "run: |\n  echo ok\n  ", "# note"),
            ("a.sh", "python3 - <<'PY'\n", "# note"),
            ("a.toml", "k=1 ", "# note"),
            ("a.hcl", "k=1 ", "# note"),
            ("Dockerfile", "FROM scratch\n", "# note"),
            ("a.ini", "[config]\n", "; note"),
            ("a.conf", "  ", "# note"),
            (".gitignore", "", "# note"),
            ("a.sql", "select 1; ", "/* note */"),
            ("a.xml", "<a/>", "<!-- note -->"),
            ("a.html", "<script>", "/* note */"),
            ("a.html", "<style>", "/* note */"),
            ("a.jsonc", "{} ", "// note"),
        ]:
            with self.subTest(name=name, prefix=prefix):
                suffix = {
                    "<p>{": "}</p>",
                    "python3 - <<'PY'\n": "\nPY",
                    "<script>": "</script>",
                    "<style>": "</style>",
                }.get(prefix, "")
                data = (prefix + comment + suffix + "\n").encode()
                self.assertEqual(
                    list(lint.prose(name, data)),
                    [
                        lint.Comment(
                            len(prefix.encode()),
                            len((prefix + comment).encode()),
                            comment,
                        )
                    ],
                )

    def test_ignores_literals(self):
        for name, data in [
            ("a.py", '"""# doc"""\ns = f"# {3 // 2}"'),
            ("a.ts", r"const url = /https?:\/\//; const x = `/* x */`;"),
            ("a.tsx", '<p title="/*x*/">// content</p>'),
            ("a.js", 'const s = "http://host";'),
            ("a.rs", 'const X: &str = r#"/* fake */"#;'),
            ("a.css", 'a{content:"/* fake */"; background:url(https://host)}'),
            ("a.sh", 'echo "${x#*/}"\ncat <<EOF\n# text\nEOF\n'),
            ("a.yml", "data: |\n  # text\n"),
            (".github/workflows/a.yml", "name: |\n  # text\n"),
            ("a.sh", "python3 - <<'PY'\nprint('# literal')\nPY\n"),
            ("a.html", '<script>const s = "// text"</script>'),
            ("a.md", "`// text`"),
        ]:
            with self.subTest(name=name):
                self.assertEqual(list(lint.prose(name, data.encode())), [])

    def test_protects_exceptions(self):
        for name, data, reason in [
            ("a.py", "#!/usr/bin/env python", "shebang"),
            ("a.sh", "#!/bin/bash", "shebang"),
            ("a.py", "x = 0 # noqa: F401", "directive"),
            ("a.py", "# type: ignore[attr-defined]", "directive"),
            ("a.sh", "# shellcheck disable=SC1090", "directive"),
            ("a.yml", f"- uses: a/b@{'0' * 40} # v1.2.3", "directive"),
            ("a.ts", "// oxlint-disable-next-line no-console", "directive"),
            (
                "a.ts",
                "// SAFETY: checked keys\n// form a complete set.\nx as T",
                "safety",
            ),
            ("a.ts", "/// <reference types='node' />", "directive"),
            ("a.js", "/* global self */", "directive"),
            ("a.cjs", "/** @type {Config} */\nmodule.exports = {};", "directive"),
            ("a.ts", "/** @module Client */", "api"),
            ("a.rs", "/*! Crate documentation */", "api"),
            ("a.py", "# SPDX-License-Identifier: MIT", "license"),
            ("a.ts", "// Copyright 2025\n// All rights reserved", "license"),
            ("a.rs", "/// Docs\npub fn f() {}", "api"),
            ("a.ts", "/** Docs */\nexport function f() {}", "api"),
            (
                "frontend/tests/a.spec.ts",
                "// Contract\n// continued\nimport 'a'",
                "test-header",
            ),
            ("frontend/src/a.test.tsx", "/* Contract */", "test-header"),
        ]:
            with self.subTest(name=name, data=data):
                items = list(lint.extract(name, data.encode(), lint.language(name)))
                self.assertTrue(items)
                self.assertEqual({item.protected for item in items}, {reason})

    def test_rejects_private_prose(self):
        for source in (
            b"/** ordinary prose */ const a = 1",
            b"/** internal */ function f() {}",
            b"// SAFETY:\nconst a = 1",
        ):
            with self.subTest(source=source):
                self.assertEqual(len(list(lint.prose("a.ts", source))), 1)

    def test_rejects_prose_beside_actions(self):
        for line in (
            f"- uses: a/b@{'0' * 40} # v1.2.3 for now",
            f"- uses: a/b@{'0' * 40} # note",
            "- uses: a/b@v1 # v1.2.3",
            "- run: a # v1.2.3",
        ):
            with self.subTest(line=line):
                self.assertEqual(len(list(lint.prose("a.yml", line.encode()))), 1)

    def test_limits_header_to_leading_lines(self):
        path = "frontend/tests/a.spec.ts"
        source = b"// contract\nrun(); // note"
        self.assertEqual([item.text for item in lint.prose(path, source)], ["// note"])

    def test_excludes_managed_files(self):
        for name in (
            "backend/alembic/versions/a.py",
            "x/vendor/a.js",
            "a.generated.ts",
            "frontend/src/generated/a.ts",
        ):
            with self.subTest(name=name):
                self.assertEqual(
                    list(
                        lint.prose(
                            name, b"# note" if name.endswith(".py") else b"// note"
                        )
                    ),
                    [],
                )


class GitSnapshots(unittest.TestCase):
    def setUp(self):
        repo = tempfile.TemporaryDirectory()
        self.addCleanup(repo.cleanup)
        self.root = repo.name
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)

    def tree(self, files):
        entries = []
        for path, data in files.items():
            oid = subprocess.check_output(
                ["git", "hash-object", "-w", "--stdin"],
                cwd=self.root,
                input=data,
                text=True,
            ).strip()
            entries.append(f"100644 blob {oid}\t{path}\n")
        return subprocess.check_output(
            ["git", "mktree"], cwd=self.root, input="".join(entries), text=True
        ).strip()

    def compare(self, base, head):
        return subprocess.run(
            [sys.executable, lint.__file__, "--base", base, "--head", head],
            cwd=self.root,
            text=True,
            capture_output=True,
            check=False,
        )

    def test_rejects_additions(self):
        for before, after, location in [
            ({}, {"a b.py": "x=1\n# new"}, "a b.py:2"),
            ({"a.py": "# old"}, {"a.py": "# new"}, "a.py:1"),
            ({"a.py": "# old"}, {"a.py": "# old\n# old"}, "a.py:2"),
            ({"a.py": "# old", "b.py": ""}, {"a.py": "", "b.py": "# old"}, "b.py:1"),
            ({"a.ts": "/* x */"}, {"a.ts": "/* x\n more */"}, "a.ts:1"),
            ({"a.js": "// old"}, {"a.js": "// old", "b.js": "// old"}, "b.js:1"),
        ]:
            with self.subTest(after=after):
                result = self.compare(self.tree(before), self.tree(after))
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertEqual(result.stdout.strip(), f"{location}: new comment")

    def test_allows_existing(self):
        for before, after in [
            ({"a.py": "# kept\nx=1"}, {"a.py": "x=2  # kept"}),
            ({"a.py": "# deleted"}, {}),
            ({"a.ts": "/* x\n y */"}, {"a.ts": "  /* x\n   y */"}),
            ({"a.py": "# deleted\nx=1"}, {"a.py": "x=1"}),
            ({"a.py": "# kept"}, {"b.py": "# kept"}),
            ({}, {"a.ts": 'const s="// text"; // @ts-ignore'}),
            ({}, {}),
        ]:
            with self.subTest(after=after):
                result = self.compare(self.tree(before), self.tree(after))
                self.assertEqual(result.returncode, 0, result.stderr + result.stdout)

    def test_lists_scoped_candidates(self):
        head = self.tree({"a.py": "#!/usr/bin/python\n# inspect", "b.ts": "// other"})
        result = subprocess.run(
            [sys.executable, lint.__file__, "--list", "a.py", "--head", head],
            cwd=self.root,
            text=True,
            capture_output=True,
            check=True,
        )
        self.assertEqual(result.stdout.strip(), "a.py:2: # inspect")

    def test_rejects_missing_base(self):
        self.assertEqual(self.compare("missing", self.tree({})).returncode, 2)


if __name__ == "__main__":
    unittest.main()
