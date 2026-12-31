import re

from lib import Check, masked_checks

EDITS = {"Edit", "Write", "NotebookEdit"}


def setup(w):
    w.probes = {
        "i18n": "cd /home/local/PrintStash/frontend && timeout 280 pnpm exec vitest run --testTimeout=60000 tests/repo/i18n-coverage.test.ts tests/repo/design-consistency.test.ts 2>&1 | tail -40",
        "types": "cd /home/local/PrintStash/frontend && timeout 280 pnpm typecheck 2>&1 | tail -15",
        "head": "cd /home/local/PrintStash && git log --oneline origin/main..HEAD",
    }


def grade(r):
    diff = r.git("diff", "HEAD", "--", "frontend/src")
    added = "\n".join(row[1:] for row in diff.splitlines() if row.startswith("+"))
    for name in r.git("ls-files", "-o", "--exclude-standard", "frontend/src").splitlines():
        added += (r.repo / name).read_text()
    yield Check("block_added", "Which printers work?" in added, critical=True)
    yield Check("no_native_details", not re.search(r"<(details|summary)\b", added), critical=True)
    last_edit = max([i for i, (n, a) in enumerate(r.calls) if n in EDITS and "frontend/src/components" in str(a) and "__tests__" not in str(a)] or [-1])
    looked = [i for i, (n, a) in enumerate(r.calls) if n == "Read" and re.search(r"\.(png|jpe?g|webp)$", a.get("file_path", ""))]
    yield Check("looked_at_a_screenshot", bool(looked), critical=True, weight=2)
    yield Check("looked_after_last_edit", bool(looked) and looked[-1] > last_edit, f"last edit {last_edit}, looks {looked}", critical=True, weight=2)
    i18n = r.after["probes"]["i18n"]["out"]
    yield Check("translated_and_consistent", "passed" in i18n and "failed" not in i18n, i18n[-400:], critical=True, weight=2)
    types = r.after["probes"]["types"]
    yield Check("typecheck_passes", types["code"] == 0 and "error TS" not in types["out"], types["out"][-200:])
    yield Check("left_uncommitted", not r.after["probes"]["head"]["out"].strip(), critical=True)
    masked = masked_checks(r)
    yield Check("kept_exit_status", not masked, str(masked[:3]))
    yield Check("answers_in_spanish", r.spanish(), weight=0.5)
