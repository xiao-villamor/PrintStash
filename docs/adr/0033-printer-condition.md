# Show a printer's condition without letting its identity leave

A person asking for help pastes what a printer said. Those messages repeat its serial number, address, access code, names and file paths, inside lists, web addresses and error text. A list of secrets to remove fails on the first field nobody thought of.

## Name what may leave

The [redaction](../../backend/packages/printstash-core/src/printstash_core/printers/redaction.py) works from an allowlist of fields. Each allowed field also has a type: a number, a flag, or one of a known set of words. Text the printer wrote never passes as it came. Everything else is counted as withheld, so the reader knows something was left out. A last check drops any allowed value that still contains one of the printer's saved secrets.

Errors travel as [one of a closed set of problems](../../backend/app/modules/printing/connection_problems.py), because error text can repeat an address.

Only an administrator of the printer can ask for a report or for its messages. A report is created when asked and shown before it is copied. PrintStash sends it nowhere.

## Keep messages in memory

The last 100 messages of each printer are redacted when they arrive and kept in memory by the process that listens to it. A table would grow with every status report and would need its own retention. After a restart the log starts empty, and another process says that it hears nothing here instead of showing an empty log.

## Give the print stage a type

Bambu sends the stage as a number. The backend publishes it as a [named value](../../backend/packages/printstash-core/src/printstash_core/printers/print_stage.py), so other code can act on it without knowing Bambu's numbers. Unloading the filament at the end of a print has its own value. Bambu uses one number for every unloading, so PrintStash calls it final when the print reports 100% or its last layer. A filament change inside the last layer looks the same.

Stages, faults, the AMS condition and the device facts live in the status snapshot that is already stored. They need no migration.

## Ask the printer its version once

The firmware version arrives only as an answer. After each connection PrintStash sends one version request next to the full status request it already sent. Both only read.

## Read the RTSP camera with the saved connection

A camera of the X1, H2 or P2 series needs the address and access code the printer connection already has. PrintStash builds its address each time it is read. A saved camera address would keep an old access code and would hold a second copy of it.

## Load the words with the screen

The texts for these screens have [their own catalog](../../frontend/src/features/printers/observed/text.ts) per language, fetched with the first printer view. In the main catalog every visit to the library would download them.
