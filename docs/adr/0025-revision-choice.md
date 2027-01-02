# Serialize Revision choices on the Model

Two writers can change different Revisions of the same Model. If an editor
promotes a Revision while another user deletes it, both can clear the previous
choice. A unique index prevents two live recommendations but cannot prevent
the loss of the last one.

The choice is scoped to a [Design Version](0026-design-versions.md). Each
version originally required exactly one recommendation whenever it had live
G-code. That would make the first experimental web slice a default for future
prints, even if the operator only wanted to compare settings. The alternative
of keeping these files outside the Library would lose the Revision history.

A [saved slice](../slicers.md#slice-in-printstash) therefore carries
`manual_promotion_only`. An editor can recommend it explicitly. Upload,
restore, deletion, audit repair and successful print outcomes must never
promote it automatically. This property travels with the Artifact, independent
of a temporary Job or the operator's private history. An ordinary Revision
still takes an unclaimed marker. If every survivor requires manual promotion,
the version may have no recommendation. A replacement always belongs to the
same Design Version.

A mounted Library can discover G-code between the write and the database
commit. Treating a failed Save like a regular upload would let the next scan
recommend an experiment. Before publishing, Save checks the editor's access
again and [reserves the source key](../../backend/app/modules/library/source_tombstones.py)
so scans cannot import it. The Revision and the change from pending to saved
commit together. Scans still track the linked file, but cannot create a new
Revision if it disappears and returns.

Two trials can produce identical G-code. A digest alone cannot tell which
one moved back to a reserved name. The reservation for a previous name
records the original slice ID alongside the digest. A [mounted scan](../../backend/app/modules/sources/external_library/mounted_changes.py)
can reuse that name only for the same live Revision missing from its current
location. The move checks the row and the physical file again before changing
its path. A timestamp change on the same file triggers a fresh digest check
before taking the database writer.

An unreserved path can hold an independent copy of a trial, or a rename
that happened while the original was in Trash. A digest match within the
same mount carries forward the review requirement, including for a pending
write. It cannot establish the original slice ID or Design Version.
[Ingestion](../../backend/app/modules/ingestion/ingestion.py) checks for a
match after classifying the filename, including `.gcode.3mf`. It shares a
lock on the Library with the operation that reserves a pending write. A scan
that began earlier can then see a trial saved during comparison. The check,
the copy's independent identity and the reservation for its first name commit
with the **Needs test** Revision. Other mounts have independent review histories.
A partial index on Library and digest covers active reservations with known
bytes. A new G-code path can then look up matching trials without reading
the entire history of the mount.

A name can change hands, and a scoped scan can miss a copy in a sibling
folder. [Trial digests](../../backend/app/db/models/sources.py) therefore
belong to the Library independently of its paths. Reserving a generated file
records its digest before publication. Replacing a trial keeps both digests
under review. Removing the Library removes that history. A digest says that a
copy needs review. Only the original Revision can identify its source slice.

[Refreshing an existing path](../../backend/app/modules/sources/external_library/mounted_files.py)
can also reveal trial bytes. Under the Model lock, the scan withdraws any
recommendation for the previous contents before recording the new digest.
Renaming a reviewed trial preserves the editor's choice while its bytes match
those compared by the scan. A missing export can also match a rediscovered
trial by digest. In that case the match keeps the export's identity and drops
its automatic recommendation. Updating a trial also updates the reservations
for its current name and its own earlier names in the same transaction. The
scan keeps the original ingestion key so a Job interrupted after committing
the upload can still find the Revision.

Moving a Model to Trash and restoring it only changes discovery for live
Artifacts that follow the Model. A separately deleted Revision stays in
Trash. [Restoring an experimental Revision](../../backend/tests/integration/modules/slicing/test_revisions.py)
reopens the original row and restores its reservation even if an administrator
allowed rediscovery while it was in Trash. A live or pending publication keeps
its name. If another Revision has already claimed the path, [restore returns a
conflict](../../backend/tests/integration/modules/slicing/revisions/test_mounted_trials.py)
and leaves the earlier Revision in Trash. Purging a Model can leave its mounted
file on disk. An administrator can then release the unused name for discovery.
The digest still requires manual review.

After a failure, [ingestion](../../backend/app/modules/ingestion/ingestion.py)
can undo only a creation whose reservation is still pending in a fresh
transaction and whose receipt proves the exact bytes on the original mount.
[Local storage](../../backend/app/modules/storage/storage_backend/local.py)
checks a linked file against the staged inode. On a mount without hard links,
the exclusive copy supplies its identity from the open destination descriptor.
Looking up the path after the copy could identify another writer's file.
A lost commit acknowledgement, a replaced file or a changed mount can defeat
that proof. In those cases the bytes stay in place and the source key stays
out of automatic discovery.

[Revision edits](../../backend/app/modules/library/commands.py) and
[deletions](../../backend/app/modules/library/revisions.py) use the
[same Model lock](../../backend/app/db/revision_choices.py)
before deciding which Revision to recommend. PostgreSQL locks the Model row
with `FOR UPDATE`. SQLite ignores that clause. An update that assigns the
Model its existing ID reserves the SQLite writer even when a transaction
is already open. An authorization failure rolls the transaction back.

After a wait, read the live Model and account again. Reject an inactive
account or a changed authentication version and check the current role
before loading the target. Refresh cached values during these reads.
If the target disappeared, the editor must leave the survivor's
recommendation alone. Otherwise clear and flush the previous choice before
setting the new one. Commit both changes together.

[SQLite tests](../../backend/tests/integration/modules/library/test_revisions.py)
cover preloaded rows and competing writers. The
[PostgreSQL test](../../backend/tests/integration/modules/library/trash/test_revision_capture_fence.py)
observes the waiting editor before allowing the deletion to commit.
