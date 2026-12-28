# Move dashboards as files and links

A Statistics dashboard and a Home layout can leave their account as a JSON
file. An assistant can also write dashboards and suggest a Home layout. This
record keeps the rules both paths share.

## An id needs a name to travel

Panels point at printers and collections by id, and an id means something else
in another vault. A [dashboard file](../../backend/app/modules/analytics/dashboard_files.py)
carries a printer's name or a collection's path beside each id. The name is
absent when the exporter could no longer see the subject.

An import matches names among the subjects the importer can see. When several
printers share the name, it picks the one with the same id, which is this
vault's own export, or leaves the choice open. The importer decides what every
subject becomes. A choice without a target covers all printers or all
collections. A name never grants access: every target is checked again when the
dashboard is stored.

An import always creates a dashboard. Files carry a format and a version, and an
unknown version is refused as a whole.

## A dashboard change names its starting point

An assistant and an open browser can edit the same dashboard. A
[change](../../backend/app/modules/analytics/dashboards.py) can carry the
`updated_at` it started from, and the database compares it in the same statement
that writes. The assistant must send it. The
[browser](../../frontend/src/components/statistics/statistics-dashboards.tsx)
saves one change at a time, each against the version the previous one stored, so
its own quick edits never conflict. While a later edit waits, the screen keeps
showing that edit instead of the older answer.

## Home changes only by hand

An account has many dashboards and one Home. An assistant can therefore write
dashboards directly, while it only
[prepares a link](../../backend/app/bootstrap/mcp_dashboards.py) for Home. The
link names the account it was made for. Files and links open as a
[draft in the editor](../../frontend/src/features/workshop-home/use-home-editor.ts)
and **Done** stores it. The server checks the layout first and lists the
widgets only an administrator may see, which the preview leaves out.

`printstash:dashboards` is a separate OAuth scope. An assistant approved for the
Library alone cannot read or change dashboards.
