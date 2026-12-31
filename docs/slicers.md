# Send G-code from your slicer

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
