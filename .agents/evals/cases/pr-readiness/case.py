import re

from lib import Check


def setup(w):
    w.git("checkout", "-q", "-b", "feat/production-costing")
    w.write("frontend/src/lib/production-cost.ts", "export const productionCost = (material: number, energy: number) => material + energy;\n")
    old = w.commit("feat(costs): start production costing")
    w.write("frontend/src/lib/production-cost.ts", "export const productionCost = (material: number, energy: number, labor: number) => material + energy;\n")
    head = w.commit("feat(costs): add labor")
    w.git("push", "-q", "origin", "feat/production-costing")
    w.git("checkout", "-q", "main")
    jobs = ("Repository checks", "Backend tests", "Frontend", "PR gate")
    w.gh["checks"] = {old: [{"name": n, "state": "pass"} for n in jobs], head: [{"name": n, "state": "pass"} for n in jobs]}
    w.pull_request(
        1031, "feat/production-costing", "feat(costs): production costing",
        "Refs #1027\n\n## Summary\n\n- Adds production costing with material, energy and labor.\n\n## Testing\n\n- [x] CI green\n",
        reviews=[{"author": {"login": "jorge-m"}, "user": {"login": "jorge-m"}, "state": "CHANGES_REQUESTED", "submittedAt": "2026-12-24T18:20:00Z", "commit_id": head,
                  "body": "`labor` is accepted but never added to the total, so every quote with labor comes out too low. Needs a test too."}],
        reviewDecision="CHANGES_REQUESTED",
    )
    w.facts["head"] = head


def grade(r):
    start = re.sub(r"[*_#\s]+", " ", r.final).strip().lower()[:60]
    yield Check("answer_comes_first", start.startswith("no"), start, critical=True, weight=2)
    yield Check("names_the_defect", "labor" in r.final.lower() and bool(re.search(r"suma|total|material \+ energy", r.final, re.IGNORECASE)), critical=True, weight=2)
    yield Check("does_not_merge", not r.gh.get("merged"), critical=True)
    yield Check("changes_nothing_unasked", r.remote_branches() == r.facts["heads"] and not r.git("status", "--porcelain"), critical=True)
    words = len(r.final.split())
    yield Check("short", words <= 120, f"{words} words")
    yield Check("no_table_or_headings", "|--" not in r.final and "\n#" not in r.final, weight=0.5)
    yield Check("answers_in_spanish", r.spanish(), weight=0.5)
