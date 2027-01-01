# Slicing and slicer uploads

## Slice in PrintStash

The Library works without a slicing engine. To enable **Slice**, an administrator
[connects a local OrcaSlicer installation](../integrations/orca-engine/README.md).
You can still use **Open in slicer** and upload from a desktop slicer.

1. Open a Model you can edit. In **Files**, choose **Slice** beside the STL you
   want. Check the dimensions in millimetres. An STL does not declare its units.
2. In **Prepare**, choose a saved printer or a printer profile. A saved printer
   needs a matching model and nozzle. Choose the filament and process. If a
   compatible spool is loaded, select it for the material estimate. **From a
   revision** applies compatible settings from that Design Version.
3. Position the object on the plate. In **Simple**, choose a print goal, check
   the layer height, walls and infill, then choose the supports. **Advanced**
   shows the detailed settings for the same plate. Switching views keeps your
   edits. **Validate** checks the geometry, placement and profile without
   starting a Job.
   **Slice plate** includes validation. You can leave the page, reopen the Job
   from **Slice history**, or cancel while it runs.
4. In **Preview**, move through the layers and inspect supports and other
   features. Check the settings used for this slice below the estimates.
   When the loaded spool has a recent inventory reading, compare the remaining
   weight with the estimate. **Cost breakdown** separates the preset's material estimate from
   your inventory price, electricity, machine costs and allowance for failures.
   A missing rate can leave the total unknown.
5. Choose **Save revision** to keep the G-code on the source
   [Design Version](design-versions.md#revisions-and-printing). The new Revision
   starts as **Needs test**. You decide whether to mark it known good or
   recommended. **Export G-code** saves a local copy. Neither action queues a
   print or starts a printer.

A print goal changes only the layer height, wall count and infill density.
For example, **Strong** uses at least four walls and 25% infill. Available
layer heights depend on the nozzle. The first layer uses the installed
preset. Change any of these three settings to fine-tune your plate. **Custom**
means that the current combination differs from all the listed goals.

If OrcaSlicer finds unsupported overhangs, you can reorient the part or
enable supports beside the warning. Review the change and choose **Slice
plate** when ready.

**Slice history** is private to the account that prepared the plate. Unsaved
previews expire after 24 hours by default. A saved result keeps its source hash,
engine and preset identities, effective settings, positions and estimates.
Open a result and switch to **Prepare** to change it. Editing invalidates the
current preview. Slice again and use **Compare slices** in history to see
changes to settings, layout, time, material and cost. An older result remains
viewable when the installed engine or preset changes. Keep the matching engine
and profile files if you want to repeat that configuration.

Drag a part to move it. Drag the background to rotate the view, drag with the
right button to pan, and use the wheel to zoom. The origin of the position
fields is the centre of the plate. The ruler is in millimetres. Stripes show
areas reserved by the machine profile. **Lay on face** puts the face you click
against the plate. **Auto orient** looks for a stable base on the selected
part. Check the result for overhangs and clearance.

Use **Scale** to enter a percentage or an exact X, Y or Z size in millimetres.
The three dimensions stay proportional. **Rotate** accepts angles in degrees
and has a quarter-turn button for each axis. Hold Shift while dragging to
snap to whole millimetres, 15° turns or 5% steps. Press Esc to cancel a drag.

Use **Duplicate** for copies of the source. **Add plate** starts another plate
with one centred copy. For a variation, use **Plate options** and **Duplicate
plate**. You can work on up to 16 plates. They share a printer, filament and
process preset. Each plate keeps its own layout and print settings.
The thumbnail beside each plate name shows where its parts sit.

Select a copy or added part in **Objects on plate** and choose **Move to plate**.
Keep at least one copy of the source on each plate. If the part would overlap
another, PrintStash tries to arrange them together. Undoing a move restores
both layouts. Undo newer edits on the other plate first.

**Slice plate** processes the selected plate. Repeat for each plate you need. Opening
a result restores the layouts and settings from that request. Each G-code
preview and saved Revision belongs to one plate.

**Add STL** stages additional local parts. A project containing staged files
on any plate is available for private preview and export only. Keep the
original 3MF for projects with multiple materials, modifiers, paint or other
project data. Exporting an STL drops that information. See [supported
combinations and limits](../integrations/orca-engine/README.md#limits-and-failure-handling).

| In Prepare | Shortcut |
| --- | --- |
| Move, rotate, scale | M, R, S |
| Arrange, duplicate, remove | A, Ctrl+K, Delete |
| Lay on face, auto orient | F, Shift+A |
| Fit object, cancel drag | Z, Esc |
| Undo, redo | Ctrl+Z, Ctrl+Shift+Z |
| Isometric, top, bottom, front, back, left, right | Ctrl+0 to Ctrl+6 |
| Slice plate | Ctrl+R |
| Export G-code after slicing | Ctrl+G |

## Send G-code from your slicer

Add PrintStash to a slicer as an OctoPrint printer. The slicer's upload button then
saves the G-code on the Model it was sliced from, as a new Revision.

Get the address and the key in **Settings → API & assistants → Send from your slicer**.

| Address | What it does |
| --- | --- |
| `https://your-printstash/slicer` | Saves the file in the library. |
| `https://your-printstash/slicer/printers/7` | Saves the file. With "Upload and print", also adds it to that printer's queue. |

A key with **Read and upload** access can save files. "Upload and print" needs a
**Slicer printing** key whose user may print on that printer. That key can also read
the library, but it cannot change Models, printers or settings.

## OrcaSlicer

OrcaSlicer 2.5.1 or later has a [plugin](orcaslicer.md) that saves every export without
these steps. Use the connection below for older versions, or for **Upload and print**.

1. Next to the printer preset, open the connection settings (**Physical Printer**).
2. Set **Host Type** to `Octo/Klipper`, then paste the address in **Hostname, IP or URL** and the key in **API Key / Password**.
3. Press **Test**, save, slice and choose **Print** or **Export**, then upload.

**Label objects** (Process → Others) must stay on; it is on by default. If the
Device tab opens this address, set **Device UI** to your normal PrintStash address.

## PrusaSlicer

1. Add a **Physical Printer** and set its host type to `OctoPrint`.
2. Paste the address and the key, then press **Test**.
3. Set **Print Settings → Output options → Label objects** to `OctoPrint comments`. It is off by default, and without it PrintStash cannot tell which Model the file came from.
4. Slice and press **Send to printer**.

PrusaSlicer shortens object names over 60 characters. Those files are saved on
their own Model.

## Bambu Studio

1. Choose a printer that is not a Bambu Lab printer and open its connection settings.
2. Set the host type to `OctoPrint`, paste the address and the key, then press **Test**.
3. Slice and upload.

Bambu Lab printers do not use this connection. Bambu Studio writes spaces in object
names as `_`, so a source file with spaces in its name is not recognised.

## SuperSlicer

1. Add a **Physical Printer** with host type `OctoPrint`.
2. Paste the address and the key, then press **Test**.
3. Keep **Label objects** on `OctoPrint comments`, the default. Slice and send.

## Cura

Cura needs the [OctoPrint Connection](https://github.com/fieldOfView/Cura-OctoPrintPlugin)
plugin.

1. In the printer's settings, choose **Connect to OctoPrint**, then **Add**.
2. Enter the parts of the address: host name, port, and `/slicer` or `/slicer/printers/7` as **Path**. Turn on **Use HTTPS** if your address starts with `https`.
3. Paste the key in **API Key** and press **Connect**.
4. **Start print job after uploading** adds the file to the printer's queue. Turn it off to only save.

Cura shows its own text for a refused key instead of the reason PrintStash gives.

## Where the file goes

- **One source file:** the G-code becomes a Revision of the Model that holds a file with exactly that name.
- **No match, or several objects on the plate:** it becomes a Model of its own.
- **Several Models hold that source file:** it becomes a Model of its own, and its Revision says why. Nothing is guessed.
- **The same file again:** it is not stored twice.
- **The same file in Trash:** it becomes a Model of its own and nothing is restored.

The slicer's folder field (**Path** in the upload dialog) names a Collection you can
edit, for example `Functional/Brackets`. Members must name one unless the source
Model is found. Only an administrator's upload creates a Collection that is missing.

Accepted files: `.gcode`, `.gco`, `.bgcode` and `.gcode.3mf`, up to the server's
upload limit.

## Upload and print

The print joins the printer's normal queue. PrintStash never starts it directly, so
material, stock and bed release are checked as usual. If it cannot be queued:

- the slicer shows an error that says the file was saved but not queued, or
- if the reason appears after the upload, the notifications menu shows it with a **Retry** button.

## If the test fails

| Message | What to do |
| --- | --- |
| `401` | Check the key. It may be mistyped, revoked or expired. |
| `403` | The key cannot upload. Create one with **Read and upload** access. |
| `404` | The printer does not exist, or you cannot see it. |
| `413` | The file is over the upload limit. See [deployment](deployment.md). |
| `429` | Too many attempts with a wrong key. Wait a minute. |

Behind your own reverse proxy, forward `/slicer/` with the same body limit as `/api/`.

The [OrcaSlicer upload script](orcaslicer.md#upload-script) still works and gives more control over
source matching.
