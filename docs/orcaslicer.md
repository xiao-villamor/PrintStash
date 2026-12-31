# OrcaSlicer

The PrintStash plugin puts your library inside OrcaSlicer. Add a Model to the plate,
see which settings printed it well before, and every G-code you export is saved on that
Model, with its project.

It needs OrcaSlicer 2.5.1 or later and was tried on 2.5.5 for Linux. For older
versions, or to send prints to a printer's queue, use
[Send G-code from your slicer](slicers.md). The [upload script](#upload-script) gives
more control over source matching.

## Install the plugin

1. Download [PrintStash.whl](https://github.com/xiao-villamor/PrintStash/releases/latest/download/PrintStash.whl). Keep that file name: OrcaSlicer treats another name as another plugin.
2. In OrcaSlicer, open the menu next to **File** and choose **Plugins**.
3. Open the arrow beside **Install plugin**, choose **Install local plugin**, press the button and pick the file.
4. Turn on **Activate** beside PrintStash and allow it to create a thread. It uploads in the background with it.
5. Open the **PrintStash** tab. Enter the address you use in the browser, your username and your password, then allow the connection to that server.

The password is used once to create a key that can only read the library and add files.
OrcaSlicer keeps the key in its own settings, without encryption. You can revoke it in
**Settings → API & assistants**. If you sign in with single sign-on, choose **Use an API
key** and paste a key with **Read and upload** access.

To update, install the new file over the old one and activate it again. The connection
stays; OrcaSlicer asks for its permissions again.

## Add a Model from the library

Type in **Add from your library** at the top of the panel beside the plate and press
Enter to add the first match, or choose another one with the arrow keys or the mouse.
Over an empty plate the panel offers your newest Models. The **PrintStash** tab shows
more of them at once, with bigger pictures: select one to add it.
If the current design of a Model has several files, choose one. OrcaSlicer opens STL, 3MF, OBJ and
STEP files. It places each part in the middle of the plate: press **Arrange** when you add
several.

The plugin remembers which library file each part is. Its G-code returns to that Model,
also when another Model has a file with the same name. A plate with parts of several
Models is saved as its own Model.

OrcaSlicer asks for permission each time a plugin opens a new file. To stop the
questions, turn on **Full access** for PrintStash in **File → Plugins**. That option
removes every limit OrcaSlicer puts on the plugin, not only this one.

## See what worked before

For each Model on the plate the panel shows
the most useful Revision: the recommended one first, then the ones that printed well.
You see its settings, its notes and how many prints went well or failed. Choose another
Revision in the list to compare. Only administrators see the print counts, as in
PrintStash.

Parts you load from your own folders are found by their file name.

Close the panel to keep it closed. **Panel beside the plate** in the tab opens it
again.

## Label and notes

Write a **Label** at the bottom of the panel. **Notes** appears once you start. Both go
with the next G-code you save, and the fields empty themselves. A new Revision is always **Needs test**. Mark
it as known good or failed in PrintStash once it is printed.

## What it saves

- **Exports.** Each exported G-code appears in the tab and is uploaded at once. If
  PrintStash is off, the file waits on your computer and is sent later, even after you
  restart OrcaSlicer.
- **Direct prints.** **Print** and **Upload** to a Klipper or OctoPrint printer save the
  same file that the printer receives. Tried with a simulated printer. If that Klipper
  printer is also in PrintStash, each print appears on the Revision it used, by the name
  and size of the file. Keep **Exclude objects** on in the process settings. Without it,
  Moonraker changes the size of the file and only the name is left to compare.
- **Bambu Lab printers.** OrcaSlicer does not tell plugins when a plate is exported, so
  each slice appears as **Sliced, not saved**. Press **Save** to keep it. Printing or
  sending saves it by itself when only one slice is waiting. Not tried with a printer.
- **The project.** The 3MF goes with the G-code: layout, supports, paint and settings.
  **Open project** in the panel brings it back, and the Revision's menu in PrintStash
  downloads it. OrcaSlicer pauses for a moment while it writes the copy, a few seconds
  for detailed models. Turn **Save the project too** off to skip it. A Bambu Lab slice
  that you save with **Save** has no project, because the plate may have changed since.
- **Which Model.** Parts from the library go to their Model. Otherwise, a plate with one
  source file goes to the Model that holds a file with that name. See
  [where the file goes](slicers.md#where-the-file-goes). Everything else goes to the
  **Collection** you choose in the tab.

Turn **Save exports** off to stop without disconnecting.

## Good to know

- The plugin adds its step to the process preset in use, so OrcaSlicer marks the preset
  as modified. If it asks when you change presets, any answer works: the plugin adds
  the step again. It also asks when you open a project; either answer works.
- Files from the library are kept in OrcaSlicer's plugin folder and deleted a month after
  you last used them.
- On Linux, **View** opens your browser, and OrcaSlicer asks once for each Model. On
  Windows and macOS it opens a window inside OrcaSlicer. The plugin was not tried on
  those two yet.
- If you did not allow the thread, OrcaSlicer turns the plugin off. Activate it again in
  **Plugins**.

| Message | What to do |
| --- | --- |
| OrcaSlicer needs your permission to reach PrintStash. | Press **Connect** or **Try again** and allow it. |
| OrcaSlicer needs your permission to open the file. | Press the button again and allow it. |
| It is no longer in PrintStash. | The Model or the file was deleted. |
| PrintStash no longer accepts this key. | The key was revoked or expired. Disconnect and connect again. |
| The certificate of this address is not trusted by this computer. | Use an address with a trusted certificate, or `http://` inside your network. |
| Update PrintStash. | The server is older than the plugin needs. |

## Upload script

This dependency-free script uploads an exported G-code file and,
when Orca identifies exactly one source object, attaches it to the existing Model
as a new G-code Revision. The source STL, 3MF, OBJ, STEP/STP, or DXF must already
exist in PrintStash. The script never creates source lineage from the output G-code
name, a fuzzy match, or a user-maintained mapping file.

Use Python 3 to run [`scripts/printstash_orca_push.py`](../scripts/printstash_orca_push.py)
as a post-processing script under **Process → Others**. Orca appends the exported
file path as the final argument:

```text
/usr/bin/python3 /path/to/printstash_orca_push.py --url https://printstash.example.com --username YOUR_USERNAME --api-key psk_YOUR_KEY --collection "Functional/Brackets"
```

The script uses only Python's standard library. Keep the API key out of the
script file and out of Orca custom G-code. `PRINTSTASH_URL`,
`PRINTSTASH_USERNAME`, and `PRINTSTASH_API_KEY` can supply the three connection
arguments instead.

Orca runs post-processing scripts on a temporary `<name>.pp` copy of the export
and passes the real name in `SLIC3R_PP_OUTPUT_NAME`; the hook uploads under that
real name.

Orca object labels are enough for ordinary single-object exports. To make the
native placeholder evidence explicit across profiles, add these comments to a
custom G-code section that Orca includes in the exported file:

```gcode
; printstash:input_filename={input_filename}
; printstash:first_object_name={first_object_name}
; printstash:num_objects={num_objects}
; printstash:num_instances={num_instances}
; printstash:plate_name={plate_name}
```

Unexpanded placeholders are ignored safely. Where Orca supplies equivalent
`SLIC3R_` runtime values, they take precedence; custom markers then take
precedence over native G-code object labels. `.gcode.3mf` exports are accepted
and contribute their embedded G-code labels and project metadata.

### Mapping behavior

- A single-object export with one exact, live, editable source filename attaches
  to that existing Model, in the [Design Version](design-versions.md) that holds
  the source file. The active version does not change. The Revision defaults to
  `needs_test` and is not made recommended automatically.
- When two Design Versions of the Model hold a source file with that name, the
  export returns `orca_source_version_ambiguous` and nothing is created.
- A filename present on more than one editable Model returns
  `orca_source_ambiguous`. A named source that does not exist returns
  `orca_source_not_found`. Neither case creates a Model, Revision, or staged job.
- A multi-object plate is never attached to its first object. In the default
  permissive mode it becomes a standalone plate-context Model while retaining
  all object labels. `--strict-mapping` rejects it instead.
- If Orca supplies no usable source identity, permissive mode keeps the legacy
  standalone-upload behavior. Strict mode rejects it before staging bytes.
- If the sliced file belongs to a Model in Trash, the export creates another Model and
  leaves that one in Trash, because a slicer cannot ask whether to restore it.
- The hook hashes the file and normalized context into a deterministic submission
  ID, so its retries resolve to one Revision.

`--revision-label`, `--revision-notes`, `--revision-status`, and `--recommended`
use the existing Revision fields explicitly. `--model-name` and `--tags` are
deprecated compatibility options for context-free standalone uploads; neither
participates in source resolution, and new configurations should omit them.

The hook always exits `0`: unavailable PrintStash, invalid metadata, login
failure, and upload failure must not interrupt Orca's export. Diagnostics go to
`~/.printstash_orca_push.log` by default. To inspect only the normalized,
non-secret context without logging in or uploading, run:

```text
python3 scripts/printstash_orca_push.py --diagnostic-output /tmp/orca-context.json /path/to/export.gcode
```

The diagnostic never dumps the process environment, password, API key, or access
token.

## Inspect captured settings in Profiles

After a G-code upload finishes processing, open **Profiles → Filaments** or
**Printers** and open **Details** on the corresponding profile. Profiles start
collapsed with a compact summary. Details show notes and captured slicer
configurations in a reading view. Choose **Edit** to reveal the profile fields
and multiline notes editor; closing the editor saves valid changes and keeps
unfinished drafts available. The slicer-settings section and each variant can
also be collapsed. Material and brand match filament observations; the machine model
matches printer observations. Matching is case-insensitive and ignores surrounding
spaces. A name alone is never enough; profiles without those attributes have no
associated observations. Changing those attributes changes the observations shown.

Equal settings with the same slicer version and machine context form one variant.
Different preset names or setting values stay separate. Missing slicer or machine
identity keeps observations separate. Expand **View settings** to search values
and inspect source files, upload dates and Model links. Process settings (layer
height, infill, speeds) remain attached to each source file. Multiple filament
values preserve their original serialization and order as a complete observed
configuration, rather than being assigned individually to spools.

Sources load in bounded pages on demand. **Load more source files** merges matching
configurations into the variants already shown. Counts describe the loaded files;
the page explicitly indicates when more remain. No saved profile fields, costs,
notes or Spoolman values are replaced by these observations.

The capture reads supported setting comments from the beginning and end of the
G-code, including supported binary G-code metadata. Availability depends on what
the slicer exported: a missing setting does not imply its default value. Existing
G-code files are reprocessed in the background after upgrading; use **Refresh**
as processing completes. Only live files in Models you can access are listed.

This first version captures standalone G-code files. Profile details do not yet inspect embedded plate G-code or project presets inside `.3mf` or
`.gcode.3mf` containers.

These entries describe individual prints. They are not a full slicer preset
backup and cannot restore a complete OrcaSlicer or Bambu Studio configuration.
Unused presets, inherited defaults and project overrides may be absent. Custom
G-code, post-processing scripts and connection credentials are not captured.
Observed values are read-only details inside the editable profile.

The read-only `GET /api/v1/slicer-profiles/{kind}/{profile_id}` endpoint
(`kind` is `filament` or `printer`) filters observations for a catalog profile.
The original `GET /api/v1/slicer-profiles` endpoint remains available. Both return `items` and
`next_before_id`. Follow that cursor even if a page has no items: older files
without captured settings may still be waiting for reprocessing. `limit`
defaults to 20 and is capped at 50.

## API contract

`POST /api/v1/ingest/orca` is multipart form data with a required `file` and an
optional version-1 `native_context` JSON string. The hook also sends a 64-character
hex `submission_id`. The normalized context contains `classification`, `source`,
`slicer`, `printer`, `filaments`, `process`, `print_stats`, and `field_sources`.
For example:

```json
{
  "version": 1,
  "classification": "single_object",
  "source": {
    "filename": "bracket.stl",
    "basename": "bracket",
    "first_object_name": "bracket.stl",
    "object_count": 1,
    "instance_count": 2,
    "plate_name": null,
    "project_name": null,
    "object_labels": [
      {"name": "bracket.stl", "object_id": "0", "copy_index": 0},
      {"name": "bracket.stl", "object_id": "0", "copy_index": 1}
    ]
  },
  "slicer": {"name": "OrcaSlicer", "version": "2.3.2"},
  "printer": {"model": "Ender-3 V3 SE", "preset": "Workshop"},
  "filaments": [{"type": "PLA", "preset": "Generic PLA"}],
  "process": {"preset": "0.20mm Standard"},
  "print_stats": {"estimated_time_s": 4296},
  "field_sources": {"source.filename": "gcode_object_label"}
}
```

Destination fields are `collection`, `strict_mapping`, and
`target_library_id`. Revision fields are `revision_label`, `revision_status`,
`revision_notes`, and `is_recommended`. `source_hash`, `model_name`, and `tags`
remain compatibility fields; a client-supplied `source_hash` must agree with the
Model resolved from native context.

Successful intake returns `202` with a Job ID. Poll `GET /api/v1/jobs/{job_id}`;
its terminal result identifies the Model and Artifact. Validation failures use
`422`, an unknown exact source uses `404`, and an ambiguous exact source uses
`409`. The full normalized context is returned as
`files[].metadata.native_context` in Model detail responses.
