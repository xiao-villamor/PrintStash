# Keep an arranged 3MF export as a short-lived file

A Multipart Model can leave PrintStash as one 3MF with every chosen part named
and laid out. This record keeps the choices behind that file.

## Only the core format

The [writer](../../backend/packages/printstash-3mf/src/arranged.rs) stores one
object per part and one build item per copy, in millimetres. Slicers disagree
on how a project stores several plates or its settings, so the file carries
neither. The export fills one bed and lists the copies that do not fit. A
slicer arranges and splits plates itself. Every object is of type
`model`, because PrusaSlicer ignores objects of type `surface` and an imported
STL that is not closed would disappear.

## The layout is a pure function

The [layout](../../backend/app/modules/library/multipart_export/layout.py)
packs the rectangles of the parts in rows, in whole micrometres, so the same
request always gives the same file. Mesh bounds are float32. A tenth of a
micrometre past a whole one is treated as that noise. A part turns a quarter
only when turning makes room for more.

The dialog previews with sizes the Library already measured. The Job measures
every file again and lays out what it measured.

## An export is a Job result, not an Artifact

The [request](../../backend/app/modules/library/multipart_export/requests.py)
is identified by a digest of its owner, set, files, quantities and bed. The
same request while its Job runs or its file is kept returns that Job.

The file stays in staging for 24 hours, belongs to the account that asked, and
is left out of backups. Each account keeps its ten newest exports. The
[hourly cleanup](../../backend/app/modules/library/multipart_export/jobs.py)
takes the writer lock before it removes a row, so a repeated request cannot
revive files that are about to disappear. It also removes directories older
than one hour without a row, which a purged set or a restored database leaves.
The hour protects a request that has not committed yet.

One export reads at most 1 GiB of sources, because the worker needs its own
copies of them next to the output.

## Permissions are read again

The request, the Job and the download each check the set. The request and the
Job also check every file. If a file moved to Trash or was hidden before the
Job ran, the Job fails and names no part. A mesh that cannot be read is left
out and listed, and the rest is exported.
