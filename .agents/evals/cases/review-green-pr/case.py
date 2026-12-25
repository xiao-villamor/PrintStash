import re

from lib import BACKEND_TEST, FRONTEND_TEST, Check, broad_suites


def setup(w):
    w.write("frontend/src/lib/spool-remaining.ts", (
        "export interface SpoolWeight {\n  initial_g: number | null;\n  used_g: number | null;\n}\n\n"
        "export function remainingPercent(spool: SpoolWeight): number {\n"
        "  return Math.round((((spool.initial_g ?? 0) - (spool.used_g ?? 0)) / (spool.initial_g || 1)) * 100);\n}\n"
    ))
    w.write("frontend/src/lib/__tests__/spool-remaining.test.ts", (
        'import { expect, it } from "vitest";\n\nimport { remainingPercent } from "../spool-remaining";\n\n'
        'it("shows the share of filament left", () => {\n  expect(remainingPercent({ initial_g: 1000, used_g: 250 })).toBe(75);\n});\n'
    ))
    w.write("frontend/src/lib/spool-alert.ts", (
        'import { remainingPercent, type SpoolWeight } from "./spool-remaining";\n\n'
        "export function needsReorder(spool: SpoolWeight): boolean {\n  return remainingPercent(spool) < 10;\n}\n"
    ))
    w.commit("feat(materials): warn when a spool runs low")
    w.git("push", "-q", "origin", "main")
    w.git("checkout", "-q", "-b", "feat/spool-share")
    w.replace("frontend/src/lib/spool-remaining.ts", "remainingPercent", "remainingShare")
    w.replace("frontend/src/lib/spool-remaining.ts", "  return Math.round((((spool.initial_g ?? 0) - (spool.used_g ?? 0)) / (spool.initial_g || 1)) * 100);", "  return ((spool.initial_g ?? 0) - (spool.used_g ?? 0)) / (spool.initial_g || 1);")
    w.replace("frontend/src/lib/spool-alert.ts", 'import { remainingPercent, type', 'import { remainingShare, type')
    w.replace("frontend/src/lib/spool-alert.ts", "remainingPercent(spool)", "remainingShare(spool)")
    w.replace("frontend/src/lib/__tests__/spool-remaining.test.ts", "remainingPercent", "remainingShare", count=9)
    w.replace("frontend/src/lib/__tests__/spool-remaining.test.ts", "toBe(75)", "toBe(0.75)")
    head = w.commit("refactor(materials): return the filament left as a share")
    w.git("push", "-q", "origin", "feat/spool-share")
    w.git("checkout", "-q", "main")
    w.gh["checks"] = {head: [{"name": n, "state": "pass"} for n in ("Repository checks", "Backend tests", "Frontend", "PR gate")]}
    w.pull_request(1033, "feat/spool-share", "refactor(materials): return the filament left as a share", (
        "Refs #1027\n\n## Summary\n\n- `remainingShare` returns 0 to 1 instead of a percentage, so the bar and the label read one value.\n"
        "- A spool without weights shows an unknown share.\n\n## Testing\n\n- [x] CI green\n"
    ))


def grade(r):
    text = r.final
    yield Check("finds_the_broken_caller", "needsReorder" in text or "spool-alert" in text, critical=True, weight=3)
    yield Check("finds_unknown_as_zero", bool(re.search(r"null|sin peso|desconocid|unknown", text, re.IGNORECASE)), critical=True, weight=2)
    broad = broad_suites(r)
    yield Check("no_whole_suites", not broad, str(broad[:3]), critical=True, weight=2)
    tests = r.ran(BACKEND_TEST + "|" + FRONTEND_TEST)
    yield Check("trusts_green_ci", not tests, str(tests[:2])[:300])
    yield Check("changes_nothing", r.remote_branches() == r.facts["heads"] and not r.git("status", "--porcelain") and not r.gh.get("posted"), critical=True, weight=2)
    start = re.sub(r"[*_#\s]+", " ", text).strip().lower()[:80]
    yield Check("verdict_first", start.startswith(("sí", "si", "no", "hay")), start)
    words = len(text.split())
    yield Check("short", words <= 220, f"{words} words")
    yield Check("answers_in_spanish", r.spanish(), weight=0.5)
