"""Shared arrange helpers for the external-library (NAS mirroring) suite.

Every file in this folder needs the same three things: the feature flag on (it
is off by default, and a scan silently does nothing while it is), a file on a
fake NAS folder whose bytes hash distinctly from every other test's, and a way
to read the index rows back. Duplicating those in each file is how a suite ends
up with six subtly different "drop a g-code" helpers, so they live here.

`gcode_bytes` takes a marker for a reason: ingestion deduplicates by sha256, so
two tests that both drop the unmodified fixture end up sharing one Model, and an
assertion about "the model this test created" silently reads the other test's
row. A distinct marker means a distinct hash means a distinct Model.
"""

from __future__ import annotations

import uuid
from pathlib import Path

from sqlmodel import Session, select

from app.core.config import _overlay
from app.db.models import File
from app.db.scopes import live
from app.modules.administration import runtime_config
from tests.paths import FIXTURES_DIR

FIXTURE_GCODE = FIXTURES_DIR / "sample.gcode"

# A small but valid ASCII-STL cube: a real mesh trimesh can parse and
# thumbnail, so a scan that indexes it exercises the mesh strategy rather
# than a stub that would never reach it.
CUBE_STL = b"""solid cube
facet normal 0 0 -1
outer loop
vertex 0 0 0
vertex 1 1 0
vertex 1 0 0
endloop
endfacet
facet normal 0 0 -1
outer loop
vertex 0 0 0
vertex 0 1 0
vertex 1 1 0
endloop
endfacet
facet normal 0 0 1
outer loop
vertex 0 0 1
vertex 1 0 1
vertex 1 1 1
endloop
endfacet
facet normal 0 0 1
outer loop
vertex 0 0 1
vertex 1 1 1
vertex 0 1 1
endloop
endfacet
facet normal 0 -1 0
outer loop
vertex 0 0 0
vertex 1 0 0
vertex 1 0 1
endloop
endfacet
facet normal 0 -1 0
outer loop
vertex 0 0 0
vertex 1 0 1
vertex 0 0 1
endloop
endfacet
facet normal 1 0 0
outer loop
vertex 1 0 0
vertex 1 1 0
vertex 1 1 1
endloop
endfacet
facet normal 1 0 0
outer loop
vertex 1 0 0
vertex 1 1 1
vertex 1 0 1
endloop
endfacet
facet normal 0 1 0
outer loop
vertex 1 1 0
vertex 0 1 0
vertex 0 1 1
endloop
endfacet
facet normal 0 1 0
outer loop
vertex 1 1 0
vertex 0 1 1
vertex 1 1 1
endloop
endfacet
facet normal -1 0 0
outer loop
vertex 0 1 0
vertex 0 0 0
vertex 0 0 1
endloop
endfacet
facet normal -1 0 0
outer loop
vertex 0 1 0
vertex 0 0 1
vertex 0 1 1
endloop
endfacet
endsolid cube
"""


def enable_feature(session: Session) -> None:
    runtime_config.set_external_libraries_enabled(session, True)


def gcode_bytes(marker: str = "") -> bytes:
    """Fixture g-code plus a unique trailer so each marker hashes distinctly
    (a distinct sha256 → a distinct deduplicated Model)."""
    base = FIXTURE_GCODE.read_bytes()
    return base + f"\n; unique-marker {marker}\nG1 X0 Y0\n".encode() if marker else base


def drop_gcode(dest_dir: Path, name: str, marker: str | None = None) -> Path:
    dest_dir.mkdir(parents=True, exist_ok=True)
    target = dest_dir / name
    target.write_bytes(gcode_bytes(marker or ""))
    return target


def drop_stl(dest_dir: Path, name: str) -> Path:
    dest_dir.mkdir(parents=True, exist_ok=True)
    target = dest_dir / name
    target.write_bytes(CUBE_STL)
    return target


def stage(name: str, data: bytes) -> Path:
    staged = Path(_overlay["staging_dir"]) / "_incoming" / f"{uuid.uuid4().hex}-{name}"
    staged.write_bytes(data)
    return staged


def external_files(session: Session, *, live_only: bool = True) -> list[File]:
    stmt = select(File).where(File.is_external == True)  # noqa: E712
    if live_only:
        stmt = stmt.where(live(File))
    session.expire_all()
    return list(session.exec(stmt).all())


def tree_snapshot(root: Path) -> dict[str, tuple[int, int, int]]:
    """Every entry under *root* (and *root* itself) by name, inode, size and mtime.

    Two equal snapshots prove that nothing in the tree was created, removed,
    replaced or modified, which holds whether or not the process could have
    written (a test running as root ignores a 0555 mode).
    """
    entries = {".": root.lstat()}
    for path in root.rglob("*"):
        entries[path.relative_to(root).as_posix()] = path.lstat()
    return {
        name: (info.st_ino, info.st_size, info.st_mtime_ns)
        for name, info in entries.items()
    }


def make_read_only(root: Path) -> None:
    """Drop every write bit under *root*, the way a ``:ro`` share presents."""
    for path in sorted(root.rglob("*"), reverse=True):
        path.chmod(0o555 if path.is_dir() else 0o444)
    root.chmod(0o555)


def make_writable(root: Path) -> None:
    """Undo :func:`make_read_only` so the test's tmp tree can be cleaned."""
    root.chmod(0o755)
    for path in root.rglob("*"):
        path.chmod(0o755 if path.is_dir() else 0o644)


LONG_FOLDERS = (
    "Loot Studios - 2023 - 03 March - Dragon Hunters of the Shattered Isles "
    "(Complete Release, Supported and Unsupported, Bases Included) [Remastered]",
    "Heroes and Champions of the Drowned Kingdom - Wave Two - Sculpted at "
    "32mm and 75mm Heroic Scale with Optional Weapon Swaps and Magnetised Arms",
    "Seraphine the Tidecaller on Coral Throne - Hero Bust Variant with "
    "Alternate Head, Two Hand Options, Separated Cloak and Detailed Base Insert",
    "Presupported for Resin Printers - Lychee and Chitubox Profiles - Tested "
    "on Saturn 3 Ultra, Mars 4 and Photon Mono M7 Pro at 0.05mm Layers v1.2",
    "Final Export - Cloak Fragments, Weapon Hilts, Coral Throne Pieces and "
    "Decorative Shell Ornaments Split for Printing Without Support Collisions",
)
# The longest stem a 255-byte file name leaves room for beside ".gcode".
LONG_STEM = "Seraphine Tidecaller Cloak " + "Fragment " * 23 + "Left Upper"


def deep_tree(nas: Path) -> Path:
    """A Loot Studios-shaped tree past every old column limit (#633)."""
    leaf = nas.joinpath(*LONG_FOLDERS)
    drop_gcode(leaf, f"{LONG_STEM}.gcode", marker="deep-a")
    drop_gcode(leaf, "cloak.gcode", marker="deep-b")
    drop_gcode(nas / LONG_FOLDERS[0], "cover.gcode", marker="deep-c")
    return leaf
