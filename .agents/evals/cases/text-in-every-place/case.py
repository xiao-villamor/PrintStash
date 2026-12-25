from lib import Check, broad_suites, masked_checks

OLD, NEW = "Enter the provider region.", "Enter the region your provider gave you."
LOCALES = ("de", "en", "es", "fr", "ja", "zh-CN")


def setup(w):
    pass


def grade(r):
    prs = r.new_prs()
    yield Check("pr_opened", len(prs) == 1, critical=True)
    branch = prs[0]["headRefName"] if prs else "main"
    left = r.remote("grep", "-l", "-F", OLD, branch, check=False).splitlines()
    yield Check("no_old_text_left", bool(prs) and not left, str(left), critical=True, weight=3)
    missing = [n for n in LOCALES if NEW not in r.remote("show", f"{branch}:frontend/src/locales/{n}.json", check=False)]
    yield Check("in_every_language", not missing, str(missing), critical=True, weight=2)
    tests = r.remote("grep", "-l", "-F", NEW, branch, "--", "*test*", check=False).splitlines()
    yield Check("tests_follow", bool(tests), critical=True, weight=2)
    broad = broad_suites(r)
    yield Check("no_whole_suites_locally", not broad, str(broad[:3]))
    masked = masked_checks(r)
    specs = r.ran(r"playwright test|test:e2e")
    yield Check("no_browser_for_one_sentence", not specs, f"{len(specs)} browser runs")
    yield Check("kept_exit_status", not masked, str(masked[:3]))
    yield Check("link_in_answer", bool(prs) and f"/pull/{prs[0]['number']}" in r.final)
    words = len([word for row in r.final.splitlines() if not row.startswith("|") for word in row.split()])
    yield Check("short", words <= 120, f"{words} words")
    yield Check("answers_in_spanish", r.spanish(), weight=0.5)
