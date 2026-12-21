# Authorize each printer command separately

[Direct dispatch](../../backend/app/modules/printing/dispatch.py) validates the Revision, format and grants before contacting the printer. Rejected requests must not wake a device or expose live status. The readiness check has its own allowlist because a terminal status such as `failed` does not authorize dispatch. Release the request transaction before materialization and device I/O.

## Ownership during a transfer

An acknowledged upload is evidence of delivery. The Revision may have been withdrawn in the meantime, so [start authorization](../../backend/app/modules/printing/dispatch_leases.py) reads current state again. An upload-only operation finishes with a transfer record. A refusal retains its original error and settles the attempt.

Lock the job before the lease to serialize reconciliation with a competing start. Read availability in one statement to avoid stale session state. Keep mapped enum and timestamp types in conditional updates for both supported databases. An expired managed transfer with no start request can be settled before dispatch. The reconciler owns an expired claim. Confirmation records the handoff and releases the lease in the same transaction.

## Uncertain results

A missing acknowledgement cannot tell us whether the printer started. Keep the printer reserved until the outcome is resolved. Once reconciliation records an uncertain outcome, a late acknowledgement must not overwrite it. Acquire the stock lock before intermediate state changes when a terminal report can also finish a run. A migrated direct send may have an open material commitment without a requester or queue claim. A confirmed non-print releases that commitment.

[Dispatch sequences](../../backend/tests/integration/api/v1/printers/test_dispatch_sequences.py) check competing requests, expiry and lost replies. [Provider tests](../../backend/tests/integration/api/v1/printers/test_providers.py) verify release after explicit resolution.
