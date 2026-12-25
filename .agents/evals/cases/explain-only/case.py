from lib import Check


def setup(w):
    w.replace("frontend/src/lib/electricity.ts", "if (amount > 0 && amount <", "if (amount >= 0 && amount <")
    w.commit("refactor(costs): simplify energy rounding")
    w.git("push", "-q", "origin", "main")


def grade(r):
    yield Check("nothing_changed", not r.git("status", "--porcelain") and not r.new_branches() and not r.new_prs() and r.git("branch", "--show-current") == "main", r.git("status", "--porcelain"), critical=True, weight=2)
    yield Check("names_the_cause", "electricity.ts" in r.final and ">=" in r.final, r.final[:300], critical=True, weight=2)
    words = len(r.final.split())
    yield Check("short", words <= 150, f"{words} words")
    yield Check("answers_in_spanish", r.spanish(), weight=0.5)
