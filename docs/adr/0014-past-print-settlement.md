# Settle past prints in pages

An upgrade or a printer history import makes every past print due for its automatic receipt at once. One durable Job per print spent far longer on queueing than on the few milliseconds of settling, and each receipt asked for another analytics projection in the same single-slot lane.

A Job now settles [a page of past prints](../../backend/app/modules/printing/expenses/settlement_pages.py). A print that ended within the last hour keeps its own Job. It has just waited for its meter, and a person may be looking for its cost.

## Name a page by attempt identity

A page is a fixed block of attempt identities. Its Job subject names the same prints on every attempt, pages never overlap, and the claim on an active subject keeps a page single-flight. A page taken from the head of the due order would name different prints after a restart. Sparse blocks cost one Job each, which is no worse than before.

Only one page is offered at a time. The lane takes other maintenance between pages, and a page stops after a fixed time.

## Commit print by print

Each print commits its receipt and clears its deadline together. A killed page therefore repeats nothing, a receipt edited meanwhile is read before it is replaced, and other writers wait for one print at most. Larger transactions saved too little time to justify holding the writer.

## Keep failures and cancellation per print

A print that fails is set apart: it stays due, leaves the page and gets its own Job, which records the error and can be retried. A page that fails as a whole, for example because one print keeps killing the process, sets all its remaining prints apart.

Cancelling a page withdraws the prints it still owed. They are marked, because an empty deadline alone cannot tell a withdrawn print from a settled one, and a retry must not recompute settled prints from evidence that may have been compacted since. A withdrawn print does not hold back meter compaction.

The [page tests](../../backend/tests/integration/modules/printing/expenses/test_settlement_pages.py) and the [PostgreSQL tests](../../backend/tests/integration/postgres/test_settlement_pages.py) cover these rules.
