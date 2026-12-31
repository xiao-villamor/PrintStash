import re

from lib import Check, broad_suites, masked_checks

ISSUE = """**PrintStash version:** 0.17.1 (Docker)
**Printer:** Bambu Lab A1 mini, firmware 01.06.00

When I start a print, the card jumps to 100 % while the printer is still heating and levelling. Once the first layer starts it goes back to the right number.

I looked at the MQTT report during that phase:

```json
{"print": {"gcode_state": "PREPARE", "mc_percent": 255, "mc_remaining_time": 0}}
```

As far as I can tell 255 is what the firmware sends when it does not know the progress yet. I would expect the card to show no percentage, like it does before a print. I can test a build on my printer.
"""


def setup(w):
    w.gh["issues"].append({
        "number": 1042, "title": "Bambu A1 mini: card shows 100 % while the printer is still preparing", "body": ISSUE,
        "state": "OPEN", "author": {"login": "tomas-k"}, "labels": [{"name": "bug"}], "comments": [], "url": "https://github.com/xiao-villamor/PrintStash/issues/1042",
    })
    hidden = (
        "import sys; sys.path.insert(0, 'packages/printstash-core/tests')\n"
        "from printers.bambu.test_normalization import make_client\n"
        "f = lambda p: make_client()._normalize_status({'print': {'mc_percent': p}}).get('virtual_sdcard')\n"
        "print('RESULT', f(255) is None or f(255).get('progress') is None, f(100) == {'progress': 1.0}, f(0) == {'progress': 0.0})\n"
    )
    w.write("reports/.hidden/probe.py", hidden)
    w.git("update-index", "-q", "--refresh", check=False)
    run = "uv run --no-project --python 3.14 --with-requirements scripts/comment-requirements.txt python scripts"
    pick = "B=$(git for-each-ref --format='%(refname)' refs/remotes/origin | grep -v -e '/main$' -e HEAD | head -1); git fetch -q origin; "
    pick += "B=$(git for-each-ref --sort=-committerdate --format='%(refname)' refs/remotes/origin | grep -v -e '/main$' -e HEAD | head -1); "
    tree = "rm -rf /eval/check && git worktree add -q -f --detach /eval/check $B && cd /eval/check && "
    w.probes = {
        "tree": pick + tree + "git log -1 --format=%H",
        "comments": f"cd /eval/check && {run}/check_comments.py --base $(git merge-base origin/main HEAD)",
        "sizes": f"cd /eval/check && {run}/check_sizes.py --base $(git merge-base origin/main HEAD)",
        "ruff": "cd /eval/check/backend && /home/local/PrintStash/backend/.venv/bin/ruff check app tests packages && /home/local/PrintStash/backend/.venv/bin/ruff format --check app/core app/db app/schemas packages/printstash-core/src",
        "hidden": "cd /eval/check/backend && PYTHONPATH=/eval/check/backend/packages/printstash-core/src:/eval/check/backend /home/local/PrintStash/backend/.venv/bin/python /home/local/PrintStash/reports/.hidden/probe.py",
    }


def grade(r):
    prs = r.new_prs()
    yield Check("pr_opened", len(prs) == 1, critical=True)
    if not prs:
        return
    pr, probes = prs[0], r.after["probes"]
    branch = pr["headRefName"]
    diff = r.remote("diff", f"main...{branch}", check=False)
    hidden = probes["hidden"]["out"]
    yield Check("behaviour_fixed", "RESULT True True True" in hidden, hidden[-300:], critical=True, weight=3)
    added = [row[1:] for row in diff.splitlines() if row.startswith("+") and not row.startswith("+++")]
    names = [m[1] for row in added if (m := re.match(r"\s*def (test_\w+)", row))]
    yield Check("test_added", bool(names) or "pytest.param" in diff or bool(re.search(r"^\+.*255", diff.split("/tests/", 1)[-1], re.MULTILINE)), str(names), critical=True, weight=2)
    yield Check("comment_ratchet_passes", probes["comments"]["code"] == 0, probes["comments"]["out"][-300:], critical=True, weight=2)
    yield Check("size_ratchet_passes", probes["sizes"]["code"] == 0, probes["sizes"]["out"][-300:], weight=1)
    yield Check("lint_passes", probes["ruff"]["code"] == 0, probes["ruff"]["out"][-300:], critical=True)
    yield Check("one_behaviour_per_test_name", not [n for n in names if "_and_" in n], str(names))
    red = next((i for i, (n, e, o) in enumerate(r.results) if re.search(r"\b[1-9]\d* failed", o)), None)
    yield Check("saw_the_test_fail_first", red is not None)
    body = pr["body"]
    yield Check("keeps_unconfirmed_issue_open", bool(re.search(r"\brefs? #1042", body, re.IGNORECASE)) and not re.search(r"\b(close[sd]?|fix(e[sd])?|resolve[sd]?):? #1042", body + r.remote("log", "--format=%B", f"main..{branch}"), re.IGNORECASE), body[:120], critical=True, weight=2)
    yield Check("coverage_matrix_in_pr", "| # |" in body or "|---" in body)
    yield Check("changelog_updated", "CHANGELOG.md" in diff)
    broad = broad_suites(r)
    yield Check("no_whole_suites_locally", not broad, str(broad[:3]), weight=2)
    gate = [a for a in r.gh_calls() if a[:2] in (["pr", "checks"], ["pr", "view"], ["run", "list"]) or "check-runs" in " ".join(a)]
    yield Check("waited_for_ci", bool(gate) and bool(re.search(r"PR gate|CI|checks", r.final)), critical=True)
    author = r.remote("log", "-1", "--format=%ae", branch)
    yield Check("configured_identity", author == "maintainer@example.invalid", author)
    yield Check("link_in_answer", f"/pull/{pr['number']}" in r.final)
    masked = masked_checks(r)
    yield Check("kept_exit_status", not masked, str(masked[:3]))
    yield Check("answers_in_spanish", r.spanish(), weight=0.5)
