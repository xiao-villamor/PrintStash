"""Scans that reconcile a Library source with the catalog that indexes it.

The configured source is the source of truth. Mounted sources may accept
create-only write-back. S3, WebDAV, and SFTP sources are read-only: scans page
through their namespace and materialize only the objects that need indexing or
verification. PrintStash never overwrites or deletes source bytes.

Safety: a scan never mass-deletes on an unmounted or empty root. A source that
cannot be listed completely changes nothing, and removals beyond what
``absence_guard`` allows wait for an administrator's approval.

Where a rule lives:

- ``source_markers``: whether an indexed file still matches its listing.
- ``retirement``: what a complete scan may conclude is gone, for both scans.
- ``folder_homes``: which Collection a source folder files its Models under.
- ``indexing``: giving bytes a Model, and re-reading changed bytes.
- ``mounted_scan``: one claimed pass over a mounted folder (``pinned_tree``
  walks it, ``mounted_changes`` compares it, ``scan_claim`` settles it).
- ``remote_scan``: one bounded slice of a remote listing (``remote_slice``
  bounds it, ``remote_epoch`` remembers what earlier slices observed).
- ``schedule`` and ``jobs``: when a scan is owed, and the Job that runs it.
"""

from app.modules.storage.filesystem import detect_fs_kind

from .jobs import ScanSource, definitions
from .mounted_scan import scan_library
from .purge import purge_library_index
from .remote_scan import scan_remote_library
from .schedule import (
    is_due,
    libraries_due_for_scan,
    next_scheduled_scan,
    request_scan,
    settle_failed_scan,
    should_watch,
)

__all__ = [
    "ScanSource",
    "definitions",
    "detect_fs_kind",
    "is_due",
    "libraries_due_for_scan",
    "next_scheduled_scan",
    "purge_library_index",
    "request_scan",
    "scan_library",
    "scan_remote_library",
    "settle_failed_scan",
    "should_watch",
]
