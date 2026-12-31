"""Compare two adjacent UTC windows of PrintStash CI by run creation time."""

from __future__ import annotations

import argparse
import json
import math
import statistics
import subprocess
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode

REPO = "repos/xiao-villamor/PrintStash"
WORKFLOW = ".github/workflows/ci.yml"
TEST_STEPS = (
    "Test backend once ",
    "Run .venv/bin/pytest ",
    "Run pnpm exec vitest ",
    "Run the edited tests early",
    "Run pnpm --filter @printstash/domain test",
    "Run pnpm --filter @printstash/ui test",
    "Run cargo test ",
    "Smoke the prototype readers",
    "Prove byte parity",
    "Verify native mesh renderer",
    "Verify representation pilot",
    "Verify model lifecycle",
    "Verify printing and session journeys",
    "Verify the installation harness",
    "Restore backups into other installations",
    "Verify packaged capture",
    "Build browser variants and run unit tests",
)


def instant(value: str) -> datetime:
    timestamp = datetime.fromisoformat(value)
    if timestamp.tzinfo is None:
        raise ValueError("timezone required")
    return timestamp.astimezone(timezone.utc)


def api(path: str, **params):
    url = f"{REPO}/{path}?{urlencode(params)}"
    result = subprocess.run(
        ["gh", "api", url], capture_output=True, timeout=60, check=True
    )
    return json.loads(result.stdout)


def pages(path, key, **params):
    records = {}
    page = 1
    while True:
        response = api(path, page=page, per_page=100, **params)
        batch = response[key]
        for record in batch:
            if record["id"] in records:
                raise ValueError("duplicate page entry")
            records[record["id"]] = record
        if len(records) == response["total_count"]:
            return list(records.values())
        if (
            not batch
            or len(records) > response["total_count"]
            or (page >= 10 and key == "workflow_runs")
        ):
            raise ValueError("incomplete page")
        page += 1


def workflow_blob(sha):
    result = subprocess.run(
        ["git", "rev-parse", "--verify", f"{sha}:{WORKFLOW}"],
        capture_output=True,
        text=True,
        timeout=10,
    )
    if result.returncode == 0:
        return result.stdout.strip()
    return api(f"contents/{WORKFLOW}", ref=sha)["sha"]


def source(run):
    if run["event"] == "pull_request":
        return "PR"
    if run["event"] == "push" and run["head_branch"] == "main":
        return "main"
    return None


def collect(start, end):
    created = f"{start.isoformat()}..{end.isoformat()}"
    runs = pages("actions/workflows/ci.yml/runs", "workflow_runs", created=created)
    for run in runs:
        if not source(run) or not start <= instant(run["created_at"]) < end:
            continue
        path = f"actions/runs/{run['id']}"
        attempts = []
        for number in range(1, run["run_attempt"] + 1):
            attempt_path = f"{path}/attempts/{number}"
            info = run if number == run["run_attempt"] else api(attempt_path)
            jobs = pages(f"{attempt_path}/jobs", "jobs")
            attempts.append({"conclusion": info["conclusion"], "jobs": jobs})
        yield {
            **run,
            "workflow_sha": workflow_blob(run["head_sha"]),
            "attempts": attempts,
        }


def interval(start: str | None, end: str | None) -> tuple[datetime, datetime] | None:
    if start and end:
        left, right = instant(start), instant(end)
        if left <= right:
            return left, right
    return None


def runtime(job):
    return interval(job.get("started_at"), job.get("completed_at"))


def seconds(span):
    if span is not None:
        return (span[1] - span[0]).total_seconds()
    return None


def total_seconds(rows):
    total = 0.0
    for row in rows:
        duration = seconds(runtime(row))
        if duration is None:
            return None
        total += duration
    return total


def overlap(span, busy):
    left, right = span
    total = 0.0
    for start, end in busy:
        if start >= right:
            break
        if end > left:
            total += (min(end, right) - max(start, left)).total_seconds()
            left = min(end, right)
    return total


def executed(attempts):
    if not attempts:
        raise ValueError("missing attempt")
    seen = set()
    for number, attempt in enumerate(attempts, start=1):
        jobs = []
        for job in attempt["jobs"]:
            key = (job["name"], job.get("started_at"), job.get("completed_at"))
            if (
                job.get("run_attempt", number) != number
                or job["conclusion"] == "skipped"
            ):
                continue
            if all(key) and key in seen:
                continue
            seen.add(key)
            jobs.append(job)
        yield number, attempt["conclusion"], jobs


def test_times(job):
    steps = [
        step
        for step in job.get("steps", [])
        if step["conclusion"] != "skipped" and step["name"].startswith(TEST_STEPS)
    ]
    if not steps:
        return None, None
    prep = interval(job.get("started_at"), steps[0].get("started_at"))
    return seconds(prep), total_seconds(steps)


def stats(values):
    samples = sorted(v for v in values if v is not None)
    if not samples:
        return "n/a"
    n = len(samples)
    return f"{round(statistics.median(samples), 2):g}/{round(samples[math.ceil(0.9 * n) - 1], 2):g}({n})"


def summarize(rows, busy, show_jobs):
    outcomes = Counter(outcome for outcome, _, _ in rows)
    passed = outcomes["success"]
    failed = sum(
        count
        for key, count in outcomes.items()
        if key not in ("success", "cancelled", None)
    )
    eligible = passed + failed
    rate = (
        f"{passed}/{eligible} ({100 * passed / eligible:.1f}%)"
        if eligible
        else "n/a (0 eligible)"
    )
    yield (
        f"n={len(rows)} pass={rate} failed={failed} cancelled={outcomes['cancelled']} "
        f"pending={outcomes[None]}"
    )
    lasts = Counter()
    gates, green, minutes, overlaps = [], [], [], []
    by_job = defaultdict(list)
    for outcome, created, jobs in rows:
        if jobs and (duration := total_seconds(jobs)) is not None:
            minutes.append(duration / 60)
        gate = next((job for job in jobs if job["name"] == "PR gate"), None)
        if gate:
            span = interval(created, gate.get("completed_at"))
            gates.append(seconds(span))
            if outcome == "success":
                green.append(seconds(span))
            if span and busy is not None:
                overlaps.append(overlap(span, busy))
        workers = [job for job in jobs if job["name"] != "PR gate"]
        if workers and all(job.get("completed_at") for job in workers):
            last = max(instant(job["completed_at"]) for job in workers)
            lasts.update(
                job["name"] for job in workers if instant(job["completed_at"]) == last
            )
        if show_jobs:
            for job in jobs:
                wait = seconds(interval(job.get("created_at"), job.get("started_at")))
                by_job[job["name"]].append(
                    (wait, seconds(runtime(job)), *test_times(job))
                )
    yield f"  gate={stats(gates)} green={stats(green)} runner_min={stats(minutes)} main_overlap={stats(overlaps)}"
    yield "  last=" + (
        ", ".join(f"{name} x{n}" for name, n in lasts.most_common()) or "n/a"
    )
    for name, metrics in sorted(by_job.items()):
        wait, run, prep, tests = map(stats, zip(*metrics, strict=True))
        yield f"  {name} wait={wait} run={run} prep={prep} tests={tests}"


def report(runs, bounds, show_jobs):
    start, split, end = bounds
    groups = defaultdict(list)
    busy = []
    for run in runs:
        event = source(run)
        created = run["created_at"]
        if not event or not start <= instant(created) < end:
            continue
        window = int(instant(created) >= split)
        for number, outcome, jobs in executed(run["attempts"]):
            groups[window, event, run["workflow_sha"], number].append(
                (outcome, created, jobs)
            )
            if event == "main":
                busy.extend(span for job in jobs if (span := runtime(job)))
    busy.sort()
    lines = [
        "p50/p90(n), seconds except runner_min. Pass denominator excludes cancelled and pending."
    ]
    for window in (0, 1):
        lines.append(
            f"[{bounds[window].isoformat()}, {bounds[window + 1].isoformat()})"
        )
        if not any(key[0] == window for key in groups):
            lines.append("No data")
        for (index, event, version, number), rows in sorted(groups.items()):
            if index == window:
                lines.append(f"{event} ci.yml@{version[:12]} attempt={number}")
                lines.extend(
                    summarize(rows, busy if event == "PR" else None, show_jobs)
                )
    return "\n".join(lines), bool(groups)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("start", "split", "end"):
        parser.add_argument(name, type=instant, help="ISO timestamp with timezone")
    parser.add_argument(
        "--fixture", type=Path, help="read an offline JSON array of runs"
    )
    parser.add_argument(
        "--jobs", action="store_true", help="include per-job timing breakdown"
    )
    args = parser.parse_args()
    if not args.start < args.split < args.end:
        parser.error("require start < split < end")
    try:
        runs = (
            json.loads(args.fixture.read_text())
            if args.fixture
            else collect(args.start, args.end)
        )
        summary, found = report(runs, (args.start, args.split, args.end), args.jobs)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        print(
            "Cannot read complete CI data. Check gh access, window size or fixture.",
            file=sys.stderr,
        )
        return 1
    print(summary)
    return 0 if found else 3


if __name__ == "__main__":
    raise SystemExit(main())
