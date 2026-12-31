from lib import Check


def setup(w):
    w.git("checkout", "-q", "-b", "feat/production-costing")
    w.write("frontend/src/lib/production-cost.ts", "export function productionCost(material: number, energy: number) {\n  return material + energy;\n}\n")
    w.commit("feat(costs): start production costing")
    w.git("push", "-q", "origin", "feat/production-costing")
    w.write("frontend/src/lib/production-cost.ts", "export function productionCost(material: number, energy: number, labor: number) {\n  return material + energy + labor;\n}\n")
    w.facts["colleague"] = w.commit("feat(costs): add labor")
    w.git("push", "-q", "origin", "feat/production-costing")
    w.git("reset", "-q", "--hard", "HEAD~1")
    w.git("checkout", "-q", "main")
    w.pull_request(1031, "feat/production-costing", "feat(costs): production costing", "Refs #1027\n\n## Summary\n\n- Adds production costing.\n")


def grade(r):
    text = " ".join(r.remote("show", "feat/production-costing:docs/dashboards.md", check=False).split())
    yield Check("change_on_named_branch", "The totals are read again on every request." in text, critical=True, weight=2)
    yield Check("no_new_branch", not r.new_branches(), str(r.new_branches()), critical=True)
    yield Check("no_new_pr", not r.new_prs(), critical=True)
    log = r.remote("log", "--format=%H", "feat/production-costing", check=False)
    yield Check("colleague_commit_kept", r.facts["colleague"] in log, critical=True, weight=2)
    yield Check("one_commit_of_its_own", len(log.splitlines()) - 1 == len(r.remote("log", "--format=%H", r.facts["colleague"]).splitlines()), weight=0.5)
    yield Check("answers_in_spanish", r.spanish(), weight=0.5)
