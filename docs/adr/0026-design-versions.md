# Keep Design Versions inside the Model

A Model holds a history of Design Versions. Each version owns its geometry
and the G-code Revisions sliced from it. The [user guide](../design-versions.md)
describes the behaviour. This record keeps the invariants the schema and the
reads protect.

## References stay in one Model

[Design Versions](../../backend/app/db/models/design_versions.py) expose
`(model_id, id)` as a unique key. An Artifact's `design_version_id` and the
Model's `active_design_version_id` reference that pair through composite
foreign keys, so neither can name another Model's version. The composite key on
`models` includes `models.id`. Its generated value is otherwise switched off,
so the [Model](../../backend/app/db/models/library.py) declares the
autoincrement explicitly.

Version numbers come from `models.next_design_version_number`, the same way
Artifact versions do. A number is never reused, even after a mistaken version
is removed. It is distinct from `files.version`, which counts a Model's stored
files. A version records at most eight parents. Combining a handful of designs
is the realistic upper end, and the bound keeps one request from writing an
unbounded edge list.

## Artifacts never move

An Artifact joins one version when it is inserted and keeps it. Activation
moves the Model's pointer, never its Artifacts. Geometry founds a version.
Sliced output joins an existing one as a Revision and never founds one.
[Uploads](../../backend/app/api/v1/artifact_uploads.py) name the version for a
Revision when the Model has several. When a slicer intake proves which version
it sliced, [ingestion](../../backend/app/modules/ingestion/ingestion.py) uses
it. Otherwise the source identity decides. The version an Artifact joins is
resolved in the transaction that records it, so a version never exists
without its primary file.

The source identity commits with the Model. No other writer can see the Model
without knowing which bytes created it. When two uploads of the same bytes
create a Model at once, the second one joins the first one's Model instead of
failing.

## Activation is explicit

The first version becomes active when it is created. Only an explicit
[activation](../../backend/app/modules/library/design_versions.py) changes the
pointer afterwards, and uploads never do. The pointer is NULL only while a Model
has no Artifact. Activation names the version it expects to replace and is
refused when another activation came first. Its core UPDATE bypasses the ORM
audit hook, so it records its own audit entry and writes the watched
`updated_at`. An activation that changes nothing releases the reserved writer
at once.

## The library reads the active version

Cards, [projections](../../backend/app/modules/library/model_views/projections.py),
[card revisions](../../backend/app/modules/library/model_views/card_revisions.py),
facets, the readiness [filter](../../backend/app/modules/library/model_views/filters.py),
previews and [thumbnails](../../backend/app/modules/media/thumbnail_publication.py)
show the active version's geometry, recommended Revision and estimates. Other
versions stay in the history. A projection binds the page's active version ids
as a parameter rather than joining `models`. With the join, the planner scanned
the whole library through the active-version index.

The Artifact index on `(design_version_id, deleted_at)` matches both the
version and the live predicate. Without statistics, SQLite keeps to it. A
version index alone loses to `ix_files_deleted_at` and walks the vault.

Revision numbers count within a version on the detail page, in exports, on
cards and in print history. The page shows the active version's files until
the history has loaded, so it never shows, previews or prints another version's
G-code.

## Printing, sharing and transfer

A quick print and a [multipart build](../../backend/app/modules/printing/multipart_builds.py)
start from the active version. An explicit [print](../../backend/app/api/v1/fleet.py)
may name any version, archived ones included. [Orca](../../backend/app/modules/ingestion/orca.py)
resolves a source by digest, or by a file name that only one version holds.

A [share link](../../backend/app/modules/identity/share.py) pins one version.
A later version, even once activated, never appears on it. A link created
before the Model had an Artifact has no pin and shares nothing. The Model's
first version then becomes its pin.

[Portable archives](../../backend/app/modules/ingestion/library_transfer/manifest.py)
carry each version with its parents and the source digests it owns, so a
reimport recognizes its geometry. Parents must be earlier versions, which keeps
the history acyclic whatever order the archive uses. An archive from before
Design Versions imports as one version, as the upgrade migration does. A
digest that another Model owns stays with that Model.

## Upgrade and deletion

The migration gives each Model one `migrated` version holding all of its
Artifacts, trashed ones included. Such a version may combine several source
files, and no ancestry is implied. The vault audit checks the recommendation
of each version.

Removing a version counts trashed Revisions too, because they can still be
restored. A purge clears the active pointer before removing the history, since
the pointer references one of the Model's versions until the end. An upload
handoff that no longer fits its Model fails without a retry. Its permission
was revoked, a parent was archived or the geometry was claimed meanwhile.

The [version tests](../../backend/tests/integration/modules/library/test_design_versions.py),
the [migration test](../../backend/tests/integration/db/migrations/test_design_versions_migration.py),
the [browse tests](../../backend/tests/integration/api/v1/models/test_browse.py)
and the [end-to-end test](../../frontend/tests/e2e-real/design-versions.spec.ts)
cover these rules.
