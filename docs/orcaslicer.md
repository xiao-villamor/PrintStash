# OrcaSlicer native upload hook

PrintStash's dependency-free OrcaSlicer hook uploads an exported G-code file and,
when Orca identifies exactly one source object, attaches it to the existing Model
as a new G-code Revision. The source STL, 3MF, OBJ, STEP/STP, or DXF must already
exist in PrintStash. The hook never creates source lineage from the output G-code
name, a fuzzy match, or a user-maintained mapping file.

## Configure OrcaSlicer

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

## Edit and save a project

Use **Open project in OrcaSlicer** for a 3MF in PrintStash, including a source
indexed from a read-only external library. This action requires a build of
OrcaSlicer with plugin project links and the PrintStash plugin enabled for the
same server. Configure the server URL and account in the plugin before opening
the link. In the plugin's **Permissions** tab, add that server under **Network
access → HTTP network** and allow it to start threads. Orca stores the network
grant for the server's scheme and host. The standard **OrcaSlicer** menu item
still opens the file directly.

On the Model overview, the project action opens the newest saved working version
of its source. Choose a file explicitly under **Files** to reopen an earlier
version or the author’s original. A working version opens with its saved
project settings. The original follows OrcaSlicer’s import preference. The project
action remains available after a print result is recorded and when print history
cannot be read.

Saved working versions stay under the same source and Model in PrintStash’s managed
storage. PrintStash never overwrites the external source or writes saved project
versions into its library, and external-library write-back does not need to be
enabled. Saving requires edit access to the source Model’s collection; permission
to read the source alone does not grant permission to save a version.

Use **Save Project** in OrcaSlicer to save a local 3MF and send the edited snapshot
to the source Model. Saving without edits keeps the local file linked to the Model.
**Save Project As** retains the association. An unsuccessful transfer leaves the
local save and its queued snapshot available. Use **Retry**
in the Orca notification to resend the queued save.

## Mapping behavior

- A single-object export with one exact, live, editable source filename attaches
  to that existing Model. The Revision defaults to `needs_test` and is not made
  recommended automatically.
- A filename present on more than one editable Model returns
  `orca_source_ambiguous`. A named source that does not exist returns
  `orca_source_not_found`. Neither case creates a Model, Revision, or staged job.
- A multi-object plate is never attached to its first object. In the default
  permissive mode it becomes a standalone plate-context Model while retaining
  all object labels. `--strict-mapping` rejects it instead.
- If Orca supplies no usable source identity, permissive mode keeps the legacy
  standalone-upload behavior. Strict mode rejects it before staging bytes.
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
