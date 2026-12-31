# Measure geometry changes in the browser

Compare measures how far each part of one Design Version stands from the same
part of another. The browser does the measuring, on the meshes its 3D preview
already reads. The server stores nothing new and the page stays responsive.

## Pair parts, never guess

A version may hold several meshes. [Pairing](../../frontend/src/components/model-detail/design-versions/geometry-pairing.ts)
matches parts by file name after removing the version marks that people add,
so `bracket_v2.stl` and `bracket v3.3mf` are one part. A single leftover on
each side then pairs as a renamed part. Everything else stays unpaired and says
so. Upload order never pairs two parts. A part with the same bytes or the same
whole-file fingerprint on both sides is reported as identical without
measuring.

[Mesh reads](../../frontend/src/lib/use-mesh-source.ts) use the compact mesh
first and fall back to the STL that every mesh Artifact serves. Compact bytes
that do not decode are the server's mistake. They never mark the file as
unreadable. A mesh derived while the STL is on screen is used on the next
visit, so the view does not reload under the reader.

## Two workers, one per direction

The [client](../../frontend/src/lib/geometry-diff-client.ts) measures the
compare mesh against the reference to show where material was added or moved.
It measures the reference against the compare mesh to find what was taken
away. The first direction cannot see a removed fin, which leaves a flat face
on the old surface. Each worker keeps both meshes and builds the index of its
surface once ([protocol](../../frontend/src/lib/geometry-diff-protocol.ts)).
Alignment runs in the forward worker. The backward one measures with the
inverse placement. The [hook](../../frontend/src/lib/use-geometry-diff.ts)
keeps each placement's reading while the pair is open and terminates both
workers when the pair or the page closes, even mid-measurement. The
[engine](../../frontend/src/lib/geometry-diff-engine.ts) is separate from the
worker so tests drive the real protocol in-process.

## Signed distance at every corner

[Refinement](../../frontend/src/lib/mesh-refine.ts) splits every edge longer
than a limit at its midpoint. CAD exports draw flat faces with a few long
triangles, so a change at one end would otherwise colour the whole face. The
split is conforming. The same float32 midpoint is used whichever way round a
triangle names the edge, so the refined mesh has no cracks. The measured
surface itself stays exact. Only the measured mesh gains readings, and a
recursion limit stops the split on degenerate or NaN triangles.

[Deviation](../../frontend/src/lib/mesh-deviation.ts) is signed by the face
normal of the nearest triangle, so positive values are outside and negative
values are inside. Away from a triangle's interior, the nearest point is on a
shared edge or corner. There the offset may run along a face rather than
across it, as for a face buried beside a new rib. The normal then cannot tell
the side, so ray parity decides. The ray is skewed off the axes so it never
runs along the shared diagonal of an axis-aligned face. Readings under a
micron stop the search as zero. Points with no surface within the cap, a
quarter of the part's diagonal, read as the cap with the side found by parity,
so one stray feature cannot make every query search the whole mesh.

## Align only when needed

Design files usually keep their coordinates between versions, so parts are
measured where they stand. A part re-exported around another origin, or turned
to print on another face, reads as changed almost everywhere. Above that share
of changed surface, Compare turns on [alignment](../../frontend/src/lib/mesh-alignment.ts)
and says so. Once a person chooses, the choice stands.

The search is point-to-plane ICP. It starts from the original placement, the
24 quarter-turn orientations about the area centroids, and turns about each
axis in 10° steps. That step divides neither a quarter turn nor the usual tooth
counts, so no start sits halfway between two fits of a symmetric part. The
coarse pass keeps every match. Refinement then drops the worst fifth, so a
feature that really changed does not drag the rest out of place. Among fits
that are equally good, the least turn wins. That keeps the original placement
when it fits. Scale never changes: a part printed at another size is a design
change. A fit within a hundredth of a millimetre reads as exact.

## Read every tolerance once

The tolerances are a short closed list. The workers read all of them in one
pass ([levels](../../frontend/src/lib/deviation-levels.ts)), ordering the
removed-side corners so that each tolerance draws a prefix of one index.
Choosing another tolerance is a lookup. The [colour scale](../../frontend/src/lib/geometry-diff-summary.ts)
is a one-row texture whose transform maps millimetres to the scale. A new
tolerance repaints a few thousand texels and leaves the meshes alone. The
texels are sRGB-encoded bytes that the GPU decodes to linear light.

## Keep the page fast

[Measured meshes](../../frontend/src/lib/measured-mesh.ts) keep their buffers
in private fields. To label its performance track, React's development build
lists every enumerable value of a changed prop, typed arrays element by
element. With a few million readings, each control froze for seconds. Private
fields are not enumerable.

The [viewer](../../frontend/src/components/model-detail/design-versions/geometry-diff-viewer.tsx)
puts both meshes in the reference's frame, so a part that moved shows as
moved. A WebGL context is slow to create and lose. The first viewer stays
mounted through every view and keeps both meshes and every material, changing
only what it draws. The second viewer stays hidden after side by side until
it is needed again. Both share one camera link. The [canvas](../../frontend/src/components/mesh-renderer-canvas.tsx)
falls back to WebGL once when the preferred renderer fails or loses its
device, and it reports the reason. The comparison code and three-mesh-bvh load
only when Compare opens, and they are fetched while the previews load.

The [engine tests](../../frontend/src/lib/__tests__/geometry-diff-client.test.ts),
[alignment tests](../../frontend/src/lib/__tests__/mesh-alignment.test.ts),
[deviation tests](../../frontend/src/lib/__tests__/mesh-deviation.test.ts),
[component tests](../../frontend/src/components/model-detail/design-versions/__tests__/geometry-diff.test.tsx)
and the [end-to-end test](../../frontend/tests/e2e-real/design-versions.spec.ts)
cover these rules.
