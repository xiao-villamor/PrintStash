# Print from the queue

The user adds a printer whose bed must be released, queues a file, watches the print
finish, queues the file again and releases the bed. [The workflow](../../../../frontend/tests/e2e-real/workflows/print.spec.ts)
requires that the second print starts only then.

The printer is the installation's own Moonraker emulator. A print takes 3 seconds. Use an
installation without printers: `pnpm harness reset ../reports/verify/home` before you
repeat this workflow.

## Locate

APP-MAP: [Printers, fleet and materials](../../../../APP-MAP.md#printers-fleet-and-materials),
row "Queue".

| Layer | Code |
| --- | --- |
| Browser | [`enqueueFleetJob`](../../../../frontend/src/lib/api/fleet.ts) from [`SendToButtons`](../../../../frontend/src/components/model-detail/send-to-buttons.tsx), and `decideFleetOperatorGate` from [`FleetQueuePanel`](../../../../frontend/src/components/fleet-panels.tsx) |
| Route | [`create_queue_job`, `decide_operator_release`](../../../../backend/app/api/v1/fleet.py) |
| Choice of printer | [`choose_printer`, `operator_decision`](../../../../backend/app/modules/printing/fleet.py) |
| Sending | [`dispatch_next`, `transfer_artifact`](../../../../backend/app/modules/printing/printer_jobs.py) |
| End of a print | [`reconcile_run`](../../../../backend/app/modules/printing/run_reconciliation.py), then [`hold_bed`](../../../../backend/app/modules/printing/dispatch_leases.py) |

## Healthy

| Where | Value |
| --- | --- |
| Screenshot `05` | The first job is `completed` with **Release** beside it |
| Screenshot `06` | The printer says **Operator release required**. One job is queued. |
| `facts` → `jobs while the bed waits` | `first` is `completed` and `pending`, `second` is `queued` |
| `facts` → `prints started before the release` | 1 |
| `facts` → `jobs after the release` | `first` is `released`, `second` is `completed` and now `pending` |
| `facts` → `prints started in the end` | 2 |
| `facts` → `files on the printer` | One file, whose hash the workflow compared with the upload. `emulator` also lists `existing.gcode`, which the emulator always has. |
| `emulator` → `commands` | Each start, `/printer/print/start`, follows an upload to the [emulator](../../../../backend/packages/printstash-core/src/printstash_core_testkit/mock_printer.py) |

`problems` lists `heater-history` with status 502, and `expected` says why. `notices` can
say **Macros unavailable** and **Console history unavailable**: the emulator has neither.

## Not healthy

| Sign | Look at |
| --- | --- |
| The second job is not `queued` while the bed waits | `choose_printer`: it must refuse a printer with a pending release |
| A job stays `queued` with nothing in its way | Its `blocked_reason`, then `dispatch_next`. An idle dispatcher looks again after 30 seconds, unless [`wake_dispatch`](../../../../backend/app/modules/printing/dispatch_wake.py) tells it to. |
| `started`, but no start in `commands` | `transfer_artifact`, then the backend log, whose path `diagnose` prints |
| A start in `commands`, but the job never completes | `reconcile_run`, to which [`PrinterHub`](../../../../backend/app/modules/printing/printer_hub.py) passes each report |
| Nothing happens after **Release** | `operator_decision`, then the `/operator-decision` request in `problems` |

## Prove

```bash
cd backend && ./scripts/test.sh fast tests/e2e/test_farm_routing.py::TestFarmRouting::test_next_job_waits_for_bed_release_after_observed_completion -q -n 0
```
