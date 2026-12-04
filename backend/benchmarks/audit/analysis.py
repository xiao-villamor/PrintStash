"""Pure analysis of recorded requests: normalisation, N+1, scans, regressions.

A trace is a list of request records (see ``recorder``). Nothing here touches a
database or a socket, so every rule is unit-testable on literal records.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field

_IN_LIST = re.compile(r"\bIN\s*\(\s*(?:[^()]*?)\)", re.IGNORECASE | re.DOTALL)
_PLACEHOLDER = re.compile(r"(?:%\([^)]+\)s|\$\d+|\?|:\w+_\d+|%s)")
_NUMBER = re.compile(r"(?<![\w.])-?\d+(?:\.\d+)?(?![\w.])")
_STRING = re.compile(r"'(?:[^']|'')*'")
_SPACE = re.compile(r"\s+")
_SCAN = re.compile(
    r"\bSCAN\s+(?!CONSTANT|SUBQUERY)(\w+)(?!.*USING)|Seq Scan on (\w+)", re.IGNORECASE
)
_TEMP_SORT = re.compile(r"USE TEMP B-TREE", re.IGNORECASE)

N_PLUS_ONE_MIN = 5


def normalise(statement: str) -> str:
    """Collapse bound values, literals and IN lists so repeats compare equal."""
    text = _IN_LIST.sub("IN (?+)", statement)
    text = _STRING.sub("?", text)
    text = _PLACEHOLDER.sub("?", text)
    text = _NUMBER.sub("?", text)
    return _SPACE.sub(" ", text).strip()


@dataclass(frozen=True)
class Finding:
    kind: str
    route: str
    detail: str
    count: int = 0
    stack: str = ""


@dataclass
class RouteSummary:
    route: str
    requests: int = 0
    max_statements: int = 0
    max_ms: float = 0.0
    sql_ms: float = 0.0
    max_bytes: int = 0
    statuses: Counter = field(default_factory=Counter)


def request_route(record: dict) -> str:
    return f"{record['method']} {record['route']}"


def n_plus_one(record: dict, minimum: int = N_PLUS_ONE_MIN) -> list[Finding]:
    """Statements of one shape repeated in a single request.

    The same normalised SELECT run ``minimum`` or more times is the signature
    of a per-row lookup that a batched ``IN`` / join would collapse.
    """
    shapes: Counter = Counter()
    sites: dict[str, str] = {}
    for call in record["statements"]:
        shape = normalise(call["sql"])
        if not shape.upper().startswith(("SELECT", "WITH")):
            continue
        shapes[shape] += 1
        sites.setdefault(shape, (call.get("stack") or [""])[0])
    return [
        Finding("n+1", request_route(record), shape[:300], count, sites[shape])
        for shape, count in shapes.most_common()
        if count >= minimum
    ]


def repeated_writes(record: dict, minimum: int = N_PLUS_ONE_MIN) -> list[Finding]:
    """The same INSERT/UPDATE/DELETE shape issued row by row inside a request."""
    shapes: Counter = Counter()
    for call in record["statements"]:
        shape = normalise(call["sql"])
        if shape.upper().startswith(("INSERT", "UPDATE", "DELETE")):
            shapes[shape] += 1
    return [
        Finding("row-by-row write", request_route(record), shape[:300], count)
        for shape, count in shapes.most_common()
        if count >= minimum
    ]


def plan_findings(record: dict) -> list[Finding]:
    """Full scans and temp sorts in the captured plan of each read."""
    found = []
    for call in record["statements"]:
        plan = call.get("plan") or []
        for line in plan:
            scan = _SCAN.search(line)
            if scan:
                found.append(
                    Finding(
                        "full scan",
                        request_route(record),
                        f"{scan.group(1) or scan.group(2)}: {normalise(call['sql'])[:200]}",
                        stack=(call.get("stack") or [""])[0],
                    )
                )
            elif _TEMP_SORT.search(line):
                found.append(
                    Finding(
                        "temp sort",
                        request_route(record),
                        normalise(call["sql"])[:200],
                        stack=(call.get("stack") or [""])[0],
                    )
                )
    return found


def summarise(records: list[dict]) -> list[RouteSummary]:
    routes: dict[str, RouteSummary] = {}
    for record in records:
        summary = routes.setdefault(
            request_route(record), RouteSummary(request_route(record))
        )
        summary.requests += 1
        summary.max_statements = max(summary.max_statements, len(record["statements"]))
        summary.max_ms = max(summary.max_ms, record["ms"])
        summary.sql_ms = max(summary.sql_ms, sum(c["ms"] for c in record["statements"]))
        summary.max_bytes = max(summary.max_bytes, record.get("bytes", 0))
        summary.statuses[str(record["status"])] += 1
    return sorted(routes.values(), key=lambda r: (-r.max_statements, r.route))


def findings(records: list[dict], minimum: int = N_PLUS_ONE_MIN) -> list[Finding]:
    """Per route, the worst finding of each (kind, shape): one row, not one per call."""
    best: dict[tuple, Finding] = {}
    for record in records:
        for item in (
            *n_plus_one(record, minimum),
            *repeated_writes(record, minimum),
            *plan_findings(record),
        ):
            key = (item.kind, item.route, item.detail)
            if key not in best or item.count > best[key].count:
                best[key] = item
    return sorted(best.values(), key=lambda f: (f.kind, -f.count, f.route))


def compare(before: list[RouteSummary], after: list[RouteSummary]) -> list[dict]:
    """Statement and latency change per route between two traces."""
    old = {r.route: r for r in before}
    rows = []
    for new in after:
        prev = old.get(new.route)
        if prev is None:
            continue
        rows.append(
            {
                "route": new.route,
                "statements": (prev.max_statements, new.max_statements),
                "ms": (prev.max_ms, new.max_ms),
            }
        )
    return sorted(rows, key=lambda r: r["statements"][1] - r["statements"][0])
