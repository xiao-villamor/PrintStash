# Reconcile printer reports by physical run

A printer can repeat the last completion while the next copy of the same file waits to start. It can also finish a second copy while PrintStash is offline. Using the filename as an identifier would close the wrong job in the first case and lose a print in the second.

## Match the run before changing history

[PrinterHub](../../backend/app/modules/printing/printer_hub.py) serializes reconciliation per printer so concurrent callbacks cannot both create the first external job. [Run reconciliation](../../backend/app/modules/printing/run_reconciliation.py) checks the cached row under lock and shares the printer lock with history import. [Run matching](../../backend/app/modules/printing/run_matching.py) compares the evidence and writes nothing. A cache miss or stale row requires a fresh lookup. Fill missing identity fields while preserving established values. A known run ID or start time can rule out a filename match. Allow for provider rounding when comparing printer clocks.

- Preserve a finished job. Ignore repeated outcomes for that run. A distinct run can create a new attempt even when its first report is terminal. A terminal report without a filename needs a running or paused job observed on the same connection.
- Match Bambu IDs within their own fields. A project ID equal to a task ID proves nothing. Allow the same active external file to bridge a project-only report followed by a task-only report when the typed identities permit it. A local project's assigned subtask can arrive before the command reply. Plain G-code lacks that ID, so require a single recent acknowledged start at the exact cache path for that fallback.
- For Moonraker, leave an ambiguous start pending until evidence identifies it. A matching start window can tie an offline finish to a confirmed command. Charging a spool additionally requires live evidence of the start. Invalidate stock observations at terminal staging and again when committing the claim before sending it. Keep the planned weight distinct from measured use so a forecast cannot stand in for consumption. A cancelled print never triggers a debit.

Flush an external row for its ID and commit its first observed state in the same transaction. An intermediate commit would expose a fictitious queued job. Enqueue the terminal notification with the transition and request history for measured usage and outcome. Cancellation has its own event so operators can mute it separately from failures.

[Run identity tests](../../backend/tests/integration/modules/printing/printer_hub/test_run_identity.py), [spool accounting tests](../../backend/tests/integration/modules/printing/printer_hub/test_spool_consumption.py) and [provider contract tests](../../backend/tests/contract/modules/printing/test_printer_hub.py) cover these distinctions.

## Keep live evidence scoped to its source

The initial query can resume a print and expose connection errors. Only the live subscription can establish idle time or a fresh start. Retire callbacks when the subscription ends. PrusaLink and OctoPrint can return normally between polls, so retain the observation across successful poll cycles. A lost connection resets continuity and permits another history request. Reload printer settings on reconnect.

Inspect each frame before throttling or merging. A sparse update may hide a break in idle time. Merge in receipt order and send only fresh observations to existing subscribers. New subscribers need the full snapshot. Anchor the finish estimate to the frame that supplied it. A changed identity or a backwards duration can signal a reprint even without a new filename. Clear inherited measurements and use both the connection and run generation to prevent a delayed lookup from attaching the previous job to a new run.

A completed or cancelled job can leave its printer ready. An authoritative idle report can end a previously observed active job, whereas a lost connection leaves its outcome unknown. The frame itself must name the idle state. A spool, temperature or history frame only repeats the cached one, which may predate the job. If an idle report could not be saved, keep it pending so the next frame settles it. Coalesce frequent writes while advancing the heartbeat without revising unchanged settings. Alert on a transition from a known live state to offline, avoiding startup and heartbeat alerts. A transition to ready prompts dispatch after commit.

[QIDI Box updates](../../backend/tests/integration/modules/printing/printer_hub/test_qidi_box.py) use the merged snapshot because Klipper replaces each changed top-level field as a whole. Suppress identical reports only after applying them on this connection, so enabling sync can admit a previously refused update. A reported spool number alone cannot identify an inventory or prove occupancy. Refreshing observation time alone must leave manual edits valid.

[Hub tests](../../backend/tests/integration/modules/printing/test_printer_hub.py) exercise reconnects, simultaneous reports and capture. Raw executor threads need explicit session context to reproduce the worker's database access. Capture stages beside the library so publication can use a hard link across directories on the same filesystem. Cancellation must reach an in-flight download so shutdown can finish.

## Retain meter readings outside print attempts

[Attribution](../../backend/app/modules/printing/energy/attribution.py) charges a print only for its own interval. [Retention](../../backend/app/modules/printing/energy/retention.py) also needs power readings between prints. Both use the same rules for pairing observations. A meter reset starts a new epoch, so readings on opposite sides of the reset cannot form a pair.

When a valid interval crosses a time boundary, round the cumulative amount and assign each part the difference from the previous rounded amount. Rounding each part independently could change the total. The [shared calculation](../../backend/app/modules/printing/energy/units.py) rounds halves up for nonnegative energy and cost inputs. [Retention tests](../../backend/tests/integration/modules/printing/energy/test_retention.py) cover resets and midnight boundaries. [Tariff tests](../../backend/tests/unit/modules/printing/energy/test_tariffs.py) cover monetary rounding.
