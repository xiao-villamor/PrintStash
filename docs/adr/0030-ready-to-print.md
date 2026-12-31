# Find what can print now in a read of its own

**Ready to print** depends on live printer state and on every sliced file of a Model. `GET /api/v1/models/browse/printable` answers it apart from the ordinary Library read, whose statement does not change. People who never choose the filter pay nothing for it.

## Narrow in SQL, decide in one place

[Candidate statements](../../backend/app/modules/printing/print_candidates.py) keep the Models whose material, machine and print time could match a free printer. The [readiness check](../../backend/app/modules/printing/print_readiness.py) then decides, in the order of the page. It asks the existing owners about feeds, tools and reserved grams, so this list and the queue cannot disagree about compatibility.

A request checks at most 1,000 candidates. It may return a short or empty page with a cursor, and the browser continues from there. One request therefore never walks the whole catalog.

## Keep a missing fact apart from a mismatch

A different material, machine or nozzle excludes the Model. A missing one places it under **Check first** with its reasons. The two groups are separate reads because the first can use narrower statements. An item's reasons decide where it is shown, since a printer can change between the reads.

The machine name in a G-code is free text. A name that another live printer here goes by excludes this printer. A name nobody here uses is a reason to check, not a mismatch.

The queue follows the same rule. Automatic routing sends a file only to a printer its machine name does not exclude, and the job waits when none is free. A person can still pick an excluded printer after confirming that machine by name. The confirmation is part of the compatibility answer stored with the job, so the worker checks it again before the start and asks once more if the fleet or the printer has changed. Allowing a material mismatch does not cover the machine for automatic routing, because nobody has seen which printer it would choose.

Without Spoolman the remaining amount is unknown for every spool. Treating that as a missing fact would leave **Ready to print** empty on such installations, so the answer states that amounts were not compared.

## Ask for the roles a print needs

Queueing requires the edit role on the collection and the print role on the printer. The list requires both, so it never offers a print that would be refused.
