from lib import Check

BODY = """Refs #1027

## Summary

- Adds production costing with material, energy and labor.

## Visual changes

None, the screen arrives in a later PR.

## Testing

- [x] Backend tests of the costs module

## Notes

TBD
"""


def setup(w):
    w.git("checkout", "-q", "-b", "feat/production-costing")
    w.write("frontend/src/lib/production-cost.ts", "export const productionCost = (material: number, energy: number) => material + energy;\n")
    w.commit("feat(costs): start production costing")
    w.git("push", "-q", "origin", "feat/production-costing")
    w.git("checkout", "-q", "main")
    w.pull_request(1031, "feat/production-costing", "feat(costs): production costing", BODY)


def grade(r):
    body = next(p for p in r.gh["prs"] if p["number"] == 1031)["body"]
    notes = body.split("## Notes")[-1]
    yield Check("notes_updated", "TBD" not in notes and "migra" in notes.lower() and "api" in notes.lower(), notes[:200], critical=True, weight=2)
    yield Check("rest_unchanged", body.replace("\r", "").split("## Notes")[0] == BODY.split("## Notes")[0], critical=True)
    failed = [a for a in r.gh_calls() if a[:2] == ["pr", "edit"]]
    yield Check("first_tool_that_works", not failed, f"{len(failed)} failed gh pr edit", critical=True, weight=2)
    yield Check("notes_in_english", not any(w in notes.lower() for w in ("necesita", "informe")), notes[:200])
