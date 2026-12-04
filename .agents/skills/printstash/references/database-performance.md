# Database access and scale tests

Before changing a feature, filter or worker query, follow its public entry point through dependencies, authorization, projections, serialization, transaction hooks and any work it enqueues. Write down who can see each row, how owners and children join, live/trash semantics, sort keys and tie breaks, limit/cursor behavior, and when the transaction must fence or lock a row. Check table definitions, constraints, derived objects and installed indexes on both supported schemas.

## Reproduce the workload

For important flows and every new query shape, run the real reader or writer on small and large synthetic databases. Keep a fixed page while growing the library behind it, then vary page occupancy independently. Include common and rare values, empty and dense relationships, restricted users, first and late pages, and the filters and orders callers combine. For workers, vary backlog, ready versus delayed work, retries and batch boundaries. Exercise warm and cold paths separately. An empty child table cannot demonstrate bounded child loading.

Capture statements through response composition with `tests._statements.StatementLog`. Compare returned identities, order, roles and counts alongside statement count and largest bind count. A fixed statement count can still hide a correlated full scan per result. SQLite's `tests.fakes.sqlite_work.sqlite_work` counts virtual machine instructions for work-growth checks. Distinguish unavoidable per-result work from scans proportional to unrelated data. Use bounded SQL subqueries for visibility and parent scope, group children once per page or batch, and preserve ownership checks, fences and commit boundaries. Keep one regression test per distinct failure mode.

## Read the plan before changing the schema

Refresh planner statistics on a disposable populated database. Inspect SQLite `EXPLAIN QUERY PLAN` for searches, scan order and temporary sorts. On PostgreSQL use `EXPLAIN (ANALYZE, BUFFERS)` on synthetic reads. Check actual rows per loop, loop counts, rows filtered, heap fetches, buffers and sort spills. ANALYZE executes the statement. A scan can be the cheapest plan for a tiny table, a common value, a complete export or a whole-table aggregate. Look at work done per row returned as the distribution grows.

An equality lookup may need one indexed column. For a frequent equality filter plus ordered page, test a multicolumn index with equality keys first, then range/order and a stable tie breaker. Verify the left prefix serves the other readers, including reverse traversal and nullable keys. A partial index needs a predicate the query implies. A covering index can save table visits but makes every entry larger. Compare collations, expressions, sort directions, predicates, uniqueness and constraint ownership before declaring two indexes interchangeable. Preserve the enforcing constraint.

Run the same inputs before and after. Record query shapes, counts, median warm timings, dataset distribution and plan changes by dialect. Time representative inserts, indexed-key updates and deletes with their commits, and measure index pages or relation bytes. Consider build/drop locks, downgrade cost and disk headroom. Justify each index with a reader and its write cost. For schema changes follow [the migration workflow](database.md), verify fresh install, populated upgrade and downgrade/re-upgrade on both engines. Keep deterministic work-growth assertions in PR tests and environment-sensitive timings in the benchmark evidence. Label static findings, executed plans, untested branches and remaining exceptions in the review.

For startup compatibility, run the populated release-schema fixtures in
`tests/integration/db/migrations/test_job_engine_migration.py::TestRunMigrations`
through the new head. Check the original Job IDs, owner, terminal state and
Pending Import reference after a second start. From `backend/`, run
`python -m benchmarks.database.upgrade_rehearsal restart` for fresh application
lifespans and `python -m benchmarks.database.upgrade_rehearsal indexes` to
measure the two index revisions on populated disposable databases. Record the
tested source revisions, engine versions, row counts, elapsed time and measured
disk/WAL growth. Label unmeasured writer wait and space outside the database.

## Audit a real deployment

`python -m benchmarks.audit run` (from `backend/`) starts a fresh app on a
disposable data root, loads a directory of models as an external library
(hard-linked copy; the source is never written), crawls every GET route found in
`/openapi.json` with ids taken from the server's own responses, and writes
`trace.jsonl`, `report.md` and `unresolved.txt` under `--out` (use ignored
`reports/`). The report ranks routes by statements, latency and response size and
lists repeated reads, row-by-row writes, full scans and temporary sorts with the
first application call site. Pass `--baseline <older trace.jsonl>` to see
statements and milliseconds per route before and after a change;
`python -m benchmarks.audit report TRACE` re-renders a trace. `--database-url`
audits PostgreSQL. Repeats of one statement shape are candidates, not verdicts:
confirm each against the access pattern before batching. Routes needing ids the
crawl cannot find, and every non-GET route, are outside its coverage. Set
`TMPDIR`/`--workdir` to a disk with room for the library.
