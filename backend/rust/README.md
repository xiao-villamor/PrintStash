# PrintStash native kernels

This crate builds `printstash_native`, the optional CPU kernels the image
installs as `printstash_native.abi3.so` (CPython 3.11+), and keeps the STL and ZIP
prototypes separate from the application.

| Feature | Contents |
| --- | --- |
| default | The ASCII STL and OBJ preview readers, facet measurement topology, canonical geometry keys, cover spans and depth, ordered normals, the floor grid, the preview shader, the closest-surface index and the viewer mesh encoder |
| `python` | The PyO3 module over the default kernels; the image builds `--features python` |
| `prototypes` | The C entry points `stl_weld`, `stl_group_corners`, `stl_edge_roots`, `stl_face_frame`, `stl_cover_visibility` and `stl_depth_boxes`, `indexed_binary_stl`, and the PyO3 ZIP pilots `visit_zip_fixture` and `verify_zip_selection` |

| Python entry point | Operation |
| --- | --- |
| `MeshWindows` | Keep a split 3MF tag across reads. Admission receives counts for mesh-only windows and original bytes otherwise. Scene and plate readers request only markup, including declarations and unknown tags. |
| `DeflatedMeshWindows` | Inflate bounded blocks from a ZIP member opened by Python. Check size, CRC and end of stream before yielding the final window. |
| `AsciiStlReader` | ASCII STL reader over an owned descriptor; same grammar, limits and deadline as the Python reader |
| `read_obj_preview`, `ObjPreview` | OBJ preview positions and triangle indices with the Python reader's grammar, limits and deadline, or a code to decline to that reader |
| `measure_arrays` | Measure referenced STL and OBJ positions, check original closure, weld only open seams and return extents with a signed integral or a topology verdict |
| `translated_scene` | Measure an admitted translation-only build in one call using referenced source extrema and signed resource volumes |
| `indexed_volume` | Check the original indexed surface and integrate closed components without exporting edge or component arrays |
| `canonical_geometry` | Physical and normalized geometry keys, the exact indexed sample and the D2 seed for a normalized fingerprint mesh |
| `matte_depth` | Front-face count and nearest pixel fragments for the six orthographic fingerprint views |
| `face_frame` | Studio unit normals and angle cosines for a bounded batch of float32 triangles, with float64 intermediate arithmetic |
| `crease_normals` | Angle-weighted studio corner normals and the original corner groups that require the portable crease filter |
| `weld_ids` | Sorted studio position IDs with float32 ties-to-even rounding on the render grid |
| `SurfaceIndex` | Stable median splits and bounded closest-point queries over a snapshot of the cleaned triangles |
| `floor_grid_candidates` | Per-pixel studio floor-grid pass; `hypot`/`pow` stay in NumPy on the compact candidates |
| `rotate_points`, `rotate_vertices` | Translate and rotate float64 STL positions, and check the float32 studio product against the host BLAS |
| `widen_mesh` | Write a lib3mf mesh's float32 positions, scaled by the package unit, and its uint32 indices into the 3MF scene's float64 and int64 arrays, refusing a coordinate beyond single precision's reach |
| `decode_binary_into` | Decode a bounded chunk directly into the final float64 facet buffer after validating the output layout |
| `BinaryStlScan` | Validate complete binary STL chunks and retain the ordered float64 coordinate hash, count and bounds before rotation |
| `StreamingDepth` | Project streamed STL chunks into one bounded depth buffer and charge each chunk to the shared candidate budget |
| `StudioView` | Rotate the prepared vertices once and keep the depth and colour buffers across face chunks. Equal depths keep the first fragment. |
| `finish_studio_2x` | Reduce a 2× RGBA frame with premultiplied Lanczos filtering, restore straight alpha and apply the shared vignette |
| `cover_spans` | Candidate spans of a face block inside its clipped bounds |
| `cover_depth_normals` | One cover depth call, then hits ordered by pixel with interpolated unit normals |
| `cover_depth_shade`, `preview_shade` | The same, shaded with the studio preview shader into the frame |
| `mesh_bounds`, `arranged_3mf` | The bounds of one STL or 3MF, and several of them written as one 3MF of named objects with a build item per copy. `ARRANGED_3MF_ABI` gates both |
| `encode_viewer_mesh` | Weld, order and quantize float32 triangles into the compact mesh the browser viewer decodes; `src/viewer_mesh.rs` documents the format and `VIEWER_MESH_ABI` gates it |

`app/modules/media/native_render.py`, `native_camera.py`, `native_stl.py`,
`native_obj.py` and `native_proximity.py` adapt the kernels to
the `printstash_core` callbacks and load them only when the module's `ABI`
matches. Covers stay byte-identical: the floor grid evaluates its per-axis
vectors with the reference NumPy expressions, and native shading is used only
after a load-time comparison with NumPy on the running CPU (OpenBLAS `@` and
`pow` vary by CPU); otherwise NumPy shades.

Build for the baseline target. The x86-64 filter checks AVX2, then SSE4.1
at runtime and otherwise runs the same integer filter on the baseline CPU.
Rotation checks FMA independently. On x86-64 without FMA the product rounds
before the addition, as it does in older BLAS kernels. A worker compares
both precisions with its installed BLAS before enabling the studio camera.
If either check fails, the block renderer uses NumPy for rotation. The
streamed camera only needs the float64 check.

The STL reader keeps grammar selection, record counts, deadlines, EOF and
source identity checks. A full binary read preallocates from the same
descriptor's validated header and writes only to private, disjoint slices
until EOF. On binary streaming reads the camera borrows the
immutable records, updates scan evidence and projects the same decoded
chunk in place. If a partial tile is required the depth field is handed off
before the portable renderer processes the declined chunk. The source
digest is compared across complete passes before any result is published.

The filter is qualified independently against Pillow. A declined camera
can still use it. Other sampling ratios, frames taller than twice their
width, unsupported layouts and older extensions keep the portable image
path. The worker frames streamed and sampled STL thumbnails before WebP
encoding. Explicit PNG requests keep their original raster.

The 3MF window check has its own ABI. The package reader still owns ZIP
limits, CRC checks, chunk boundaries, cancellation and XML interpretation.
The native scan joins a split tag, inspects every opening delimiter and counts every occurrence
of `triangle`, including those in text, for the existing admission limit.

The 3MF mesh widening has its own ABI. It writes each scene array once
with the reference's IEEE double product and checks every coordinate as it
writes it, accepting the reach itself and keeping signed zeros. It needs no
CPU feature. Without a matching module, NumPy builds the same arrays.

The OBJ preview reader reads only `v` and `f` records, as the Python reader
does, and keeps vertex order, face order, the quad split and fan
triangulation. It reads a private duplicate of the caller's descriptor with
positioned reads, so a declined read leaves the source at offset zero for the
Python reader, which then reads the whole source against the same deadline.
It declines line continuations and number tokens outside the plain decimal
alphabet, which covers underscores, `inf` and `nan`. Indices longer than 19
digits go to Python so its configured integer limit also covers leading
zeros. Both readers check the deadline on every line. Arrays grow in fixed blocks
and move into exactly sized NumPy arrays one block at a time. The caller
keeps the source snapshot, forward-reference and empty-array checks. The
adapter checks `OBJ_PREVIEW_ABI`; an older module keeps the Python reader.

Independent STL corners keep the first source coordinate in each weld.
The visual loader validates the complete read and retains the source snapshot
check. Only consumers of scan evidence compute the coordinate digest. The
measurement kernel computes dimensions on all original corners before the
weld. An indexed array with unused slots keeps referenced-only dimensions.

For a translation-only 3MF build, source extrema and raw signed volume
are computed once per referenced mesh. Every placement contributes in
build order. A nonidentity linear transform, even by one bit, keeps the
general affine path. Zero or overflowing source integrals retain the
existing power-of-two range recovery.

The volume kernels keep the first face of each shell as the local origin.
For compatibility with the source recipe, Rust reduces contiguous groups of
4096 terms in NumPy's float64 pairwise order, divides each subtotal by six,
then uses `fsum` for the final rounded result. An open 3MF resource still
requires whole-scene evaluation. Neither source buffers nor winding are
repaired in place. Older extensions and unsupported layouts keep the
portable implementation. The prototype C entry points stay behind
`prototypes`.

The fingerprint adapter supplies the recipe version and formatted physical
scale. Rust sorts the quantized cells with original indices as tie breakers
and streams their little-endian bytes through SHA-256 in small blocks.
The same byte ordering selects the frame for sampling. Only its permutation
of the original faces and the axis signs are needed to recover the exact
positions in Python. Older extensions use the portable recipe.

The six matte views reuse the cover rasterizer's scanlines and barycentric
test. Rust resolves depth in input order within each face chunk. Python
checks the shared depth buffer before computing corner normals and applying
the original lighting to surviving faces. The front-face count includes
subpixel triangles so that an empty view keeps its original silhouette rule.

Studio smoothing links the corners at each welded position in source order.
The adapter checks that NumPy adds masked float32 weights in that order.
Large groups and dot products near a crease or coplanarity threshold go back
to NumPy as complete groups, retaining its rounding and bounded tile policy.

Similarity verification uses the native index when it is available and the
running NumPy build sums three-component products in the same order. Otherwise
it uses the NumPy index. Both must visit equal-distance leaves in the same
order and charge the initial search against the triangle budget. A different
nearest point can change every subsequent alignment iteration.

The cloud index uses the same hierarchy for the 512 stored point samples.
Its distance reduction follows SciPy. The adapter checks compatibility on
the running system and sends batches with tied nearest points back to
SciPy so that the next alignment step uses the same point. A query holds
at most 49 sets of 128 probes and uses one thread.

The kernels validate the buffers they are given. A buffer that does not
describe its frame or faces raises `ValueError`, and any panic becomes a
`RuntimeError`, so a failure reaches the Job as an ordinary exception. The
ASCII reader takes ownership of an already-open file descriptor.

CI (`Native kernels` in `.github/workflows/ci.yml`) runs these with the
toolchain of the image's `native-builder` stage. From `backend/rust`:

```sh
cargo fmt --check
cargo clippy --locked --all-targets --features python,prototypes -- -D warnings
cargo test --locked --features prototypes
cargo build --locked --release --features python,prototypes --lib
python3 tests/smoke_python.py target/release/libprintstash_native.so
cargo build --locked --release --features python --lib
# NumPy, Pillow, trimesh and printstash_core (the backend environment):
(cd .. && uv run python rust/tests/render_parity.py rust/target/release/libprintstash_native.so)
```

## ZIP selection measurements

Use [the campaign template](psbench-zip.example.toml) with the private psbench
checkout. Pin the corpus and the runtime images with `psbench lock`. Smoke
each image on a separate fixture before running the corpus once per variant.
The first comparison isolates the shared ZIP reader. The second compares that
reader with the same reader plus SHA-256 during staging. Both campaigns use
strict outcome validation. Retained baselines may be referenced by report path
when their corpus and image match.

Use the time from the Prepare click to the last ready thumbnail from
`psbench analyze --debug-extras` on each accepted report run. Record incomplete
or failed thumbnails, host load, and the locked image revision with the
timing. Keep diagnostic timings and private corpus data in the benchmark data
directory. Install and start the unified image for UI timing.

Before comparing direct indexed STL loading, establish the reference with the
same accumulated native kernels. Check the original facet order and winding,
the exact first coordinate representative of each weld key, and the inverse
mapping. Cover rendering still needs the original positions when distinct
coordinates share a measurement weld key. Compare encoded WebP, decoded
pixels, and metadata before drawing conclusions from time or memory.

`verify_zip_selection` is a read-only PyO3 pilot for a selection already
checked by Python's archive policy and local-header validation. It verifies
DEFLATE member identities, CRCs, byte limits and SHA-256, with a Python
cancellation checkpoint before each read. The server still owns scratch
windows and Artifact publication.

To compare direct indexed decoding with the existing weld on exact binary
STL inputs, use `cargo run --locked --release --features prototypes --example compare_indexed_stl --
<binary-stl> ...`. Each CSV row reports the input ordinal, elapsed nanoseconds
for materializing then welding, elapsed nanoseconds for direct indexing,
source corner count, unique position count and exact corner override count.
The comparison checks the welded vertices, index order and reconstructed
source positions bit for bit.
