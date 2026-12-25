# Trust a plate only when the slicer's own rule holds

A 3MF project says which objects are on each plate. It does not store the plates' positions, so [three_mf_plates](../../backend/app/modules/media/three_mf_plates.py) calculates each rectangle and checks it against the build before the viewer uses it to show one plate.

That check compared the origin of each object with its rectangle. Bambu Studio, OrcaSlicer and Creality Print go by extent: an object is on a plate when its bounding box overlaps the bed. The two disagree when an object stands away from its own origin or hangs over the edge, so valid projects were refused.

An origin within half the gap around its plate still settles the object, because that needs no geometry and holds for almost every project. When an origin is elsewhere, [three_mf_footprints](../../backend/app/modules/media/three_mf_footprints.py) reads the vertices of that object and the slicer's rule decides.

## What we did not do

- Widen the tolerance around a plate. It would accept objects that belong to the next plate and still refuse an origin that is far away.
- Measure every object. Reading all vertices for each project would turn a job that reads slicer metadata into one that reads whole meshes. The cost is that an object whose origin is on its plate but whose geometry is on another one is still accepted. A slicer would not list it that way.

## Plates that cannot be placed

The names and previews come from the slicer and do not depend on the rectangles. Such plates are therefore a ready result without regions, with the reason beside them, and not a failure. The interface shows them as unverified and offers no single-plate view. An object that cannot be measured within the reader's limits counts as unplaced, never as elsewhere.

## Failures that a retry cannot change

The bytes of an Artifact are checked against their hash before they are read. A malformed plate list or project profile therefore fails the same way every time, and no retry is offered. `final_failures` in [kinds](../../backend/app/modules/derivatives/kinds.py) names those reasons. Limits that depend on the server's memory settings keep their retry, since an administrator can raise them. A new recipe version reads every file again.
