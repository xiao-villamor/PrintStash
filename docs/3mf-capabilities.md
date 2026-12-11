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

## Converting slicer projects

In **Files**, choose **Download for Bambu Studio** or **Download for OrcaSlicer**.
Choosing the other slicer in **Open in slicer** uses the same conversion. In both
places PrintStash prepares a separate file and shows a conversion report. Review
and acknowledge any lost or unverified properties before continuing. The filename
says **Converted for** the target slicer. You can always download the original.

| Source version | Destination version | Fidelity | Evidence and limits |
| --- | --- | --- | --- |
| OrcaSlicer 2.4.0, 2.5.3 | Bambu Studio 02.09.02.65 | project-partial | CLI re-export retained two plates, placements, an assembly, filament assignments, object overrides, paint markings and creator/license metadata in the fixture. Fork-specific settings can reset. |
| Bambu Studio 02.09.02.65 | OrcaSlicer 2.5.3 | project-partial | The same project structure survived CLI re-export. This Orca CLI required `--allow-newer-file` for the Bambu version stamp. Target preset resolution and painting behavior while slicing remain unverified. |
| OrcaSlicer 2.3.0, 2.3.2 | Bambu Studio 02.09.02.65 | project-partial | The CLI loaded each single-object fixture and exported settings. PrintStash also recognizes the 2.3.1 writer stamp. See the [fixture manifest](../backend/tests/fixtures/project-conversion/README.md). |
| OrcaSlicer or Bambu Studio | PrusaSlicer 2.9.x and later | geometry | The [PrusaSlicer import matrix](https://github.com/prusa3d/PrusaSlicer/blob/master/doc/3mf-import-matrix.md) documents a shapes-only import. Preservation of the source's plate layout is unverified. |
| PrusaSlicer 2.x | OrcaSlicer 2.5.3 | geometry | The [native Orca reader](https://github.com/OrcaSlicer/OrcaSlicer/blob/v2.5.3/src/libslic3r/Format/3mf.cpp) recognizes Prusa projects and loads their model metadata. Preset fidelity remains unverified. |
| OrcaSlicer or Bambu Studio | Cura 5.14.1 | geometry | Cura has a [3MF mesh reader](https://github.com/Ultimaker/Cura/blob/5.14.1/plugins/3MFReader/ThreeMFReader.py). Its [workspace reader](https://github.com/Ultimaker/Cura/blob/5.14.1/plugins/3MFReader/ThreeMFWorkspaceReader.py) needs Cura's own container stacks. |
| OrcaSlicer or Bambu Studio | Creality Print 7.x | unsupported | PrintStash has no writer for this direction. The [Creality Print 7.3.3 reader](https://github.com/CrealityOfficial/CrealityPrint/blob/v7.3.3/src/libslic3r/Format/bbs_3mf.cpp) recognizes Bambu Studio and Orca tags. Native settings fidelity is unverified. |
| Sliced, signed, incompatible, or ambiguous project | Either conversion target | unsupported | The conversion fails with a reason. |

`project` means the target applies the project settings and plates. `project-partial`
means the target loads the geometry and plates while some settings may change.
`geometry` refers to the target’s own import, including placement where its importer
supports it. `unsupported` means PrintStash does not produce a conversion.

The latest Orca and Bambu pair also sliced both fixture plates and exported
filament records for each. The inherited presets in the corpus were tested
with matching base presets installed in the target.

For Orca to Bambu, PrintStash resolves skin and skeleton infill widths against
the saved nozzle diameter, first-layer travel acceleration against saved travel
acceleration, and automatic paint penetration against the matching shell layer
counts. It maps equivalent vertical-shell modes in both directions. It refuses
dependent per-object overrides, missing or ambiguous calculation inputs, and
vertical-shell modes with no audited equivalent.

The report records every source archive member and saved project and object
setting. `preserved` on a member means its bytes were copied. `translated`
records a specific representation change. `lost` marks settings that the
tested target discarded even though their bytes remain available. Unverified
rows include painting, other settings and fork-specific data where target
behavior still needs checking. Preset names may resolve differently in the
target, and `different_settings_to_system` refers to the source slicer’s presets.

PrintStash determines the conversion direction from the root model’s
`Application` and `OrcaSlicer` metadata and the saved settings dialect. Modern
Orca versions write a padded Bambu compatibility version separately from the
Orca version. A Bambu re-save can retain an earlier Orca tag. When the evidence
disagrees, the conversion refuses with `slicer_identity_ambiguous`.

The download API prepares a conversion through a background Job. Use
`GET /files/{id}/project-conversion?report=true` to retrieve the report and its
digest. Pass the digest as `acknowledged_report` on the download or on a follow-up
`/files/{id}/slicer-url` request for the target slicer. The handoff token is
bound to that report. The output also carries the report as
`Metadata/printstash_conversion.json`. A server without the native conversion
capability returns `501` for conversion requests.

## Sliced archives (since 0.16.0)

An explicit `.gcode.3mf` filename identifies a G-code Revision, even when the
archive also contains source meshes. The original archive remains downloadable.
The G-code viewer lists its canonical `Metadata/plate_<N>.gcode` members; the
Send dialog chooses which plate to transfer through the existing printer
provider. Queued jobs, batch copies and print history retain that choice.
See [provider support](provider-support.md#sliced-g-code-archives-since-0160)
for transport limits. Plain `.3mf` projects continue to use the geometry
capabilities described above and can preview embedded G-code when present.
