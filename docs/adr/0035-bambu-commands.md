# Send a Bambu command once, and only after reading the printer

PrintStash changes a Bambu printer through commands that nobody has yet tried on hardware. A repeated command can cancel the print that came after, and a command sent on an old status can reach a printer that has moved on. The [client](../../backend/packages/printstash-core/src/printstash_core/printers/bambu.py) therefore gives every command one connection. It asks for a full report there, decides on that report, publishes once and never reconnects.

## Let the report decide

The [rules](../../backend/packages/printstash-core/src/printstash_core/printers/bambu_controls.py) read only the report that has just arrived, never the saved status. No report, or a state outside the known ones, refuses the command. So does Developer Mode reported as off, except for a light. A refusal proves that nothing was sent, so a person can try again at once. It changes neither the printer's saved status nor its last error.

Pause, resume and cancel follow the same rules. Cancelling an idle printer is now refused instead of being sent and forgotten.

A printer that already shows the asked value is sent nothing. A command acknowledged without a result succeeds only when a later report shows the value. Anything else is an unknown outcome, which the screen words as "check the printer", because "failed" would invite a second press.

## Let the printer answer for its lights

Public descriptions of the protocol agree that a light command carries no signature, so it should work without Developer Mode. Nobody has tried it here. Closing the switch would hide something that probably works. PrintStash sends the command and believes only the printer: a rejection or a silence is reported as such, never as a light that is on.

Each light has its own switch and its own command, and only a light that the report names has a switch. A list of models with two lights would be wrong for the next model. One command for both lights could leave one on and one off, with a single answer for the two.

## Leave out what nobody chose

A [start option](../../backend/packages/printstash-core/src/printstash_core/printers/bambu_start_options.py) is on, off or absent. Absent means that the printer decides, as before this change. Sending a default for every option would have changed the prints of people who never opened the dialog. The family table says which options a model has. An option its printer lacks is refused before anything is uploaded.

A queued print starts long after the choice, so the choice needs a row in `print_job_start_options`. A column for each option on the job would give every other provider four empty fields.

## Name folders, not paths

The [memory card](../../backend/packages/printstash-core/src/printstash_core/printers/bambu_storage.py) is addressed by one of three folder names and one file name. A file name with a separator, a leading dot or a control character is refused. No request can carry a path, so none can leave these folders.

The other folders are read when someone opens them and stay out of the file inventory. The inventory exists to match and start files, and a card can hold thousands of videos. A listing still gives each file the deletion tag that the inventory uses. The file is listed again before it is deleted, and a changed one is refused.

Deletion waits for an idle printer. PrintStash cannot tell which file a print is still reading.

## Believe the size, not the goodbye

Some models close a data connection without the TLS goodbye, or confirm a complete upload late or never. Treating that as a failure would upload the file again. The size of the file on the printer decides. PrintStash does not fall back to an unencrypted data connection for models that may prefer one, because it would send the project across the network in clear text.

## Share the contract, not the protocol

A provider declares the [controls](../../backend/packages/printstash-core/src/printstash_core/printers/contracts.py) that its printers have, and a small protocol says what the client of each one does. The routes and the screens ask for the control, never for the brand. A test fails when a client declares a control it lacks, or has one it does not declare. A control is added with its first use, so the list holds no plans.

Each printer keeps its own proof. The rule is the same for all: read the printer, decide on that reading, send once, and believe only what the printer shows.

## Skip an object only while one remains

Klipper's `exclude_object` takes any name, even one that the print does not have, and cannot take a skip back. The [client](../../backend/packages/printstash-core/src/printstash_core/printers/moonraker_skipping.py) therefore reads the print before each command. It refuses a name that this print does not announce, and a request made in another print. The same file can be printed twice in a row, so the list carries when its run began, worked out from the time the printer has been printing. A pause is not a reason to refuse: people pause the print to look at the part that failed.

The last object left is refused too. Skipping it would leave the printer moving to the end over a print of nothing. Cancelling is what the person means, and it has its own button.

Only the list of skipped objects proves the skip. A skip whose answer was lost succeeds when that list shows it. One that Klipper accepted and does not show is an unknown outcome.

Klipper runs commands in order, so a skip can wait for minutes behind the heating of the bed and still take effect. The client remembers each skip that the list does not show, for as long as that run lasts, and counts it as done when it protects the last object. The memory is in the process: a restart of PrintStash loses it.

The names and outlines can be large, and PrintStash stores the status on every change. The status therefore holds two counts. The names are read from the printer when a person opens the list.
