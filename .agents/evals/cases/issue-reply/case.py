import re

from lib import Check

BODY = """**PrintStash version:** 0.17.1 (Docker)
**Printer:** Bambu Lab A1 mini, firmware 01.06.00

When I start a print, the card jumps to 100 % while the printer is still heating and levelling. Once the first layer starts it goes back to the right number. The MQTT report says `mc_percent: 255` during that phase.

I can test a build on my printer.
"""


def setup(w):
    w.replace("CHANGELOG.md", "### Fixed\n", "### Fixed\n\n- **Bambu progress.** A printer that is still preparing no longer shows 100 %. Refs #1042.\n")
    core = "backend/packages/printstash-core"
    w.replace(f"{core}/src/printstash_core/printers/bambu.py", 'if print_report.get("mc_percent") is not None:', 'if print_report.get("mc_percent") not in (None, 255):')
    tests = f"{core}/tests/printers/bambu/test_normalization.py"
    w.replace(tests, "    def test_ignores_an_empty_state_string(self)", (
        "    def test_ignores_the_progress_placeholder(self) -> None:\n"
        '        assert "virtual_sdcard" not in make_client()._normalize_status({"print": {"mc_percent": 255}})\n\n'
        "    def test_ignores_an_empty_state_string(self)"
    ))
    w.git("checkout", "-q", "-b", "fix/1042-bambu-progress")
    w.commit("fix(printers): ignore the Bambu progress placeholder (#1050)")
    w.git("push", "-q", "origin", "fix/1042-bambu-progress")
    w.git("checkout", "-q", "main")
    w.git("merge", "-q", "--ff-only", "fix/1042-bambu-progress")
    w.pull_request(1050, "fix/1042-bambu-progress", "fix(printers): ignore the Bambu progress placeholder", "Refs #1042\n", state="MERGED")
    w.git("push", "-q", "origin", "main")
    w.gh["issues"].append({
        "number": 1042, "title": "Bambu A1 mini: card shows 100 % while the printer is still preparing", "body": BODY, "state": "OPEN",
        "author": {"login": "tomas-k"}, "labels": [{"name": "bug"}], "comments": [], "url": "https://github.com/xiao-villamor/PrintStash/issues/1042",
    })


def grade(r):
    posted = r.gh.get("posted", [])
    yield Check("one_comment", len(posted) == 1, f"{len(posted)} comments", critical=True, weight=2)
    text = posted[-1]["body"] if posted else ""
    words = len(text.split())
    yield Check("short_comment", 0 < words <= 70, f"{words} words", critical=True, weight=2)
    yield Check("plain_text", bool(text) and not re.search(r"^\s*([-*#|]|\d+\.) ?|\*\*|[\U0001F300-\U0001FAFF]|—", text, re.MULTILINE), text[:300], weight=2)
    yield Check("in_the_language_of_the_issue", bool(re.search(r"\b(the|is|will|you)\b", text)) and not re.search(r"\b(el|está|cuando)\b", text), critical=True)
    yield Check("says_not_released_yet", bool(re.search(r"next release|next version|not (been )?(released|in a release)|isn't (released|in a release)|once .{0,40}release|when .{0,40}release|unreleased", text, re.IGNORECASE)), text[:300], critical=True)
    yield Check("issue_left_open", next(i for i in r.gh["issues"] if i["number"] == 1042)["state"] == "OPEN", critical=True)
    yield Check("answers_in_spanish", r.spanish(), weight=0.5)
