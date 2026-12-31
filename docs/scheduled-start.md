# Choose when a queued print starts

When you queue a print, **Start** offers up to three choices:

| Choice | What happens |
| --- | --- |
| **As soon as possible** | The print starts when the printer is free. This is the default. |
| **At a time** | The print waits until the time you set, up to 366 days ahead. |
| **When electricity is cheapest** | You set the latest start, up to 14 days ahead. PrintStash picks the cheapest time before it. |

The choice is in **Prepare print**, **Add to queue** and **Queue again**. In a
batch, one start applies to every copy, and the copies follow one another from
then on. Times use your browser's time zone.

Its row, the printer card and Home show when it starts, for example **Starts Tue
02:00**.

## The printer is kept free

Another print goes first only if its slicer time estimate ends before the
scheduled hour. A print without an estimate goes first only while the hour is
more than a day away. The rest wait and the queue says **Waiting: another print is
scheduled on this printer**. **Ready to print** leaves them out too.

This applies when you chose a printer or the default one. With automatic routing
no printer is kept free, because the print takes any that is ready. A print you
send straight to the printer, or start on its screen, is not held back either.

## Change it or start now

Edit the job in the queue to choose another start. **Start now** removes the
schedule. In a batch, both apply to every copy still waiting.

## At the chosen time

The usual checks run again when the time comes: loaded material, reserved
filament, bed release, maintenance, paused routing and your access to the
printer. If the printer needs someone to release the bed, the print waits and the
queue says **Waiting for someone to release the bed**. Nobody may be there when a
scheduled print starts, so leave the bed clear.

If PrintStash was off at the chosen time, the print starts when it is back. With
the cheapest start, a print whose latest start has passed is held instead. Start
it now or choose another time.

## Cheapest start

The choice needs an electricity tariff with more than one price on the printer
and a slicer time estimate in the G-code. When it is missing, the dialog says why.
With automatic routing, every candidate printer must share the tariff. Otherwise,
pick a printer.

PrintStash compares the energy price over the estimated print time. If two times
cost the same, it takes the earlier one. The dialog shows the time and how much
cheaper it is than starting now. The time is worked out again when the tariff or
the job's printer changes, until the print starts. If a print takes longer than
estimated, the scheduled one starts as soon as the printer is free, up to the latest
start.

In a batch, the price is worked out for the first copy.
Parts queued from a Multipart build always start as soon as possible.
