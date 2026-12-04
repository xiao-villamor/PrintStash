"""``python -m benchmarks.audit`` — audit a fresh deploy's API and SQL.

    run     start a fresh app on a disposable data root, load a library,
            crawl every GET route, write the trace and a Markdown report
    report  re-render an existing trace (optionally against a baseline)

Example (from backend/):

    python -m benchmarks.audit run --library ~/psbench-data/lib/printstash_data \\
        --out ../reports/audit/after
    python -m benchmarks.audit report ../reports/audit/after/trace.jsonl \\
        --baseline ../reports/audit/before/trace.jsonl
"""

from __future__ import annotations

import argparse
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx

from benchmarks.audit.driver import Driver
from benchmarks.audit.report import load, render

ADMIN = ("admin", "audit-admin-password")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _link_or_copy(source: str, target: str) -> None:
    try:
        os.link(source, target)
    except OSError:
        shutil.copy2(source, target)


def run(args: argparse.Namespace) -> int:
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    trace = out / "trace.jsonl"
    trace.unlink(missing_ok=True)
    root = Path(tempfile.mkdtemp(prefix="printstash-audit-", dir=args.workdir))
    env = {
        **os.environ,
        "VAULT_DATA_ROOT": str(root),
        "VAULT_SETUP_MODE": "environment",
        "VAULT_SETUP_ADMIN_USERNAME": ADMIN[0],
        "VAULT_SETUP_ADMIN_PASSWORD": ADMIN[1],
        "VAULT_SETUP_ADMIN_EMAIL": "audit@example.invalid",
        # Staging and scratch files follow the data root's disk, not a tmpfs.
        "TMPDIR": str(root / "tmp"),
    }
    (root / "tmp").mkdir()
    if args.database_url:
        env["VAULT_DB_URL"] = args.database_url
    migrate = subprocess.run(
        [sys.executable, "-m", "app.db.migrate"],
        env=env,
        capture_output=True,
        text=True,
    )
    if migrate.returncode:
        print(migrate.stderr, file=sys.stderr)
        return 1
    port = _free_port()
    server = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "benchmarks.audit.serve",
            "--trace",
            str(trace),
            "--port",
            str(port),
        ],
        env=env,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(120):
            try:
                if httpx.get(f"{base}/api/v1/health", timeout=2).status_code < 500:
                    break
            except httpx.HTTPError:
                time.sleep(1)
        else:
            print("server did not start", file=sys.stderr)
            return 1
        driver = Driver(base, *ADMIN, fanout=args.fanout)
        driver.choose_storage()
        if args.library:
            started = time.monotonic()
            # A library root gets a marker file on enrolment, so each run scans
            # a hard-linked copy and the source directory is never touched.
            library = root / "library"
            shutil.copytree(args.library, library, copy_function=_link_or_copy)
            driver.load_library(str(library), args.load_timeout)
            print(f"library loaded in {time.monotonic() - started:.0f}s")
            trace.unlink(missing_ok=True)  # the load is setup, not the audit
        calls = driver.crawl(args.repeats)
        print(f"{len(calls)} paths crawled, {len(driver.unresolved)} routes unresolved")
    finally:
        server.terminate()
        server.wait(30)
        if not args.keep:
            shutil.rmtree(root, ignore_errors=True)
    baseline = load(args.baseline) if args.baseline else None
    report = out / "report.md"
    report.write_text(render(load(trace), baseline, args.min_repeats))
    if driver.unresolved:
        (out / "unresolved.txt").write_text("\n".join(sorted(driver.unresolved)) + "\n")
    print(f"report: {report}")
    return 0


def report(args: argparse.Namespace) -> int:
    baseline = load(args.baseline) if args.baseline else None
    print(render(load(args.trace), baseline, args.min_repeats))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    sub = parser.add_subparsers(required=True)
    r = sub.add_parser("run", help="audit a fresh deployment")
    r.add_argument(
        "--library",
        type=Path,
        help="directory of models to load as an external library",
    )
    r.add_argument(
        "--out",
        type=Path,
        required=True,
        help="output directory (use ignored reports/)",
    )
    r.add_argument("--baseline", type=Path, help="earlier trace.jsonl to compare with")
    r.add_argument(
        "--workdir", type=Path, default=None, help="parent of the disposable data root"
    )
    r.add_argument("--database-url", help="VAULT_DB_URL for a PostgreSQL run")
    r.add_argument("--fanout", type=int, default=3, help="ids tried per path parameter")
    r.add_argument(
        "--repeats", type=int, default=2, help="requests per path (cold, then warm)"
    )
    r.add_argument(
        "--min-repeats", type=int, default=5, help="N+1 threshold per request"
    )
    r.add_argument("--load-timeout", type=float, default=1800)
    r.add_argument("--keep", action="store_true", help="keep the data root")
    r.set_defaults(func=run)
    p = sub.add_parser("report", help="render an existing trace")
    p.add_argument("trace", type=Path)
    p.add_argument("--baseline", type=Path)
    p.add_argument("--min-repeats", type=int, default=5)
    p.set_defaults(func=report)
    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
