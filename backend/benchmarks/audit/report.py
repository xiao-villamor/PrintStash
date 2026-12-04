"""Render a trace as Markdown (and optionally compare it with a baseline)."""

from __future__ import annotations

import json
from pathlib import Path

from benchmarks.audit.analysis import (
    N_PLUS_ONE_MIN,
    RouteSummary,
    compare,
    findings,
    summarise,
)


def load(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines() if line]


def _table(header: list[str], rows: list[list]) -> str:
    out = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    out += ["| " + " | ".join(str(c) for c in row) + " |" for row in rows]
    return "\n".join(out)


def render(
    records: list[dict],
    baseline: list[dict] | None = None,
    minimum: int = N_PLUS_ONE_MIN,
    top: int = 25,
) -> str:
    routes = summarise(records)
    found = findings(records, minimum)
    total = sum(len(r["statements"]) for r in records)
    parts = [
        "# API and SQL audit",
        f"{len(records)} requests over {len(routes)} routes, {total} statements.",
    ]

    def route_rows(items: list[RouteSummary]) -> list[list]:
        return [
            [
                f"`{r.route}`",
                r.max_statements,
                f"{r.sql_ms:.1f}",
                f"{r.max_ms:.1f}",
                f"{r.max_bytes / 1024:.1f}",
                ", ".join(f"{k}×{v}" for k, v in sorted(r.statuses.items())),
            ]
            for r in items
        ]

    head = ["Route", "Max statements", "SQL ms", "Total ms", "KiB", "Status"]
    parts += [
        f"## Most statements per request (top {top})",
        _table(head, route_rows(routes[:top])),
        f"## Slowest requests (top {top})",
        _table(head, route_rows(sorted(routes, key=lambda r: -r.max_ms)[:top])),
        f"## Largest responses (top {top})",
        _table(head, route_rows(sorted(routes, key=lambda r: -r.max_bytes)[:top])),
    ]
    for kind, title in (
        ("n+1", f"Repeated reads (≥{minimum} per request)"),
        ("row-by-row write", f"Row-by-row writes (≥{minimum} per request)"),
        ("full scan", "Full table scans in captured plans"),
        ("temp sort", "Temporary sorts in captured plans"),
    ):
        rows = [f for f in found if f.kind == kind]
        if not rows:
            continue
        parts.append(f"## {title}")
        parts.append(
            _table(
                ["Route", "×", "Call site", "Statement"],
                [
                    [f"`{f.route}`", f.count or "", f"`{f.stack}`", f"`{f.detail}`"]
                    for f in rows[:60]
                ],
            )
        )
    failures = [
        r for r in routes if any(not s.startswith(("2", "3")) for s in r.statuses)
    ]
    if failures:
        parts.append("## Non-2xx/3xx responses")
        parts.append(_table(head, route_rows(failures)))
    if baseline is not None:
        rows = compare(summarise(baseline), routes)
        changed = [r for r in rows if r["statements"][0] != r["statements"][1]]
        parts.append("## Change from baseline (max statements, total ms)")
        parts.append(
            _table(
                ["Route", "Statements", "ms"],
                [
                    [
                        f"`{r['route']}`",
                        f"{r['statements'][0]} → {r['statements'][1]}",
                        f"{r['ms'][0]:.1f} → {r['ms'][1]:.1f}",
                    ]
                    for r in changed
                ]
                or [["no statement-count changes", "", ""]],
            )
        )
    return "\n\n".join(parts) + "\n"
