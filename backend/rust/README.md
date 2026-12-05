# PrintStash native prototypes

This crate builds the experimental STL kernels and a PyO3 ZIP fixture reader. It is built independently of the server and container images.

| Entry point | Operation |
| --- | --- |
| `stl_ascii_*` | Bounded streaming facet decoder for ASCII STL |
| `stl_weld`, `stl_group_corners`, `stl_edge_roots` | Stable vertex welding, corner grouping and indexed topology |
| `stl_face_frame` | Face normals and corner-angle cosines with float64 intermediates |
| `stl_cover_spans`, `stl_cover_depth` | Batched depth resolution for full STL covers |
| `stl_cover_visibility` | Fused spans and visibility before final shading |
| `stl_depth_boxes` | Depth-only kernel for streaming STL covers |
| `printstash_native.visit_zip_fixture` | PyO3 call that verifies a bounded DEFLATE fixture, optionally staging its output |
| `printstash_native.verify_zip_selection` | PyO3 pilot for a validated DEFLATE selection with CRC, SHA-256 and cancellation |
| `indexed_binary_stl` | Direct binary STL decoding to first-representative vertices and ordered corners |
| `printstash_native.AsciiStlReader` | PyO3 ASCII STL reader over an owned descriptor; same grammar, limits and deadline as the Python reader |
| `printstash_native.floor_grid_candidates` | Per-pixel studio floor-grid pass; `hypot`/`pow` stay in NumPy on the compact candidates |
| `printstash_native.cover_depth_normals` | One cover depth call, then hits ordered by pixel with interpolated unit normals |
| `printstash_native.cover_depth_shade`, `preview_shade` | The same, shaded with the studio preview shader into the frame |

`app/modules/media/native_render.py` adapts the render kernels to the
`printstash_core` callbacks; the image installs this module as
`printstash_native.abi3.so` (CPython 3.11+). Covers stay byte-identical: the floor grid
evaluates its per-axis vectors with the reference NumPy expressions, and native
shading is used only after a load-time comparison with NumPy on the running
CPU (OpenBLAS `@` and `pow` vary by CPU); otherwise NumPy shades.

The STL C ABI takes validated, disjoint typed buffers from its caller. The ASCII reader also takes ownership of an already-open file descriptor. The ZIP entry point is for synthetic fixtures, assigns its own output names and expects a caller-owned empty scratch directory. The caller owns cleanup of that directory.

From `backend/rust`:

```sh
cargo test --locked
cargo build --locked --release --features python
python3 tests/smoke_python.py target/release/libprintstash_native.so
# NumPy, Pillow, trimesh and printstash_core (the backend environment):
(cd .. && python rust/tests/render_parity.py rust/target/release/libprintstash_native.so)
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
STL inputs, use `cargo run --locked --release --example compare_indexed_stl --
<binary-stl> ...`. Each CSV row reports the input ordinal, elapsed nanoseconds
for materializing then welding, elapsed nanoseconds for direct indexing,
source corner count, unique position count and exact corner override count.
The comparison checks the welded vertices, index order and reconstructed
source positions bit for bit.
