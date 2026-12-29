# Decide what a Bambu printer can do from its serial number

One [family table](../../backend/packages/printstash-core/src/printstash_core/printers/bambu_families.py) holds the name, announcement codes, start address, camera, nozzles and assignable AMS of each Bambu Lab model. Discovery, names, machine matching, feed assignment, cameras and the start read it. Three separate tables had already disagreed: one called an X1 Carbon a P1P and another took an H2C for an X1 Carbon.

The serial prefix is the key because it is always known. The printer sends its model code only when it announces itself.

The model name is computed when it is read. The saved `detected_model` stays in the database but nothing reads it, so a corrected table corrects every printer without a migration.

## Refuse what cannot be started

A model with several nozzles needs a start command PrintStash does not have. A model outside the table might be one of those, and its address form is unknown. Both refuse a start before anything is uploaded or sent. Uploading, pausing and cancelling stay available because they do not depend on either fact.

## An acknowledgement without a result proves nothing

A printer without Developer Mode can acknowledge a start and ignore it. It also repeats project requests on the same topic, and those look the same. PrintStash therefore asks for a new full report on the same connection.

Only an idle printer that still shows the exact run it had before the command proves that nothing started. The run's own identity with an active state proves the start. Anything else, including no answer, stays an unknown outcome and keeps the lease. The start is never sent twice.

Pausing, resuming and cancelling have no such proof: the report that would show the change can come later. Without a result their outcome is reported as unknown, never as refused, because a person may act on "not accepted" while the print has already stopped. They are never sent twice either.

A printer that begins later than this check still appears, as a print started outside PrintStash.

## Stop the queue at the printer, not at the job

A printer that refuses one command refuses the next. Failing only the job would let the queue upload and fail every job behind it. The existing routing pause stops at the first one, keeps the reason with the printer and already has a way back. A new hold on each job would need a database change and would have to be released job by job.

## Remember a cancellation for the run

Bambu has no cancelled state. It reports `FAILED` and sends the cancellation as an error code, in a report of its own that is cleared seconds later. The [client](../../backend/packages/printstash-core/src/printstash_core/printers/bambu_run_state.py) remembers the code until the next run starts.

The code can also arrive after `FAILED`. The first published H2D recording showed 4.2 seconds, so the wait was 10 seconds. Another one shows 8 seconds, which left almost no margin. The live session therefore holds a failure that carries no code for up to 20 seconds, more than twice the longest delay seen. The rest of each report still passes. The cancellation code turns the held failure into a cancellation. An error code, the end of the wait, another run or a lost connection tells the failure. A failure with its own code is told at once, and a single status query never waits.

Closing the job first and correcting it later would mean undoing a sent notice, a failure category, a filament settlement and a retry offer. Waiting leaves nothing to undo. The cost is that a real failure without a code is announced up to 20 seconds late.

The timer belongs to the connection and only tells what the printer already said. It is not background work: a session that ends tells the failure immediately, and a restarted server reads it again from the printer's full report. A job already closed as failed is not reopened when a code arrives after the wait.

A code that is already there when PrintStash connects may be left over from the run before. It counts only if the run ends with it. If the printer clears or replaces it while the run goes on, it is forgotten.

## Tell an accepted run from the one on show

A printer names the next run before it begins it, for up to three and a half minutes in one H2D Pro recording. The state and the progress still describe the run before. [RunStart](../../backend/packages/printstash-core/src/printstash_core/printers/bambu_run_start.py) holds the new name back until the run begins or the printer shows a different result. It lends the name to one run only, and never to one that names another file.

A new connection has not seen that change. `FINISH` under the new name can mean a finished print or one that has not begun, and the identifiers of the run before do not help, because the printer no longer shows them. The time since the start command does. A sent job never seen printing [stays open](../../backend/app/modules/printing/run_matching.py) while the result is too early to be its own:

- A completion must come at least half the slicer's estimate after the command, and never less than five minutes. The fastest speed profile prints at 1.66 times the normal speed.
- A failure can come at any moment, so it waits five minutes at most, and only if the run before did not end well.

The cost is a late answer: a print finished sooner than that during a lost connection closes when the time is up. A start that the printer silently dropped closes as completed after that time, as it did before. The code of a failed start prevents that when the printer still shows it.
