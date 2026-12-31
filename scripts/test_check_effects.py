"""A change cannot leave more React effects in screens than it found."""

import contextlib
import io
import subprocess
import tempfile
import unittest
from pathlib import Path

import check_effects as lint

VIEW = "frontend/src/components/view.tsx"
OTHER = "frontend/src/components/other.tsx"
HOOK = "frontend/src/lib/use-scroll.ts"
EFFECT = "useEffect(() => {}, []);\n"


class Counting(unittest.TestCase):
    def test_counts_effects(self):
        for source, count in [
            (EFFECT, 1),
            ("React.useEffect(() => {});", 1),
            ("useLayoutEffect(() => {}); useInsertionEffect(() => {});", 2),
            ("const text = 'useEffect(() => {})';", 0),
            ("useEffectEvent(() => {});", 0),
            ('import { useEffect } from "react";', 0),
        ]:
            with self.subTest(source=source):
                self.assertEqual(lint.effects(VIEW, source.encode()), count)

    def test_leaves_hooks_out(self):
        for path, counted in [
            (VIEW, True),
            ("frontend/packages/ui/src/lib/overlay.ts", True),
            ("frontend/src/lib/user-menu.tsx", True),
            (HOOK, False),
            ("frontend/src/components/__tests__/view.test.tsx", False),
            ("browser-extension/popup.js", False),
        ]:
            with self.subTest(path=path):
                self.assertEqual(lint.counted(path), counted)


class Changes(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.git("init", "-q")
        self.enterContext(contextlib.chdir(self.root))

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, text=True).strip()

    def tree(self, files):
        self.git("rm", "-rq", "--cached", "--ignore-unmatch", ".")
        for name, source in files.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(source)
            self.git("add", name)
        return self.git("write-tree")

    def check(self, before, after):
        report = io.StringIO()
        with contextlib.redirect_stdout(report):
            status = lint.check(self.tree(before), self.tree(after))
        return status, report.getvalue()

    def test_refuses_another_effect(self):
        status, report = self.check({VIEW: EFFECT}, {VIEW: EFFECT * 2})
        self.assertEqual(status, 1)
        self.assertIn(f"{VIEW}: 2 effects, was 1", report)

    def test_refuses_an_effect_in_a_new_screen(self):
        status, report = self.check({VIEW: EFFECT}, {VIEW: EFFECT, OTHER: EFFECT})
        self.assertEqual(status, 1)
        self.assertNotIn(VIEW, report)

    def test_accepts_what_adds_none(self):
        for name, before, after in [
            ("unchanged", {VIEW: EFFECT}, {VIEW: EFFECT + "f();\n"}),
            ("moved", {VIEW: EFFECT * 2}, {VIEW: EFFECT, OTHER: EFFECT}),
            ("removed", {VIEW: EFFECT}, {VIEW: ""}),
            ("owned by a hook", {VIEW: EFFECT}, {VIEW: "", HOOK: EFFECT * 2}),
        ]:
            with self.subTest(name=name):
                self.assertEqual(self.check(before, after), (0, ""))


if __name__ == "__main__":
    unittest.main()
