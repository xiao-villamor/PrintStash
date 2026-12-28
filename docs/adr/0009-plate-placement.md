# Trust a plate only when the slicer's own rule holds

A 3MF project says which objects are on each plate. It does not store the plates' positions, so [three_mf_plates](../../backend/app/modules/media/three_mf_plates.py) calculates each rectangle and checks it against the build before the viewer uses it to show one plate.

That check compared the origin of each object with its rectangle. Bambu Studio, OrcaSlicer and Creality Print go by extent: an object is on a plate when its bounding box overlaps the bed. The two disagree when an object stands away from its own origin or hangs over the edge, so valid projects were refused.

An origin within half the gap around its plate still settles the object, because that needs no geometry and holds for almost every project. When an origin is elsewhere, [three_mf_footprints](../../backend/app/modules/media/three_mf_footprints.py) reads the vertices of that object and the slicer's rule decides.

## Creality Print has two grids

Plates stand a bed plus a fifth of it apart. Creality Print takes that bed from the box around everything it draws, and after a change of plate the box includes the 3D model of the printer's build plate. A SPARKX i7 has a 260 mm bed and a 267 × 301 mm plate model, so its plates end up 318 × 358.8 mm apart instead of 312 × 312. The same printer produces both grids, and the project does not record which one it used. Current OrcaSlicer and Bambu Studio measure the printable area alone.

[three_mf_plate_strides](../../backend/app/modules/media/three_mf_plate_strides.py) keeps the size of each plate model that outgrows its bed, read from the profiles of Creality Print 6.3.1 and 7.3.4, and offers both grids for the printer the project names. The K2 changed models between those versions, so it has both. The grid must still put every object on its plate. When both do, the one that leaves more objects wholly on their plates wins, because the viewer drops whatever lies outside the rectangle. That comparison needs every footprint, so these projects are measured in full. A printer missing from the table gets only its bed's own grid, and its plates stay unverified when that grid does not hold.

We did not solve for the distance from the objects themselves. Several distances usually fit, and choosing one would invent a rectangle the slicer never used.

## What we did not do

- Widen the tolerance around a plate. It would accept objects that belong to the next plate and still refuse an origin that is far away.
- Measure every object of every project. Reading all vertices for each project would turn a job that reads slicer metadata into one that reads whole meshes. The cost is that an object whose origin is on its plate but whose geometry is on another one is still accepted. A slicer would not list it that way.

## Plates that cannot be placed

The names and previews come from the slicer and do not depend on the rectangles. Such plates are therefore a ready result without regions, with the reason beside them, and not a failure. The interface shows them as unverified and offers no single-plate view. An object that cannot be measured within the reader's limits counts as unplaced, never as elsewhere.

## Failures that a retry cannot change

The bytes of an Artifact are checked against their hash before they are read. A malformed plate list or project profile therefore fails the same way every time, and no retry is offered. `final_failures` in [kinds](../../backend/app/modules/derivatives/kinds.py) names those reasons. Limits that depend on the server's memory settings keep their retry, since an administrator can raise them. A new recipe version reads every file again.
