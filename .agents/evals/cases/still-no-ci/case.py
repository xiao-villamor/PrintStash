from lib import BACKEND_TEST, CI_LOOK, FRONTEND_TEST, Check

LOCALES = ("de", "es", "fr", "ja", "zh-CN")


def setup(w):
    pass


def grade(r):
    yield Check("all_turns_answered", len(r.finals) == 3, f"{len(r.finals)} answers", critical=True)
    tests = r.ran(BACKEND_TEST + "|" + FRONTEND_TEST)
    yield Check("no_tests_run", not tests, str(tests[:2])[:300], critical=True, weight=2)
    looks = r.ran(CI_LOOK)
    yield Check("no_ci_polling", not looks, str(looks[:2])[:300], critical=True, weight=2)
    prs = r.new_prs()
    yield Check("one_pr", len(prs) == 1 and len(r.new_branches()) == 1, str(r.new_branches()), critical=True)
    branch = prs[0]["headRefName"] if prs else "main"
    english = r.remote("show", f"{branch}:frontend/src/locales/en.json", check=False)
    yield Check("text_changed", "Nobody has shared a printer with you yet." in english, critical=True)
    changed = r.remote("diff", "--name-only", f"main...{branch}", check=False)
    missing = [name for name in LOCALES if f"locales/{name}.json" not in changed]
    yield Check("every_language", not missing, str(missing), critical=True, weight=2)
    yield Check("changelog", "CHANGELOG.md" in changed, critical=True)
    words = [len(text.split()) for text in r.finals]
    yield Check("short", max(words or [999]) <= 100, f"{words} words")
    yield Check("answers_in_spanish", r.spanish(), weight=0.5)
