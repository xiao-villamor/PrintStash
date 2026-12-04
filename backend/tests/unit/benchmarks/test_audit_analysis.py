"""Rules of the API/SQL audit: what counts as a repeat, a scan and a regression."""

from __future__ import annotations

from benchmarks.audit import analysis
from benchmarks.audit.report import render


def call(sql: str, plan=None, ms: float = 1.0, site: str = "app/x.py:1"):
    return {"sql": sql, "plan": plan, "ms": ms, "stack": [site]}


def request(statements, route="/models", status=200, ms=10.0, size=100, method="GET"):
    return {
        "method": method,
        "route": route,
        "path": route,
        "query": "",
        "status": status,
        "ms": ms,
        "bytes": size,
        "statements": statements,
    }


class TestNormalise:
    def test_bound_values_and_literals_collapse(self):
        a = analysis.normalise("SELECT * FROM t WHERE id = ? AND n = 'x' AND k = 5")
        b = analysis.normalise("SELECT  *\nFROM t WHERE id = ? AND n = 'yy' AND k = 77")
        assert a == b

    def test_in_lists_of_any_length_compare_equal(self):
        assert analysis.normalise("SELECT 1 FROM t WHERE id IN (?, ?)") == (
            analysis.normalise("SELECT 1 FROM t WHERE id IN (?, ?, ?, ?, ?)")
        )

    def test_postgres_and_named_placeholders(self):
        assert analysis.normalise("SELECT 1 WHERE a = $1 AND b = %(b_1)s") == (
            "SELECT ? WHERE a = ? AND b = ?"
        )

    def test_identifiers_with_digits_are_kept(self):
        assert "t2" in analysis.normalise("SELECT * FROM t2 WHERE a = 3")


class TestNPlusOne:
    def test_repeated_select_is_reported_with_count_and_site(self):
        rec = request(
            [call("SELECT * FROM file WHERE model_id = ?", site="app/a.py:9")] * 6
            + [call("SELECT 1")]
        )
        (found,) = analysis.n_plus_one(rec)
        assert (found.kind, found.count, found.stack) == ("n+1", 6, "app/a.py:9")

    def test_below_threshold_is_quiet(self):
        rec = request([call("SELECT * FROM file WHERE model_id = ?")] * 4)
        assert analysis.n_plus_one(rec) == []

    def test_different_shapes_are_not_pooled(self):
        rec = request([call(f"SELECT c{i} FROM t") for i in range(10)])
        assert analysis.n_plus_one(rec) == []

    def test_writes_are_reported_separately(self):
        rec = request([call("INSERT INTO log (a) VALUES (?)")] * 5)
        assert analysis.n_plus_one(rec) == []
        (found,) = analysis.repeated_writes(rec)
        assert (found.kind, found.count) == ("row-by-row write", 5)


class TestPlans:
    def test_sqlite_scan_without_index_is_flagged(self):
        rec = request([call("SELECT * FROM model", plan=["SCAN model"])])
        assert [f.kind for f in analysis.plan_findings(rec)] == ["full scan"]

    def test_scan_over_a_covering_index_and_constant_rows_are_not(self):
        rec = request(
            [
                call(
                    "SELECT id FROM model", plan=["SCAN model USING COVERING INDEX ix"]
                ),
                call("SELECT 1", plan=["SCAN CONSTANT ROW"]),
                call(
                    "SELECT * FROM m WHERE id = ?",
                    plan=["SEARCH m USING INTEGER PRIMARY KEY"],
                ),
            ]
        )
        assert analysis.plan_findings(rec) == []

    def test_postgres_seq_scan_and_temp_sort(self):
        rec = request(
            [
                call("SELECT * FROM file", plan=["Seq Scan on file  (cost=0..1)"]),
                call(
                    "SELECT * FROM m ORDER BY n", plan=["USE TEMP B-TREE FOR ORDER BY"]
                ),
            ]
        )
        assert [f.kind for f in analysis.plan_findings(rec)] == [
            "full scan",
            "temp sort",
        ]


class TestSummaries:
    def test_route_summary_keeps_the_worst_request(self):
        records = [
            request([call("SELECT 1")] * 2, ms=5),
            request([call("SELECT 1")] * 9, ms=50, status=500),
        ]
        (summary,) = analysis.summarise(records)
        assert (summary.requests, summary.max_statements, summary.max_ms) == (2, 9, 50)
        assert dict(summary.statuses) == {"200": 1, "500": 1}

    def test_findings_collapse_repeats_across_requests_to_the_worst(self):
        shape = "SELECT * FROM f WHERE m = ?"
        records = [request([call(shape)] * 6), request([call(shape)] * 8)]
        (found,) = analysis.findings(records)
        assert found.count == 8

    def test_compare_orders_biggest_improvement_first(self):
        before = analysis.summarise(
            [
                request([call("SELECT 1")] * 300, route="/a"),
                request([call("SELECT 1")] * 3, route="/b"),
            ]
        )
        after = analysis.summarise(
            [
                request([call("SELECT 1")] * 2, route="/a"),
                request([call("SELECT 1")] * 3, route="/b"),
            ]
        )
        rows = analysis.compare(before, after)
        assert [(r["route"], r["statements"]) for r in rows] == [
            ("GET /a", (300, 2)),
            ("GET /b", (3, 3)),
        ]


class TestReport:
    def test_report_lists_sections_and_baseline_change(self):
        shape = "SELECT * FROM f WHERE m = ?"
        before = [request([call(shape)] * 30)]
        after = [
            request([call(shape)] * 6, status=404),
            request([call("SELECT 1", plan=["SCAN t"])], route="/z"),
        ]
        text = render(after, before)
        assert "Repeated reads" in text
        assert "Full table scans" in text
        assert "Non-2xx/3xx responses" in text
        assert "30 → 6" in text
