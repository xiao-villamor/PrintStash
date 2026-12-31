# Serialize Revision choices on the Model

Two writers can change different Revisions of the same Model. If an editor
promotes a Revision while another user deletes it, both can clear the previous
choice. A unique index prevents two live recommendations but cannot prevent
the loss of the last one.

The choice is scoped to a [Design Version](0026-design-versions.md). Each
version with live G-code has exactly one recommended Revision. A version's
first live G-code claims the marker, and promotion after a deletion never
crosses into another version.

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
