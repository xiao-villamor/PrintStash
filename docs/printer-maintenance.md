# Look after your printers

**Printers → Maintenance** shows what each printer needs, what is planned and
what was done. The printer with the most pressing care comes first.

## What each printer needs

PrintStash counts print hours for three kinds of care, on every printer:

| Care | Interval at first |
| --- | --- |
| Lubrication | 500 print hours |
| Belts | 800 print hours |
| Nozzle | 300 print hours |

An administrator changes them with **Edit intervals**. They are starting points,
not the advice of your printer's maker: check its manual.

The count starts again when you log that care. Until you log it once, the printer
says **No record yet**, because PrintStash cannot know when it was last done.

PrintStash counts the time the printer recorded. For a completed print
without a recorded duration, it uses the time between the observed start
and finish. If those times are missing or unreliable, it uses the slicer’s
estimate. This avoids counting the time between an unobserved finish and
a later reconnect as printing time. A failed or cancelled print contributes
only a recorded duration.
Prints that PrintStash never saw are outside the count.

## Log a service

**Log** on a printer opens with what is due already ticked. Tick everything you
did, or write something else, and add a note and an earlier date if you need them.
Only lubrication, belts and nozzle start a count again.

**See all** lists every service and lets you delete one.

## Plan maintenance

**Plan maintenance** keeps new jobs away from a printer between two times. A print
that is already running carries on. To stop new jobs without an end time, use
**Soft drain** in the menu of the printer.

Nothing is planned or stopped by itself when a care is due.

You need the administrator role on a printer to see its maintenance.
