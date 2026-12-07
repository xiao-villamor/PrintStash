# 3MF geometry capabilities

PrintStash retains every imported Artifact's original bytes. Geometry analysis,
STL viewer conversion and thumbnails are independent derived outputs; refusing
geometry does not prevent downloading the original or using a validated embedded
preview.

## Interpreted geometry

The bounded XML reader supports Core triangle meshes, component assemblies and
build placements. It resolves the primary model through the OPC relationship,
then follows reachable objects and referenced model parts. Unrelated `.model`
parts do not enter measurements. Whole-package archive safety checks still apply
to unreachable entries.

Resource coordinates and affine transforms remain float64. Supported physical
units are micron, millimeter, centimeter, inch, foot and meter; outputs use
millimetres. Nested nonsingular transforms, nonuniform scales and reflections are
supported. Bounds describe vertices referenced by triangles. Legacy slicer
`printable="false"` and `printable="0"` build items are excluded as a compatibility
rule, even though Core 1.4 does not declare that attribute.

The supported Production extension subset is external model-part references
through `p:path`, including referenced component objects and their transforms.
This is **not full Production extension conformance** or a claim of support for
every 3MF extension. Materials, appearance and optional slicer metadata are not
interpreted as additional geometry capabilities. They remain in the original.

## Required capabilities and refusals

Each reached model part's `requiredextensions` prefixes resolve against its XML
namespace declarations. The URI determines the capability; a familiar prefix
bound to an unknown URI is still refused. Core and the supported Production
reference subset are recognized. An unknown required namespace raises a typed
unsupported-capability refusal rather than producing incomplete Core-only
geometry. An undeclared required prefix is invalid source input.

| Output | Unknown required capability |
| --- | --- |
| Mesh metadata | Failed derivative with `failure_reason="unsupported_capability"`; no successful measurement publication |
| Similarity fingerprint, when enabled | Unsupported geometry evidence with `failure_code="unsupported_3mf_capability"`; no usable geometry descriptor |
| On-demand viewer STL | First request accepts preparation; terminal response is HTTP 422 with `detail="unsupported_capability"` |
| Embedded thumbnail | A validated embedded image can still become a ready thumbnail |
| Original download / slicer handoff | Original Artifact bytes remain available through the usual authorization checks |

Refusals for malformed input and exhausted package or geometry budgets remain
separate from unsupported capabilities. Failed outputs retain their terminal
reason for unchanged bytes and recipe; repeated viewer requests do not restart
conversion. Explicit retry or a new recipe can make work eligible again.

Previously calculated similarity results can become stale when interpretation
changes. Re-run analysis before confirming a match or creating a multipart
Model from stale evidence.

## Reader and limits

ZIP entries, decoded bytes, XML documents, reference traversal and expanded faces
remain bounded. Loading and STL conversion run under supervised worker memory and
time limits. A small archive with too many placements can still be refused.

See [compute settings](compute.md#settings) for the XML and memory budgets.

## Compact 3MF downloads

An STL or 3MF Artifact can be downloaded as a compact, canonical 3MF from the
file's menu in a Model's **Files** tab, or with
`GET /api/v1/files/{id}/canonical-3mf`. The original Artifact is not changed.

The package holds only the placed geometry, read with the same limits and
refusals as above:

- one Core model part, in millimetres, whatever unit the source used;
- one object per unique mesh, with the object type the source declared, and one
  build item per placement with its composed transform, so a mesh placed many
  times is stored once;
- no slicer settings, plates, thumbnails, materials, metadata or unreferenced
  parts, and no build items the source marked as not printable.

STL has no units, so its coordinates are taken as millimetres. Equal positions
share one vertex, and facets whose corners coincide (they enclose no area) are
left out. A closed, consistently wound STL becomes a `model` object; any other
STL becomes a `surface`. Binary STL coordinates are written as the shortest
decimal that reads back to the same float32, so no precision is lost.

Every part is Deflate-compressed and the output is deterministic: the same
source always produces the same bytes. Shared vertices and compression usually
make the package a fraction of an STL's size.

The first request records the demand and answers `202` while a background Job
converts the file in a supervised worker; later requests return the package.
A file the writer cannot read answers `422` with its reason, as the viewer STL
does, and is not converted again until it is retried from the file's
processing status. Like 3D previews, downloads follow the mesh processing
setting (`derivatives_mesh_enabled`): while it is off, a package that is not
ready yet answers `409`.

The writer is the `printstash-3mf` crate, built into the image's native
module. A server built from source without that module answers `501`
(`canonical_3mf_unavailable`).

## Converting projects between OrcaSlicer and Bambu Studio

PrintStash reads which slicer saved a 3MF project from the `Application`
metadata of its root model (`OrcaSlicer-2.3.0`, `BambuStudio-02.09.02.62`) and
shows it in the project's settings (`slicer` in
`GET /api/v1/files/{id}/project-profile`). A project saved by one of the two
can be converted for the other:

- the file's menu in a Model's **Files** tab offers *Download for Bambu Studio*
  on an OrcaSlicer project and *Download for OrcaSlicer* on a Bambu Studio
  project (`GET /api/v1/files/{id}/project-conversion`);
- **Open in slicer** converts first when the chosen slicer is the other one:
  `GET /api/v1/files/{id}/slicer-url?slicer=bambu_studio` answers `202` while
  the project is converted, then a login-free link to the converted project
  with `converted_for` naming the slicer. Opening a project in the slicer that
  saved it, or in PrusaSlicer, links the original as before. Until the
  project's settings have been read, the original opens.

The converted project keeps the geometry, placements, plates, embedded
profiles and every setting, rewriting only the settings the two slicers save
differently:

- Orca saves the skin and skeleton infill line widths as a percentage of the
  nozzle diameter; Bambu Studio needs millimetres.
- Orca's automatic top and bottom paint penetration (`0`) becomes the matching
  shell layer count, which Bambu Studio needs explicitly.
- The enabled vertical shell rule is `ensure_all` in Orca and `enabled` in
  Bambu Studio.

Other settings are copied as saved; which of them the destination applies
depends on its version and printer profile. The pair verified with both
slicers is OrcaSlicer 2.5.3 and Bambu Studio 02.09.02.62.

A project is refused, with its reason, rather than converted wrongly when:

| Reason | Why |
| --- | --- |
| `not_a_slicer_project` | Neither OrcaSlicer nor Bambu Studio saved it |
| `sliced_project` | It already holds sliced G-code |
| `signed_project` | It carries an OPC signature the conversion would break |
| `unsupported_project_setting` | A width over mixed nozzle sizes, a zero layer count, or a per-object override of a translated setting |
| `invalid_project_profile` | Its saved settings are missing or unreadable |

Conversion runs like a compact 3MF download: a background Job in a supervised
worker, recorded once per file, following the mesh processing setting. The
converter is the same crate's `convert_project`; a server built without it
answers `501` (`project_conversion_unavailable`). The original is not changed.

## Sliced archives (0.16.0 preview)

An explicit `.gcode.3mf` filename identifies a G-code Revision, even when the
archive also contains source meshes. The original archive remains downloadable.
The G-code viewer lists its canonical `Metadata/plate_<N>.gcode` members; the
Send dialog chooses which plate to transfer through the existing printer
provider. Queued jobs, batch copies and print history retain that choice.
See [provider support](provider-support.md#sliced-g-code-archives-0160-preview)
for transport limits. Plain `.3mf` projects continue to use the geometry
capabilities described above and can preview embedded G-code when present.
