# printstash-3mf

A standalone reader and writer of bounded 3MF Core geometry (with Production
paths). The application uses it to write canonical 3MF packages (compact 3MF
downloads, see [3MF capabilities](../../../docs/3mf-capabilities.md#compact-3mf-downloads))
and to convert projects between OrcaSlicer and Bambu Studio
([conversions](../../../docs/3mf-capabilities.md#converting-projects-between-orcaslicer-and-bambu-studio)),
through the image's native module (`backend/rust`, `printstash_native`).

Its reader also reproduces the PrintStash reference measurements for the
metadata derivative: extremes in millimetres, the placed triangle count, and
volume evidence, including the thumbnail engine's global topology step. The
application does not measure with it yet; geometry measurement still uses the
Python and lib3mf readers.

The crate is self-contained. It has no Python, framework, or service
dependency and no global mutable state. Every operation gets its own source,
budget, and limits.

## Rust API

```rust
use printstash_3mf::{
    Budget, CancelToken, Control, Limits, Topology, TopologyBudget, measure, read_scene,
};

let cancel = CancelToken::new(); // cancel.cancel() from any thread
let control = Control::new(
    Limits::default()
        .with_max_memory(512 << 20)
        .with_timeout(std::time::Duration::from_secs(30))
        .with_cancel(cancel.clone()),
);
// Any `Read + Seek`: a file, or bytes already in memory.
let scene = read_scene(std::io::Cursor::new(bytes), Budget::default(), &control)?;
let measured = measure(&scene, Topology::Global(TopologyBudget::new(1_000_000)?), &control)?;
```

| Item | Contract |
| --- | --- |
| `read_scene(source, budget, &control)` / `read_scene_path` | Reads one package. `read_scene_observed` also fills `Telemetry` (phases, inflation, tracked peak), even when the read fails. |
| `Scene` | Immutable and `Send + Sync`. Holds validated unique `Resource`s (`vertices() -> &[[f64; 3]]` in mm, `triangles() -> &[[u32; 3]]`, indices always in range) in the reference's `part#id` order. Each instance has a resource index (`instance_resources() -> &[u32]`) and a composed 3×4 `Affine` (`transforms()`), in build order. `footprint_bytes()` is the size of the scene's own arrays. |
| `measure(&scene, topology, &control)` | Computes extremes from referenced vertices under each placement, plus the placed count and `Volume`. Placed geometry is never materialised, except by the global step. |
| `Topology::PerResource` | Equivalent to `measure_scene`. An open resource gives `Volume::TopologyRequired`. |
| `Topology::Global(TopologyBudget)` | Adds the engine's step: if the placed scene has at most `max_faces` triangles, welds it like `compose_scene` followed by trimesh `merge_vertices` (positions rounded half-to-even to 1e-8 mm; each group keeps its first position; reflected placements are reversed). It then decides closure, winding, and the integral on the welded whole. |
| `Measurement` | `bounds_min`, `bounds_max`, `dimensions()`, `triangle_count`, `instances`, `resources`, `unique_vertices`, `unique_faces`, `volume`, and `welded_vertices` (set when the weld was built). |

The same `Control` may serve several operations in sequence: one operation per
thread at a time. Different operations on different threads share nothing
except an optional `CancelToken`. One `Scene` can be measured concurrently from
many threads.

### Volume evidence

| `Volume` | Meaning |
| --- | --- |
| `Measured(mm³)` | The signed surface integral is finite and positive. Each connected component is integrated about its own origin, the first corner of its first face, as `signed_mesh_integral` does. Cavities subtract and overlapping closed placements add. |
| `Unavailable(cause)` | `not_watertight` (still open after the weld), `inconsistent_winding`, `non_positive_integral`, or `nonfinite_integral`. |
| `TopologyRequired` | Some resource is open and the global step was not requested. |
| `TopologyNotEvaluated(cause)` | The global step was requested but gave no answer. Causes: `face_budget` (the scene has more faces than the step's budget), `memory_limit` (the weld would pass the memory ceiling), `numeric_range` (a placed coordinate is non-finite, or its 1e-8 mm key overflows i64). Dimensions and count are unaffected. |

The reader never infers volume from the bounding box and never reports zero
for an unknown volume.

### Errors

`ReadError` has three variants:

* `Rejected(Reason)`: a contract refusal with the reference's reason code.
* `UnsupportedCapability(namespace URI)`.
* `Interrupted(Interruption)`: `cancelled`, `deadline_exceeded`, or `memory_limit`.

`ReadError::class()` returns one of four classes: `invalid`, `unsupported_capability`,
`budget` (work budget, memory, deadline), and `cancelled`. The codes are pinned in
`backend/benchmarks/mesh/rust-3mf-contract.json`.

## Limits

* **Reference limits** (`Budget` plus the constants in `contract.rs`): archive
  entries, bytes and ratio; XML bytes per operation; XML depth and token size;
  indexed objects, build items and pending references; scene resources,
  instances, depth, faces and vertices. They match the Python reference,
  including the exact boundary cases.
* **Memory** (`Limits::with_max_memory`): the ceiling applies to reserved
  working memory:
  * mesh arrays, charged at their admitted counts *before* the second pass
    allocates them
  * the ZIP directory index and variable-length entry metadata, plus the
    directory tail and any ZIP64 footer extension
  * XML event-buffer growth, charged before exposing bytes to the parser
  * model index metadata, relationship payloads and the ZIP read buffer
  * the scene footprint while it is measured
  * edge, component, reference-rank and weld buffers

  The ZIP entry count is checked before decoding entries. Each XML event
  gets a bounded input window, with room for its markup delimiters and the
  exact token ceiling applied to the parsed payload. Reservations include
  headroom for buffer growth and are released when the work finishes.
  Process RSS also includes allocator overhead, the ZIP codec, XML parser
  state and any input retained by the caller. In the global step, the memory ceiling becomes
  `TopologyNotEvaluated(memory_limit)`. Everywhere else it is
  `Interrupted(MemoryLimit)`.
* **Time and cancellation**: the reader checks the deadline and the cancel flag
  between phases, around every sort, and every 1024 XML events, triangles or
  vertices. The interval between checks is a small fixed amount of work.
* **Parts and parsing**: each part is inflated at most twice (an index pass and
  a geometry pass). A document with millions of empty elements keeps only as
  many as the reference's own limits can reach, so it still fails exactly
  where the reference fails.
* **Threads**: one thread per operation. Parallelism comes from running
  independent operations.

## In PrintStash

`backend/rust` depends on this crate under its `python` feature and exposes
two functions. The first is `printstash_native.canonical_3mf(source, destination,
source_format, *, max_faces, max_xml_bytes, max_memory_bytes,
max_output_bytes, timeout_ns)`. It runs with the GIL released inside the
supervised conversion worker (`app/modules/media/canonical_3mf_worker.py`).
`source_format` is `"stl"` or `"3mf"`. The destination must not exist, and is
removed again on failure. A refusal raises `Canonical3mfError(class, code)`
with the codes of [Errors](#errors) (plus `invalid_stl` and `output_limit`).
The module exports `CANONICAL_3MF_ABI`, which the Python adapter checks.

The second is `printstash_native.convert_project(source, destination,
direction, *, max_memory_bytes, max_output_bytes, timeout_ns)`, run by
`app/modules/media/project_conversion_worker.py`, where `direction` is
`"orca_to_bambu"` or `"bambu_to_orca"`. The application chooses it from the
slicer that saved the project. A refusal raises
`ProjectConversionError(class, code)`: the reader's codes, `invalid_archive`,
`output_limit`, `invalid_project_profile`, or, with the class
`unsupported_project`, `sliced_project`, `signed_project` and
`unsupported_project_setting`. Its contract is `PROJECT_CONVERSION_ABI`.

## Scene contract for consumers replacing lib3mf

A scene describes the entire printable build. Build items with omitted
`printable`, `printable="1"` or `printable="true"` contribute placements.
Callers that need a selected plate must supply that policy separately.
The output contains geometry only. It carries no material, texture, slicer
metadata or normals.
The reader checks the structure of object-level property defaults and rejects
objects of type `other` reached from the printable build.

| Concern | Consumer contract |
| --- | --- |
| Identity | Use `(part, object id)` from `Resource::key()` as the source identity within a package. Parts are canonical ZIP entry names without a leading slash. Compare identifiers across readers only after mapping their name and id conventions. Two parts may use the same object id. |
| Order | Resources are sorted lexicographically by the text `part#id`. A resource index is local to the scene and resolves through the same resource table for all arrays. Instances are emitted in build order, walking each assembly's components in document order. Repeated placements remain separate. Vertex and triangle rows keep source order, including unreferenced vertices and duplicate faces. |
| Units and placement | Coordinates are float64 millimetres, parsed directly from XML and scaled by the resource's part. A transform has three rows of `[linear | translation]` with an implicit bottom row `[0, 0, 0, 1]`. Translation is scaled by the declaring part before composing parent × child. For row-oriented NumPy points, apply `points @ transform[:, :3].T + transform[:, 3]`. A consumer materializing oriented world-space triangles reverses winding for a negative linear determinant. The resource's own triangle indices retain their original winding. |
| Arrays | Slices borrowed from the scene are read-only. Indices are local uint32 triplets, so consumers that expand meshes must use an index type wide enough for their global offsets. Add the affine's bottom row only where a consumer requires 4×4 matrices. Preserve float64 through world placement and centering. |
| Normals and rendering | Prepare normals from the placed geometry using the consumer's existing weld and crease rules. lib3mf's float32 rounding on local positions and transform fields can change flat normals, weld groups and shading even with identical ordered indices. Bitwise normal or pixel parity with lib3mf is a separate compatibility decision. |
| Errors and limits | Pass the remaining caller budget to each operation. Unsupported required namespaces, invalid inputs, exhausted budgets and cancellation have distinct outcomes. Keep those classifications when adapting errors. A failed operation yields no partial scene. |

Validate a replacement on identical package bytes against an independent
float64 reference. First compare keyed resources, their local index buffers
and ordered placements. If an adapter changes indexing or order, align
instances and oriented facets with a bijection that preserves multiplicity,
then compare placed corners, local dimensions and degeneracy. Check bounds
and volume independently. For a renderer, compare the centered positions,
weld partitions and aligned corner normals before pixels. Benchmark reading,
adapter conversion, render-position preparation, normal preparation and
rendering as separate stages.

## Canonical 3MF packages

`write_scene(&scene, coordinates, output: impl Write, budget, &control)`
writes the smallest Core package that describes a scene's placed geometry:
one model part in millimetres, one object per unique mesh with the type its
source declared, and one build item per placement with its composed
transform (omitted when it is the identity). Nothing else survives: no slicer
settings, thumbnails, materials, metadata or unreferenced parts. Every part
is Deflate-compressed at level 6 (`COMPRESSION_LEVEL`), with fixed
timestamps, so the same scene always produces the same bytes. Numbers are
spelled in their shortest exact form, plain or exponent, whichever is
shorter; `Coordinates::Float32` spells binary STL coordinates as the
shortest decimal a float32 reader parses back to the same value.

`normalize_3mf(source, output, budget, &control)` reads a 3MF with
`read_scene` and writes its canonical package. Normalizing is idempotent:
a canonical package normalizes to the same bytes. The model XML is bounded by
the budget's XML ceiling, so the package reads back under the same budget.

```sh
printstash-3mf normalize-3mf project.3mf > canonical.3mf
```

## Export STL to 3MF

`export_stl(source: &[u8], output: impl Write, budget, &control)` accepts
binary STL and single-solid ASCII STL. Both carry unitless coordinates, so the
export interprets XYZ as millimetres. It writes one indexed Core mesh as a
canonical package (above), preserving the order and winding of facets.
Coincident vertices share an index (positive and negative zero are one
position). A facet with coincident corners encloses no area and is left out;
an STL with no other facet is refused. Closed, consistently wound meshes with
positive volume are emitted as `model`; other meshes are emitted as
`surface`. STL normals and binary per-facet attributes are ignored. The
resulting ZIP can be larger than a small STL because the package also
includes its model relationship and content types; 3DBenchy's 11.3 MB binary
STL becomes 2.2 MB.

```sh
printstash-3mf stl-to-3mf input.stl > output.3mf
```

The CLI reports errors on stderr and exits nonzero. The Rust API accepts a
streaming output sink, and an error can leave partial bytes there. Publish
the output only after success, and use a temporary file if it will replace
an existing file. The caller owns the memory of both the borrowed input and
the sink. The operation charges its mesh and index allocations and polls the
same control used by the reader.

## Convert an OrcaSlicer or Bambu Studio project

```sh
printstash-3mf orca-to-bambu orca-project.3mf > bambu-project.3mf
printstash-3mf bambu-to-orca bambu-project.3mf > orca-project.3mf
```

The Rust entry point is `convert_project(source, output, direction, &control)`.
It retains geometry, placements, plate metadata, embedded profiles and
settings other than the audited representations. For Orca → Bambu, it
converts the skin and skeleton infill widths from percentage of nozzle
diameter to millimetres. It also resolves automatic top and bottom paint
penetration to the corresponding shell layer counts. These settings become
absolute values in Bambu Studio. Orca accepts Bambu's absolute values.
The enabled vertical-shell rule is translated between Bambu's `enabled`
and Orca's `ensure_all`. Other fields are copied as saved.

The converter refuses ambiguous percentages on mixed nozzle diameters,
unrepresentable zero layer counts and relevant object overrides. It also
refuses missing or invalid project settings, projects containing G-code
and conventional OPC signature parts. Other settings are carried through as
saved. Which of those settings the destination applies depends on its version
and printer profile. The verified pair is OrcaSlicer 2.5.3 and Bambu Studio
02.09.02.62. A newer Bambu producer version may require Orca's
`--allow-newer-file` when importing from the CLI. Broader profile and printer
compatibility still requires tests with both slicers.

## Build and test

From this directory, with the image's toolchain (`rust:1.91` in
`backend/Dockerfile`):

```sh
cargo fmt --check
cargo clippy --locked --all-targets -- -D warnings
cargo test --locked                         # unit, contract, reader, scene, writer
cargo test --release -- --ignored           # 1M- and 2M-face scenes
```

CI runs the first three in the `Native kernels` job. The application's tests
build `printstash_native` from `backend/rust` themselves
(`backend/tests/fixtures/native_extension.py`) for the canonical 3MF route, worker and
end-to-end download.

## Known differences from the reference

* OPC packages with a content-types manifest must declare the relationship
  and model content types. The model part may have a custom filename
  extension. The manifest's `Override` wins over its extension `Default`,
  and duplicate declarations are rejected. Historical slicer archives
  without a manifest retain the conventional `.model` compatibility path.
* XML declarations that specify an encoding must specify UTF-8. This
  restriction applies to the model and the OPC XML parts read by the crate.
* OPC part names compare without regard to ASCII case. The scene exposes
  the spelling stored in the ZIP and rejects case-only collisions.
* Root relationship IDs must be unique XML NCNames. The model root
  accepts `xml:lang` and refuses undeclared attributes in the XML namespace.
* Triangle vertex indices must be distinct as well as in range.
* A placed coordinate whose 1e-8 mm weld key overflows i64 (|x| > 9.2·10¹⁰ mm)
  gives `TopologyNotEvaluated(numeric_range)`. In the same case, numpy's
  out-of-range cast in the reference merges unrelated vertices.
* Sums use Neumaier compensation per triangle. The reference sums
  4096-face batches with `math.fsum`. Results agree within the pilot
  tolerance (1e-7 absolute or relative).
* A memory ceiling hit in per-resource volume evidence is an
  interruption. The reference converts any exception there into
  `measurement_failed`.
