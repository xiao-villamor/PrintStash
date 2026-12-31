"""Compute and publish derivatives for one Artifact.

A producer reads the Artifact's bytes once, derives only the kinds that are
still needed, and publishes each output with its row in one transaction per
kind. Outputs stay with their owners: geometry and slicer facts in
``metadata`` (plus material requirements and detected profiles), thumbnails as
immutable objects behind ``File.thumbnail_path``, toolpaths as a stored blob
referenced by the derivative row.

Where a rule lives:

- ``runs``: claiming what an Artifact still needs, failing it, telling viewers.
- ``covers``: publishing a cover image, and the ones a file brings with it.
- ``facts``: writing measured or sliced facts into the Artifact's metadata.
- ``mesh`` runs one load of a mesh; ``mesh_outputs`` publishes what it yields.
- ``gcode``, ``projects``, ``toolpath`` and ``native_files``: one source each.
"""

from .gcode import derive_gcode
from .mesh import derive_mesh
from .native_files import (
    derive_canonical_3mf,
    derive_project_conversion,
    derive_viewer_mesh,
    derive_viewer_stl,
)
from .projects import derive_plates, derive_project_profile
from .runs import ArtifactGone, Outcome
from .toolpath import derive_toolpath

__all__ = [
    "ArtifactGone",
    "Outcome",
    "derive_canonical_3mf",
    "derive_gcode",
    "derive_mesh",
    "derive_plates",
    "derive_project_conversion",
    "derive_project_profile",
    "derive_toolpath",
    "derive_viewer_mesh",
    "derive_viewer_stl",
]
