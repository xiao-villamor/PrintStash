# Reconcile printer reports by physical run

A printer can repeat the last completion while the next copy of the same file waits to start. It can also finish a second copy while PrintStash is offline. Using the filename as an identifier would close the wrong job in the first case and lose a print in the second.

## Match the run before changing history

[PrinterHub](../../backend/app/modules/printing/printer_hub.py) serializes reconciliation per printer so concurrent callbacks cannot both create the first external job. [Run reconciliation](../../backend/app/modules/printing/run_reconciliation.py) checks the cached row under lock and shares the printer lock with history import. [Run matching](../../backend/app/modules/printing/run_matching.py) compares the evidence and writes nothing. A cache miss or stale row requires a fresh lookup. Fill missing identity fields while preserving established values. A known run ID or start time can rule out a filename match. Allow for provider rounding when comparing printer clocks.

- Preserve a finished job. Ignore repeated outcomes for that run. A distinct run can create a new attempt even when its first report is terminal. A terminal report without a filename needs a running or paused job observed on the same connection.
- Match Bambu IDs within their own fields. A project ID equal to a task ID proves nothing. Allow the same active external file to bridge a project-only report followed by a task-only report when the typed identities permit it. A local project's assigned subtask can arrive before the command reply. Plain G-code lacks that ID, so require a single recent acknowledged start at the exact cache path for that fallback.
- For Moonraker, leave an ambiguous start pending until evidence identifies it. A matching start window can tie an offline finish to a confirmed command. Charging a spool additionally requires live evidence of the start. Invalidate stock observations at terminal staging and again when committing the claim before sending it. Keep the planned weight distinct from measured use so a forecast cannot stand in for consumption. A cancelled print never triggers a debit.
- For Bambu, which measures nothing, charge the slicer's weight when PrintStash sent the print, the start was confirmed and every spool came from the current inventory. Without it the balance is always wrong, and the operator corrects it by hand. Record it with its own basis, so nobody reads it as a measurement. Stage one receipt per spool in the transaction that ends the print, commit the claim before the request and never send it twice. A stopped print pays by its last layer, or by its progress when the toolpath cannot tell. Do not use the percentage the AMS estimates: it moves in whole points, which is ten grams of a full spool.
- When the AMS moves to a tray nobody chose, keep the tray and its place in the print, and split the weight there. The tray says nothing about which inventory spool it holds, so its part waits for a person instead of being charged to a guess. When nobody can tell which filament moved, charge nothing.

Flush an external row for its ID and commit its first observed state in the same transaction. An intermediate commit would expose a fictitious queued job. Enqueue the terminal notification with the transition and request history for measured usage and outcome. Cancellation has its own event so operators can mute it separately from failures.

A finished print is reported every few seconds until the next one, on a printer whose history can hold tens of thousands of jobs. So each matching rule reads only the jobs it could accept, through a condition written beside the rule. The condition may let through more than the rule accepts and never less, because a job left out is recorded a second time. Rules read the unfinished jobs first, then the finished ones from the newest back, and stop at the first that fits. A run that the history no longer holds still searches the printer's own rows in the database. An index on the filename would avoid that, but PostgreSQL refuses an index entry above about 2,700 bytes and a filename can be longer, so a print could fail to save.

[Run matching tests](../../backend/tests/integration/modules/printing/test_run_matching.py) compare every rule's decision with the one taken over the whole history. [Run identity tests](../../backend/tests/integration/modules/printing/printer_hub/test_run_identity.py), [spool accounting tests](../../backend/tests/integration/modules/printing/printer_hub/test_spool_consumption.py) and [provider contract tests](../../backend/tests/contract/modules/printing/test_printer_hub.py) cover these distinctions.

## Distinguish the time of a print from the time of a report

The first report may describe a print already under way. A completion may
arrive hours after a disconnect. Keep both timestamps for the operator and
record separately whether each one identifies the corresponding event.
An acknowledged start or a transition from idle can establish the start.
An observed finish or a complete history record can establish the end.
The [job](../../backend/app/db/models/printing.py) exposes a usable interval
only when both endpoints are known and the finish follows the start.

For completed prints, prefer a measurement, including zero, then a reliable
interval, then the slicer estimate. For a print that stopped during an
outage, [costing](../../backend/app/modules/printing/production_costing.py)
uses the last observation to avoid billing the outage. Keep this evidence
on the individual attempt when retrying. Older attempts without a decision
retain their original accounting. [Integration tests](../../backend/tests/integration/modules/printing/printer_hub/test_print_time_evidence.py)
compare the job, attempt, printer care and statistics for the same run.

## Separate dispatch failures from printed work

A rejected transfer can be retried without ever starting a physical print.
The [print projection](../../backend/app/modules/analytics/layout.py) keeps
one row per job. A dispatch end without a print state records dispatch
activity alone. Without either value the row represents a deletion. This
keeps [retry counts](../../backend/tests/integration/modules/analytics/test_metric_reads.py)
out of physical print totals while preserving the previous destinations
in the operational history.

Only an explicit provider diagnosis establishes a failure category. A
Klipper shutdown reporting `Command request` can follow an operator stop,
so [classification](../../backend/app/modules/printing/failure_categories.py)
leaves that case unknown. The [provider examples](../../backend/tests/unit/modules/printing/test_failure_categories.py)
distinguish it from a firmware fault.

[Statistics](../../backend/app/modules/analytics/metric_reads.py) bound
open maintenance and observation intervals at the time of the read. A
correction can arrive before the analytics projection updates. The
[refresh hook](../../frontend/src/components/statistics/use-analytics-refresh.ts)
groups bursts of projection notifications before reading again so the
[history panel](../../frontend/src/components/__tests__/printer-print-history.test.tsx)
eventually shows the revised totals.

## Keep live evidence scoped to its source

The initial query can resume a print and expose connection errors. Only the live subscription can establish idle time or a fresh start. Retire callbacks when the subscription ends. PrusaLink and OctoPrint can return normally between polls, so retain the observation across successful poll cycles. A lost connection resets continuity and permits another history request. Reload printer settings on reconnect.

Inspect each frame before throttling or merging. A sparse update may hide a break in idle time. Merge in receipt order and send only fresh observations to existing subscribers. New subscribers need the full snapshot. Anchor the finish estimate to the frame that supplied it. A changed identity or a backwards duration can signal a reprint even without a new filename. Clear inherited measurements and use both the connection and run generation to prevent a delayed lookup from attaching the previous job to a new run.

A completed or cancelled job can leave its printer ready. An authoritative idle report can end a previously observed active job, whereas a lost connection leaves its outcome unknown. The frame itself must name the idle state. A spool, temperature or history frame only repeats the cached one, which may predate the job. If an idle report could not be saved, keep it pending so the next frame settles it. Coalesce frequent writes while advancing the heartbeat without revising unchanged settings. Alert on a transition from a known live state to offline, avoiding startup and heartbeat alerts. A transition to ready prompts dispatch after commit.

[QIDI Box updates](../../backend/tests/integration/modules/printing/printer_hub/test_qidi_box.py) use the merged snapshot because Klipper replaces each changed top-level field as a whole. Suppress identical reports for as long as a connection lasts, refused ones included, so a printer with sync off does not lock its row at every poll. Saving a printer opens a new connection, so enabling sync reads the station again. A reported spool number alone cannot identify an inventory or prove occupancy. Refreshing observation time alone must leave manual edits valid.

[Creality CFS reports](../../backend/packages/printstash-core/src/printstash_core/printers/creality_cfs.py) follow the same path, with two differences. The raw object carries the unit serial number and the RFID record of each spool, and every snapshot is stored and sent to open browsers. The Moonraker client therefore reduces it to state, material and color before anyone else reads it. Redacting later, in the hub, would leave each new consumer of the client to remember it.

A CFS slot also names a material, unlike a Box slot. That material can outlive the spool, so `materials.py` lists the CFS among its display-only sources: it neither confirms nor contradicts a print. Occupancy comes from the RFID field alone, and an inconclusive value reads as unknown instead of empty. [Compatibility tests](../../backend/tests/integration/modules/printing/materials/test_compatibility_for_printer.py) hold a CFS slot to that rule.

Some stations speak only when asked: a CFS over Creality's port 9999 and a Canvas on a Centauri Carbon. Ask on the connection that already follows the status, because these printers accept few clients, and at most once a minute or after the printer mentions a change. Ask only a printer that says it has the station, since an unknown command can crash its daemon. The exception is the Carbon 2, whose error reply is harmless. A question is a read and never delays a start or the status that shares its connection. Silence, no mention of the station and an answer of another shape are `StationUnread`, which keeps the last slots as stale. Only the printer's own word that nothing is connected is `NoStation`, which removes them. A QIDI Q2 names no Box while it is off, so its silence is unread too. [Creality](../../backend/packages/printstash-core/tests/printers/test_creality_lan_cfs.py), [Canvas](../../backend/packages/printstash-core/tests/printers/test_elegoo_canvas.py) and [QIDI Q2](../../backend/packages/printstash-core/tests/printers/test_qidi_box_extras.py) tests hold each reader to this.

## Compare filaments without choosing a slot

**Prepare print** sets the filaments a file needs against the printer's slots. [The comparison](../../frontend/src/features/printers/loaded-filament.ts) is a reading aid and never holds a print: the [backend verdict](../../backend/app/modules/printing/feed_fit.py) owns that. It repeats two of the backend's rules so both read alike. Material ignores case and outer spaces, and on a printer with several fed tools a filament can only come from its own tool.

A match stays silent and only a difference gets a note, because a sentence beside every filament hid the ones that need attention. A color differs only when the file and the slot both name one. A stale slot confirms nothing. Neither does a slot of a display-only station, which can name a spool that is gone, so it raises no warning either. An active-spool reference proves neither a slot nor its contents, so it takes no part. A printer that confirms no material says so once.

The dialog polls the slots while it is open, since an operator may load a spool to fix what it shows. A file with several filaments shows no weights, because its total belongs to none of them. A Bambu plate with a feed choice lists its filaments there instead. [Comparison tests](../../frontend/src/features/printers/__tests__/loaded-filament.test.ts) and [dialog tests](../../frontend/src/components/model-detail/__tests__/send-to-buttons.test.tsx) cover these rules.

## Follow a listener through restarts

[Application startup](../../backend/app/bootstrap/lifecycle.py) builds the hub and shares it with HTTP and WebSocket handlers. Provider extensions register an adapter in the [provider registry](../../backend/app/modules/printing/printer_provider.py). They do not need to start a second hub.

Direct callers that used `PrinterHub()` or supplied only some dependencies must now pass `PrinterHub(bus, session_factory=factory, provider_builder=registry)`. Use the bus that serves the subscribers and the factory that owns the printer. The registry is callable and builds a fresh client from the saved settings on each connection. Tests can pass a scripted builder. All three dependencies are required even when a caller only feeds observations.

Two databases can assign the same ID to different printers. The listener must use its own factory both to hold the queue before reporting ready and to request a history read afterwards. [Isolation tests](../../backend/tests/integration/modules/printing/printer_hub/test_dependencies.py) exercise those writes with the other database active in the calling context.

[Hub tests](../../backend/tests/integration/modules/printing/test_printer_hub.py) exercise reconnects, simultaneous reports and capture. Raw executor threads need explicit session context to reproduce the worker's database access. Capture stages beside the library so publication can use a hard link across directories on the same filesystem. Cancellation must reach an in-flight download so shutdown can finish.

Moonraker outlives Klipper. When Klipper restarts, Moonraker drops every status subscription and leaves the WebSocket open, so a listener that only watches the socket shows the last report forever. The [Moonraker client](../../backend/packages/printstash-core/src/printstash_core/printers/moonraker.py) subscribes again when Moonraker announces that Klipper is ready. Reconnecting instead would raise an offline alert after every print on machines that restart Klipper each time. The client gives up only when Klipper stays away for a minute, and the hub then reports the printer offline and retries. The run tracker survives the restart so that the first new report retracts the old run ID. The active spool needs no new read, because Moonraker announces it with or without Klipper.

## Recognize a file by the strongest evidence in its name

[Revision names](../../backend/app/modules/printing/revision_names.py) reads the evidence that a file sync and a history import share. A marker whose digest matches is proof. A stored filename and a sliced archive's name are likely matches, and a size is a coincidence that happens to help, so the archive ranks above it. An archive's name counts only when it leaves no choice: one revision in the Library, or one Model when a person imports history into it. The plate stays unknown. A manual log carries the stored filename, so the import looks for it under that name too, or the same print would count twice.

A file sync refuses a marker it cannot verify. A history import falls back to the stored filename, because a file downloaded from a printer and uploaded to another installation keeps its old marker.

## Retain meter readings outside print attempts

A complete series of meter readings can cover more than one print or only
the last part of a run. Keep the readings available for inspection.
[Energy selection](../../backend/app/modules/printing/energy/evidence.py)
uses a meter total only for an interval attributable to the attempt.
[Machine time and nominal electricity](../../backend/app/modules/printing/print_durations.py)
share the same duration evidence. A slicer estimate can supply a duration
without establishing the hours in which the printer ran. In that case
automatic pricing requires one rate across the calendar, including date
exceptions. The [meter tests](../../backend/tests/integration/modules/printing/energy/test_evidence.py)
exercise the distinction with stored readings.

[Attribution](../../backend/app/modules/printing/energy/attribution.py) charges a print only for its own interval. [Retention](../../backend/app/modules/printing/energy/retention.py) also needs power readings between prints. Both use the same rules for pairing observations. A meter reset starts a new epoch, so readings on opposite sides of the reset cannot form a pair.

When a valid interval crosses a time boundary, round the cumulative amount and assign each part the difference from the previous rounded amount. Rounding each part independently could change the total. The [shared calculation](../../backend/app/modules/printing/energy/units.py) rounds halves up for nonnegative energy and cost inputs. [Retention tests](../../backend/tests/integration/modules/printing/energy/test_retention.py) cover resets and midnight boundaries. [Tariff tests](../../backend/tests/unit/modules/printing/energy/test_tariffs.py) cover monetary rounding.
