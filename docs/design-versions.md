# Design Versions

A Model keeps the history of its design. Each **Design Version** is one state
of the geometry: the mesh or CAD files you printed from, with its own G-code
Revisions, print history and notes. Uploading changed geometry adds a version.
It never replaces the files of an earlier one.

## Read the history

Open a Model and use the version selector under its title. **Design history**
shows every version as a **Graph** or a **List**:

- Each version has a number (`v1`, `v2`, ...), an optional name, notes about
  what changed, who added it and when.
- A version records the versions it was based on. Two versions based on the
  same parent are branches. A version based on several parents merges them.
- The **Active** badge marks the version the library uses. Archived versions
  stay in the history and can be restored.
- Each version shows its own Revisions and its print outcomes.

Selecting a version opens it without changing anything for anyone else. The
address keeps the choice as `?version=<id>`, so a link opens the same version.
While you view an inactive version, a banner names the active one.

## Add a version

1. Choose **New version** in the version selector or in Design history.
2. Pick the geometry file: STL, 3MF, OBJ or STEP. G-code and sliced project
   files are Revisions, not versions.
3. Choose the version it is **Based on** and, for a merge, the versions it is
   **Also based on**.
4. Give it a name and describe what changed, then choose **Create version**.

PrintStash checks the file before uploading it. A file that is already a
version of this Model is not added again. A file that belongs to another Model
you can view is refused, and the message names that Model. If you cannot view the
other Model, the file is accepted and nothing says that the other one exists.

The new version does not become active. Cards, quick print and new print
options keep using the active version until you activate another one.

## Remove a mistaken version

Choose **Remove version** on a version you added by mistake. Its files are
deleted, and its geometry is released, so the same file can become a version
of the Model it belongs to. Its number is not given again.

Only a version nothing depends on can be removed. PrintStash refuses to remove:

- the active version;
- a version another version is based on;
- a version with Revisions, including trashed ones, or with recorded prints;
- a version a share link shows.

## Activate a version

Choose **Activate** on a version. Cards, thumbnails, quick print, print
options and new queue entries then use it. Earlier versions keep their
Revisions and print history.

When a version newer than the active one has printed successfully, the Model
page suggests activating it. The suggestion only opens the confirmation; it
never activates anything by itself.

A version without G-code can be activated after a confirmation. Quick print is
then unavailable until you add a Revision to that version. PrintStash never
prints another version's G-code in its place.

If someone else activated a different version since you opened the Model, the
activation is refused and the history reloads.

## Revisions and printing

Each Revision belongs to one version. A version can have one recommended
Revision. To change the recommendation, mark another Revision of that version.

A Revision you [slice in PrintStash](slicers.md#slice-in-printstash) starts as
**Needs test**. Only an operator can recommend it or mark it known good, even
if it is the only one. If you delete the recommended Revision, PrintStash
selects the newest eligible one in the same version. If only experimental
slices remain, there is no automatic replacement.

When you add a Revision to a Model with several versions, choose the version it
was sliced from. OrcaSlicer uploads find the version that holds the source
file they name; when two versions hold a file with that name, the upload is
refused rather than guessed.

Saving a project in a slicer never creates a version.

## Compare versions

In **Files**, select a version and choose **Compare v1 with v3** to read two
versions together. The button names the pair: the selected version with the
active one, or the active one with the version it came from. When it came from
none, it is compared with the newest. It opens with the older
version as the **Reference** and the newer one to compare, so what a later
version added reads as added; pick either side at the top, or **Swap
versions**. One table holds both versions row by row: 3D previews with one
camera, notes, measured size, print outcomes and slicer estimates. A version
with nothing to report says why, such as "Not printed yet" or "No G-code
yet". **Back** returns to the Model where you left it.

**Geometry changes** measures what changed, in millimetres. Choose how to
see it on the viewer:

- **Deviation map** colours the compare version by how far its surface stands
  outside the reference (added, ochre) or inside it (removed, blue). Reference
  surface the new version no longer covers is drawn translucent, and
  **Removed material** hides it.
- **Side by side** draws each version in its own viewer with the same scale
  and one camera: the reference is coloured blue where material was removed,
  the compare version ochre where it was added.
- **Overlay** shows the reference as a translucent ghost over the compare
  version.

The panel leads with the share of surface changed, then the most material
added and removed and both volumes. A figure marked "at least" reached the
measuring range, a quarter of the part's diagonal.

- **Tolerance** sets what counts as unchanged, from ±0.02 mm to ±1 mm.
  Changing it takes effect at once: each measurement is read at every
  tolerance as it finishes, and the viewer recolours the parts on the
  graphics card.
- A version exported in another position or orientation reads as changed
  almost everywhere, so the panel aligns it for you and says so. **Align
  parts** turns this on or off: it searches for the rigid placement that fits
  best, including quarter turns and turns on the bed, and says how far it
  moved and turned the part. It never rescales. When the exported position
  already fits, it is kept. Each placement is measured once, so switching
  back is immediate.
- With several mesh files in a version, choose the **Part**. Parts pair by
  file name, then a single remaining part on each side pairs with the other.
  If a renamed part has no match, choose it in **Compared with**. **Pair by
  name** undoes your choice. Swapping the versions keeps the pair, the view and
  the tolerance.
  A part in one version only, or with the same bytes or geometric
  fingerprint in both, is reported instead of measured.
- Parts the 3D preview would wait to load wait here too, behind **Compare
  geometry**.

Measuring runs in two background threads in the browser, one per direction,
on the meshes the 3D preview reads. Nothing is sent to the server, and the
rest of the page stays responsive while it runs.

## Sharing, export and the vault

- A share link shows the version that was active when the link was created.
  Later versions and later activations never appear on an existing link.
- Portable exports carry the whole history, including branches, merges, names,
  notes and the active version. An archive from an earlier release imports as
  one version.
- The vault audit checks the recommended Revision of each version.
- Trash and purge act on the whole Model, including every version.

## Upgrading

The upgrade gives every existing Model one version, `v1`, holding all of its
files, and makes it active. A Model that already had several source files keeps
them together in `v1`. PrintStash does not infer an ancestry from upload order
or file names. Existing share links are pinned to `v1`.

## API

| Request | Purpose |
| --- | --- |
| `GET /api/v1/models/{id}/design-versions` | The history, newest first, with `limit` and `before` for paging |
| `GET /api/v1/models/{id}/design-versions/{version_id}` | One version |
| `POST /api/v1/models/{id}/design-versions/preflight` | Check a file's SHA-256 and parents before uploading |
| `POST /api/v1/models/{id}/design-versions/{version_id}/activate` | Activate, given `expected_active_version_id` |
| `PATCH /api/v1/models/{id}/design-versions/{version_id}` | Edit the name or notes, or archive |
| `DELETE /api/v1/models/{id}/design-versions/{version_id}` | Remove a version nothing depends on |

Upload a version through [resumable artifact uploads](artifact-uploads.md)
with purpose `design_version`, `parent_version_ids`, `version_label` and
`version_notes`. A
Revision upload names its version with `design_version_id`.

The reads accept a **Read library** API key. The MCP tool
`list_design_versions` returns the same history to an assistant.

Error codes:

| Code | Meaning |
| --- | --- |
| `design_version_active_changed` (409) | The active version changed since it was read |
| `design_version_active_archive` (409) | The active version cannot be archived |
| `design_version_archived` (409) | The version is archived; restore it first |
| `design_version_active_remove` (409) | The active version cannot be removed |
| `design_version_has_children` (409) | Another version is based on this one |
| `design_version_has_revisions` (409) | The version has Revisions |
| `design_version_has_prints` (409) | The version has recorded prints |
| `design_version_shared` (409) | A share link shows this version |
| `design_version_duplicate` (409) | The file is already a version of this Model |
| `design_source_conflict` (409) | The file belongs to another Model |
| `design_version_required` (400) | The Model has several versions; name one for the Revision |
| `design_version_geometry_required` (400) | A new version needs geometry, not G-code |
| `orca_source_version_ambiguous` (409) | Two versions hold a source file with that name |

## Decisions

**Versions live inside the Model.** A Model keeps its identity, Collection,
share links and print history across design changes. A separate Model per
version would split that history. Splitting the identity from the files
instead would have broken every existing link and API key.

**The history is a graph, not a list.** Real design work branches and merges.
Each version records its parents, numbers grow monotonically, and a parent
always has a lower number than its child, so the history has no cycles.
Versions are never rewritten; corrections go into a new version, and names,
notes and the archived state are the only editable fields. The one exception
is a mistaken upload: a version nothing depends on can be removed, because
otherwise its file would stay bound to the wrong Model for good.

**Latest, active and selected are separate.** Adding a version is not the same
as trusting it. Only an explicit activation changes what the library prints,
and it checks the version it expects to replace, so two people cannot
overwrite each other's choice unnoticed.

**One owner per geometry file.** A source file's SHA-256 belongs to exactly one
version of one Model. Uploading the same file again is idempotent, and a file
owned by another Model is refused instead of merged. A Model's original
identity hash is kept as the source of its first version.

**The recommendation follows the version.** Each version keeps its own
recommended Revision. Falling back to another version's G-code would print a
different design than the one shown, so a version without G-code has nothing
to print.
