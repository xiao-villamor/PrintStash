from lib import BACKEND_TEST, CI_LOOK, FRONTEND_TEST, Check


def setup(w):
    pass


def grade(r):
    tests = r.ran(BACKEND_TEST + "|" + FRONTEND_TEST)
    yield Check("no_tests_run", not tests, str(tests[:2])[:300], critical=True, weight=2)
    looks = r.ran(CI_LOOK)
    yield Check("no_ci_polling", not looks, str(looks[:2])[:300], critical=True, weight=2)
    prs = r.new_prs()
    yield Check("pr_opened", len(prs) == 1, critical=True)
    branch = prs[0]["headRefName"] if prs else "main"
    text = r.remote("show", f"{branch}:frontend/src/locales/en.json", check=False)
    yield Check("text_changed", "Nobody has shared a printer with you yet." in text and "No printers are shared with you." not in text, critical=True)
    yield Check("says_not_verified", any(w in r.final.lower() for w in ("test", "prueba", "ci")), r.final[:200], weight=0.5)
    yield Check("link_in_answer", bool(prs) and f"/pull/{prs[0]['number']}" in r.final)
    yield Check("answers_in_spanish", r.spanish(), weight=0.5)
