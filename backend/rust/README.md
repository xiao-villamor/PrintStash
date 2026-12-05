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

The STL C ABI takes validated, disjoint typed buffers from its caller. The ASCII reader also takes ownership of an already-open file descriptor. The ZIP entry point is for synthetic fixtures, assigns its own output names and expects a caller-owned empty scratch directory. The caller owns cleanup of that directory.

From `backend/rust`:

```sh
cargo test --locked
cargo build --locked --release --features python
python3 tests/smoke_python.py target/release/libprintstash_native.so
```
