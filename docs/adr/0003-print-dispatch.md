# Authorize each printer command separately

[Direct dispatch](../../backend/app/modules/printing/dispatch.py) validates the Revision, format and grants before contacting the printer. Rejected requests must not wake a device or expose live status. The readiness check has its own allowlist because a terminal status such as `failed` does not authorize dispatch. Release the request transaction before materialization and device I/O.

## Ownership during a transfer

An acknowledged upload is evidence of delivery. The Revision may have been withdrawn in the meantime, so [start authorization](../../backend/app/modules/printing/dispatch_leases.py) reads current state again. An upload-only operation finishes with a transfer record. A refusal retains its original error and settles the attempt.

Lock the job before the lease to serialize reconciliation with a competing start. Read availability in one statement to avoid stale session state. Keep mapped enum and timestamp types in conditional updates for both supported databases. An expired managed transfer with no start request can be settled before dispatch. The reconciler owns an expired claim. Confirmation records the handoff and releases the lease in the same transaction.

## Uncertain results

A missing acknowledgement cannot tell us whether the printer started. Keep the printer reserved until the outcome is resolved. Once reconciliation records an uncertain outcome, a late acknowledgement must not overwrite it. Acquire the stock lock before intermediate state changes when a terminal report can also finish a run. A migrated direct send may have an open material commitment without a requester or queue claim. A confirmed non-print releases that commitment.

## After a restore

A backup records what was waiting when it was taken. The job may have printed since, so nothing in the restored database authorizes a command. Hold every queued job in the staged database, before it replaces the live one, and let an operator release each job. An interrupted upload has an uncertain result.

An unfinished print also reserves its printer again. A print sent directly has no claim to reserve it by, so another released job could otherwise start on a printer whose bed is still occupied. A report on that print, or the operator cancelling or resolving it, ends the reservation. An idle report also ends it for a print the backup had seen running or paused. A print that had only been started stays reserved while idle: nothing shows whether it ran. Purging the Artifact or the printer also ends it, except while an upload is in progress: the purge is then refused.

A restore hold covers an earlier filament hold and must not lose it. `hold_reason_before_restore` keeps that hold, follows any edit made meanwhile, and returns to `hold_reason` on release. A single-filament plate would otherwise print without the assignment it was waiting for.

[Dispatch sequences](../../backend/tests/integration/api/v1/printers/test_dispatch_sequences.py) check competing requests, expiry and lost replies. [Provider tests](../../backend/tests/integration/api/v1/printers/test_providers.py) verify release after explicit resolution. [Restored queue tests](../../backend/tests/e2e/test_restored_queue.py) check that only released jobs reach an emulated printer.
