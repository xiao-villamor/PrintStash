# Ready to print

**Ready to print** narrows the Library to Models a free printer can start now
with the filament it has loaded.

## Find something to print

1. Open the Library and choose **Ready to print** at the top of the sidebar.
2. Leave the printer on **Any available**, or choose one.
3. Set **Done within** to 1, 3 or 8 hours, or choose **Custom** and enter the
   hours.

Each card names the printer, the print time and the filament needed. **Print**
opens the send dialog with that printer, Revision and plate selected. Turn on
**Start after upload** there to begin printing as soon as the file arrives.

Search, folders and the other filters still apply. The address keeps the
choice, and a saved view stores it.

The **Ready to print** widget on Home shows the first five Models and links to
the full list.

## What counts as ready

A printer is considered when it is online and idle, and is not in maintenance,
stopped for new jobs or waiting for its bed to be cleared. You also need permission to
print on it, and permission to edit the Model's collection. If a print is
scheduled on the printer, only Models that finish before that hour are offered.

PrintStash looks at the G-code of the active Design Version. It tries the
recommended Revision first, then known good ones, then those not tested.
Failed and archived Revisions are never offered. In a sliced 3MF, any plate can
match and the card names it.

The G-code must fit the printer, its nozzle and the loaded material. `PLA+` is
not `PLA`. The filament left on the spool must cover the estimate, after the
grams that queued prints have reserved.

## Check first

When a fact is missing, the Model appears under **Check first** with the reason,
for example **Material not in the G-code** or **Printer nozzle unknown**. A Model
whose material is known and different is left out.

Remaining filament needs [Spoolman](provider-support.md#spoolman-consumption).
Without it, PrintStash compares the material but not the amount.

## When the list is empty

- **You have no printer to print on**: ask an administrator for the print role.
- **No printer is free**: every printer is busy, offline or held.
- **No loaded filament matches**: a Model in view could print on a free printer
  with other filament loaded.
- **No model fits right now**: other filament would not help. Try another
  folder, more time or another printer.
