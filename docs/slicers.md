# Slicing and slicer uploads

## Slice in PrintStash

The Library works without a slicing engine. An administrator can
[connect engines](#configure-slicing-engines) on the server, on a desktop or in
the browser. You can still use **Open in slicer** and upload from a desktop
slicer.

1. Open a Model you can edit. In **Files**, choose **Slice** beside an STL,
   [3MF project or STEP file](#open-a-project). Check the dimensions in
   millimetres. An STL does not declare its units. For an STL with color or
   face attributes, export a plain STL or use a 3MF project to retain supported
   assignments. PrintStash stops before converting an attributed STL.
2. In **Prepare**, select an engine and a saved printer or printer profile.
   A saved printer needs a matching model and nozzle. Choose the filament and
   process. Select a compatible loaded spool for the material estimate.
   **From a revision** applies compatible settings from that Design Version.
3. Position the object. In **Simple**, choose a print goal, check layer height,
   walls and infill, then choose the supports. **Advanced** shows detailed
   settings. **Expert** adds controls such as first layer height, cooling and
   acceleration when the profile supports them. Switching views keeps your edits.
4. **Validate** checks geometry, placement and profiles without starting a Job.
   **Slice plate** includes validation. You can cancel while it runs.
   After the server accepts a Job, you can leave the page and reopen it in
   **Slice history**. Keep the tab open for browser slicing or **Slice all**.
5. In **Preview**, move through the layers and inspect supports and other
   features. Check the settings used for this slice below the estimates.
   When the loaded spool has a recent inventory reading, compare the remaining
   weight with the estimate. **Cost breakdown** separates the preset's material
   estimate from inventory prices, electricity, machine costs and allowance
   for failures. A missing rate can leave the total unknown.
6. Choose **Save revision** to keep the G-code on the source
   [Design Version](design-versions.md#revisions-and-printing). The new Revision
   starts as **Needs test**. You decide whether to mark it known good or
   recommended. **Export G-code** saves a local copy. Neither action queues a
   print or starts a printer.

A print goal changes only the layer height, wall count and infill density.
For example, **Strong** uses at least four walls and 25% infill. Available
layer heights depend on the nozzle. **Custom** means the current combination
differs from all the listed goals.

If OrcaSlicer finds unsupported overhangs, you can reorient the part or
enable supports beside the warning. Review the change and choose **Slice
plate** when ready.

**Slice history** is private to the account that prepared the plate. Unsaved
previews expire after 24 hours by default. A saved result keeps its source hash,
engine and preset identities, effective settings, positions and estimates.
Open a result and switch to **Prepare** to change it. Editing invalidates the
current preview. Slice again and use **Compare slices** in history to see
changes to settings, layout, time, material and cost. Object overrides, filament
assignments, paint and modifiers appear separately from movement. When an object
changes number, the comparison shows both numbers. A dash marks a part added
or removed between slices.

On a mounted library, an extra copy of an experimental G-code file can appear
under a different name. PrintStash keeps the copy as **Needs test** when
its bytes match a trial on that mount. This also applies if the copy replaces
a recommended file or shows up after the original changed. Review the new
contents before recommending them. If you rediscover a removed file before
restoring its Revision, a scan can register a new Revision at the same path.
Check the current file first. Restore leaves the older Revision in Trash when
another slice already owns the path. After permanently removing a Model,
an administrator can [allow rediscovery](library-sources.md#trash-restore-and-rediscovery)
of a surviving mounted file. Its G-code still needs review.

If the current engine goes offline, keep the tab open. You can still edit the
plate or review an open 3MF project. Choose **Retry** when the engine is back.
PrintStash checks the installation and reloads the profiles before it enables
slicing. Recheck any material choice flagged after a profile change.

An older result remains viewable when the installed engine or preset changes.
Keep the matching engine and profile files to repeat that configuration.

### Open a project

For 3MF, review the parts, dimensions, plates, filament assignments and warnings.
**Open project** restores the placements, supported settings, paint and
modifiers that PrintStash can read with the selected profile. Choose another
engine or profile in the import dialog if the project needs more features.
**Open geometry only** uses the
parts and plate layouts with the selected preset. Check the result before
slicing. Unsupported project data stays in the original file. A G-code-only
3MF has no model to prepare. Project scripts never run.

STEP and STP files need the full image or the backend's `step` extra. PrintStash
converts the solids to a mesh in millimetres for slicing. Check the dimensions
and orientation before accepting. A saved Revision remains attached to the
Design Version of the original STEP or 3MF file.

### Edit the plate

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

Right-click a part, or focus the plate and press Shift+F10, to open the
selected object's actions. **Object tools** lets you change its walls, infill
and speeds separately. **Paint** uses visible faces for supports and colors.
Hold Shift to erase. **Modifiers** lets you size and position boxes for local
settings, negative volume or support. The tools offered depend on the engine.

Use **Duplicate** for copies of the source. **Add plate** starts another plate
with one centred copy. For a variation, use **Plate options** and **Duplicate
plate**. You can work on up to 16 plates. They share a printer, filaments and
process preset. Each plate keeps its own layout and print settings.
The thumbnail beside each plate name shows where its parts sit.

Select a copy or added part in **Objects on plate** and choose **Move to plate**.
Each plate needs a part. On an STL project, keep a copy of the source on each
plate. If the part would overlap another, PrintStash tries to arrange them
together. Undoing a move restores both layouts. Undo newer edits on the other
plate first.

**Slice plate** processes the selected plate. Use its arrow and choose
**Slice all** to process every plate in sequence. **Cancel all** stops the
active plate and the remaining sequence. A failed validation or slice also
stops the sequence. Finished plates keep private previews. Use the plate tabs
or **Slice history** to inspect each G-code. Each saved Revision belongs to
one plate. Opening a result restores the layouts and settings from that request.

**Add STL** stages additional local parts. A project containing staged files
on any plate is available for private preview and export only. To save a
Revision of a multi-part project, start from a 3MF containing the parts.
See [supported combinations and limits](../integrations/orca-engine/README.md#limits-and-failure-handling).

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

### Use more than one filament

With a compatible X1 Carbon preset, use the palette beside **Filament** or
the **Multimaterial** tab in **Advanced**. Add up to four slots of the same
material and select an approved preset and color for each. The palette applies
to every plate. You can choose a loaded spool or inventory profile per slot.
A loaded spool can only be assigned once. Check the actual feed order before
printing.

Use **Object tools → Filaments** to assign a slot to the selected part. For
painted areas, select **Paint → Color** and choose a slot. Under **Expert →
Support**, you can choose separate slots for the support structure and the
interface that touches the part. Turn on supports first. In **Preview**, switch
between **Filaments** and **Features**. Click a legend entry to hide or show
its paths. The estimate lists how much of each color the plate uses.

### Reuse a process

Choose **Presets** to save, rename, export or import a process. Saved presets
belong to your account in this browser. Export the JSON to move one to another
device. A PrintStash preset records changes relative to its exact installed
base. If the base changed, choose a compatible profile and review your settings.

For an OrcaSlicer process JSON, select its parent process and a compatible
printer first. Review any omitted keys. Confirm the base explicitly when the
file lacks a parent. Machine macros, post-processing scripts and executable
options cannot be imported here. The operator installs machine and filament
profiles with the [engine](../integrations/orca-engine/README.md#2-prepare-and-review-a-profile).

### Configure slicing engines

For one server, follow the [native or Docker setup](../integrations/orca-engine/README.md).
For an installed slicer on another Linux machine, use the
[desktop companion](../integrations/orca-companion/README.md). It can connect
through a local Unix socket or an SSH tunnel. The desktop must stay connected
while processing a request. PrintStash ships neither OrcaSlicer nor its presets.

To offer several installations, set `VAULT_SLICING_PROVIDERS` to an absolute
path such as `/etc/printstash/providers.json` in the API and worker processes.
This file takes precedence over the single runner settings. For example, a
server with one local installation and one desktop can use this file.

```json
{
  "providers": [
    {
      "id": "workshop",
      "label": "Workshop",
      "execution": "server",
      "runner": "/opt/printstash-orca/printstash-orca",
      "config": "/etc/printstash-orca/config.json",
      "enabled": true
    },
    {
      "id": "desk",
      "label": "Desktop",
      "execution": "desktop",
      "runner": "/opt/printstash-orca/printstash-orca-client",
      "config": "/etc/printstash/desktop.json",
      "enabled": true
    }
  ]
}
```

Use at most four distinct IDs. The ID `browser` is reserved. Use
`"execution": "container"` for a container client. Keep these files outside
user-writable storage. Mount the registry, adapters and configuration read-only
at the same paths in the API and workers. A Docker client also needs the
socket mount described in the engine guide. Restart the affected processes
after changing their environment.

In **Settings → API & assistants → Slicing engines**, administrators can
disable or enable provisioned engines for everyone. Only entries enabled by
the operator appear there. API and workers must share `VAULT_DATA_ROOT`,
which holds the installation's `.slicing-policy.json`. Each account can
choose a default engine in its browser. A disconnected engine leaves the
others usable. Saved previews remain available when an engine is disabled.

### Slice in the browser

The optional browser engine runs Muon3D 0.6.0-m1.9 in a dedicated Web Worker.
Its embedded engine identifies itself as OrcaSlicer 2.5.0-dev. Expect different
toolpaths and estimates from the server's 2.5.3 engine. It supports
single-material slicing with the supplied X1 Carbon or M1 0.4 mm preset.

Supply a trusted local copy of that runtime. In one directory place
`manifest.json`, `engine-st.wasm`, `engine-st.mjs`,
`host.0f3228fe296b95e5.js`, `host-chunk.2eb1edc7a29e6cf5.js` and at least one
of `bbl-x1c-0.4.json` or `muon3d-m1-0.4.json`. Use regular files under an
absolute directory path without symlinks. Check the
[pinned SHA-256 values](../backend/app/modules/slicing/browser_runtime.py).
Set `VAULT_SLICING_BROWSER_RUNTIME` to that directory in both the API and
workers. The app serves the verified files from your installation to
authenticated sessions. It never needs a public runtime URL.

Use a current browser with WebAssembly and Web Crypto in a secure context
(HTTPS or localhost). The worker has two minutes to finish. Cancelling during
that step terminates the worker. After slicing, the tab sends the G-code
(up to 64 MiB) to PrintStash for verification and private preview. The server
checks the source, print volume, expected settings, commands, deposits and
statistics. It cannot prove the browser generated the intended shape.
Review the toolpath before saving or using the file. If the M1 profile
reports invalid line spacing, try a layer height of 0.20 mm or less.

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
