# Vault Maintenance, Capture, And Model Sources

Settings → Maintenance provides two read-only audit modes. Quick checks owned
blob reachability/size, external links, thumbnails, Metadata, Revision
invariants, background work, and unclaimed storage. Full also streams SHA-256
for owned primary blobs, checks embedded-image references, and verifies the
available backup archives. Findings expose safe labels and identifiers rather
than server paths or signed URLs. Repairs are explicit, idempotent, and written
to AuditLog.

## Pending Imports

On desktop, select **Pending** in the sidebar, then **Open inbox** to reach the
full queue, **Add URL**, and completed imports. The link is available even when
the queue is empty.

Pending Imports (`/inbox`) stores a capture before any Model or Artifact exists.
Paste a supported URL or use the browser extension, then review its title,
selected files, destination Collection, and tags before adding anything to the
Vault. Final import rechecks Collection access and uses normal ingestion, whose
`persist_artifact` service remains the sole owner of Model, Artifact, Metadata,
and thumbnail persistence.

An import can finish completely, partially, or fail. Review the result rows to
see which files entered the Vault. Retry is deliberately limited to failed or
partial captures; a completed capture is not downloaded again just because it
is reopened. Dismissing an item removes its managed staging data but never an
already imported Model or Artifact.

Browser-transferred bytes use managed staging only until import. If that staging
file has expired or has been removed, PrintStash reports the stable
`staging_expired` error instead of guessing at a replacement; capture the file
again from the source page. Provider and resolver failures likewise remain
stable, safe codes (for example `makerworld_extension_required`,
`thingiverse_extension_required`, `provider_auth_failed`, and
`provider_retry_exhausted`) rather than upstream URLs, response bodies, or
credentials.

### Several files from one page

Files from one page can enter the library in two ways:

- **Separate models.** Each file becomes its own Model. This is what an import does
  when nothing else is chosen.
- **One Multipart Model.** Check **Group into one multipart model** in the browser
  extension or on the review page. Each file becomes a part named after it. Print
  profiles of the same design, such as several MakerWorld packages, become options of a
  single part. Some designs use them for the pieces you have to print, such as a base and
  its lid. For those, check **These profiles are different pieces** (**These print profiles
  are different pieces** on the review page) and each one becomes its own part.

The Multipart Model takes the page's title, the import's Collection and tags, and the
captured cover. It only refers to the Models, so deleting it leaves them in the library.
When the files produce a single Model there is nothing to group. This includes the STL
files of one Printables ZIP, which already share a Model.

A print profile's Model takes the page's title, because the profile itself is usually named
after its settings. With several profiles, or when the Collection already has a Model with
that title, the profile's name follows it: "Desk lamp - 0.2mm layer, 3 walls". Profiles that
share a name also show their author and printer. Other files keep their own names.

Importing the same page again with grouping on adds the new files to the Multipart Model
from your earlier import and leaves its existing parts as you arranged them. If that one is
in Trash or you can no longer edit it, a new one is created. A Multipart Model holds up
to 100 parts.

If the files are imported but the grouping fails, the import is marked as partial.
**Retry** groups the Models that are already in the library.

API clients send `grouping` with `multipart`, `parts` (print profiles become parts too) or
`separate` to `POST /api/v1/inbox/capture-sessions` or `PATCH /api/v1/inbox/{id}`. The default is
`separate`. `GET /api/v1/inbox/capture-capabilities` returns `grouping: true` on servers
that accept it, and a finished import reports `resulting_multipart_model_id`. Provider
collections cannot be grouped, because each of their pages is a different design.

## Browser extension and supported sources

The Chrome/Edge/Firefox importer lives in `browser-extension/`. Build and load it,
then open **Settings → Browser extension**. Select **Connect this browser** and
open the extension in the same tab, or create a one-time pairing code for another
browser and enter it there with the Vault URL and a device name. It verifies the PrintStash service and
authenticated user before exchanging the code for a browser-only credential,
rechecks the connection when opened, and removes that credential and the Vault
host permission on disconnect. Existing username/API-key setups remain a legacy
migration path; new setups should use pairing.

On a model page, open PrintStash and choose **Review files and images**. Select
what you want to keep, then choose **Import**. PrintStash queues the
import and the extension shows **Open in PrintStash** when it finishes. Pending
Imports retains the receipt. If a capture needs a file or destination decision,
the extension opens the review flow. Turn on **Review before importing** in
extension Settings to send captures to Pending Imports for review by default.
The extension remembers your last collection and tags for that Vault account.
An existing capture offers **Open** before you send the same source again.
A capture the extension abandoned before PrintStash received its files does not
count: importing the publication again, or attaching a downloaded file to it,
replaces that capture. **Cancel import** stops a running import; one that
received no files is removed, and one with files stays for recovery.
PrintStash selects a sole file or package, a profile named by the page, or the
publication’s model files. Use **Change** to pick different files. If the page
lists competing packages without a clear default, choose one before importing.
When you attach a Printables ZIP with **Use downloaded file**, its STL files
share a Model and a single gallery. Open the Model’s Files to download each
piece. Separate ZIP selections stay independent. Existing Models keep their
current files when you upgrade.

Detected publication images are selected by default. Toggle individual photos
or choose **Deselect all** for a files-only import. Choose **Gallery cover** from
the images you keep; the chosen image is marked **Cover**. While an import runs,
the step names the file in flight and a bar shows how much of the selection
has moved.
Connecting with **Allow supported marketplaces** on grants the server and every
supported marketplace in one Chrome prompt; imports then never ask. With it
off, the first import from a marketplace asks once, at the click, for all of
that marketplace's hosts. Chrome closes the toolbar popup while it asks;
reopen the popup after choosing **Allow** and it finishes connecting.

The extension reaches servers on the LAN (including `.lan`, `.home.arpa`,
`.internal` names and Tailscale addresses), behind HTTPS reverse proxies, and
behind sign-in proxies such as Cloudflare Access or Authelia once you sign in
to them in a normal tab. Plain HTTP to a server outside the LAN needs explicit
confirmation. Uploads go in parts, so a proxy's request-size limit does not
cap file size; see the extension README for details.

| Source | Capture path and current boundary |
| --- | --- |
| Printables | Server resolution can request the limited fields and file choices exposed by Printables. It cannot promise every field visible in a signed-in or changing page; the extension can provide richer visible-page capture when needed. |
| MakerWorld | Browser transfer only. The signed-in browser downloads the selected package and uploads its bytes to PrintStash; source-site cookies and credentials are not sent to PrintStash. |
| MakerWorld China | The same browser transfer for `makerworld.com.cn`, a separate site with its own accounts and models. PrintStash keeps it as its own source, so design 1234 on one site never counts as design 1234 on the other. Not yet checked against the live site. |
| Thingiverse | Browser/manual file capture only. The server does not resolve Thingiverse downloads; the extension can list and transfer selected individual files from the active page, with manual attachment as the fallback. |
| MyMiniFactory | The OAuth connection supports metadata and files. The browser panel also selects native file downloads; the observed `dl4.myminifactory.com` CDN is allowed. |
| Cults | The browser panel resolves native free-download forms and transfers the selected archive. It does not submit paid checkout. The server credential connection remains metadata-only. |
| Thangs | The signed-in browser transfers the selected native archive; supported meshes are reviewed before import. |
| Creality Cloud | The browser selects print-profile packages from the observed USA download region. Other download regions are not yet validated. |
| MakerOnline | The browser selects a profile package. Complete any source-site slider or verification manually; PrintStash does not solve it. |
| Direct files and safe archives | Normal URL/archive capture remains available where the resolver can safely obtain the file. |

The browser helper is not a general-purpose scraper. It captures only the
allowlisted page information and files that the user explicitly transfers.
Resolver requests are SSRF-guarded and provider traffic is bounded: requests
use approved public endpoints, limited redirects and retries, and bounded
concurrency. Capture code does not log provider payloads or credentials.

## Recovering individual browser captures

Choose **Enable panel on this site** in the extension's **Capture** tab to turn
on the launcher for a supported marketplace. **Settings** lets you select the
launcher's style and corner or hide it globally or just for the current site.
Use toolbar **Settings** to show it again. The toolbar's **History** tab lists
previous captures of the current publication. The floating panel opens directly
to the import flow.

Hiding the panel keeps the transfer running; reloading the page requires recovery. With a compatible
server, reselecting the same files recovers verified uploads until their staging
leases expire. Provider metadata may have changed in the meantime: recovery keeps
the original capture snapshot. It never persists signed download links or model
bytes in extension storage.

Transfer completion leads to that capture's review page. A partial import shows
all results and file-specific errors. Retry retains successful results; expired
staging instead requires returning to the source for fresh bytes. Collection
selection organizes Models, while browser captures use managed Vault storage.

Provider profiles can carry explicit provider estimates and creator/printer
information. Review and Model details distinguish their source from measured
print outcomes. **Profiles from this publication** links only readable Models and
the exact original Artifact. Original source terms and user corrections remain
separate in the Source tab and portable provenance.

### Settings saved inside a 3MF

The Model overview shows **3MF project settings** for the selected Artifact.
A background derivative reads a bounded set of Bambu/Orca-style project fields:
profile name, printer model, materials, nozzle diameters, layer height, walls and
infill. These describe the saved project; individual objects can override them.
The existing plate viewer continues to own plate selection and preview geometry.

When the file contains slice metadata, its time and filament estimates are shown
per plate under **Estimate included in the file**. Missing values stay unavailable.
This evidence stays separate from **Provider estimate**, print history and
Recommended Print. Importing a profile never makes it tested or recommended.
Unsupported dialects retain the original file and explain that no supported
settings were found. Analysis does not convert, repair or rewrite the original.

The reader follows the named metadata fields in the
[OrcaSlicer 3MF implementation](https://github.com/OrcaSlicer/OrcaSlicer/blob/main/src/libslic3r/Format/bbs_3mf.cpp).
A matching field does not establish that the project is compatible with a printer
or safe to print. Use the slicer to inspect the complete project before printing.

## Provider connections and browser pairing

The browser extension uses the session you already have in each site, so
Settings no longer offers MyMiniFactory and Cults connections. Connections saved
by an earlier version keep working. Remove one through the
`/api/v1/provider-connections` API.

To pair a browser, create a pairing code in **Settings → Browser extension** and
claim it in the extension with a device name. Pairing codes expire after five
minutes, are single-use, and lock after five failed exchange attempts. A user can
have up to 10 active paired browsers. **Connected browsers** lists them so they
can be renamed or disconnected. A disconnected browser can no longer use its
pairing credential.

## Model Source and portable provenance

Models imported from a capture expose a **Source** tab. It records the canonical
source URL, provider identity, source item/revision when supplied, capture and
check dates, captured fields, and snapshot history. Captured fields distinguish
confirmed values from inferred ones. A user can override an individual field;
that override takes precedence until it is explicitly cleared, at which point
the captured value becomes effective again.

Portable library exports include an optional `provenance.json` sidecar for
captured Artifact provenance. It is additive and optional: archives produced
before the sidecar remain importable. On import PrintStash validates the
sidecar before writes and retains an existing local user override when it
conflicts with an imported override. A source file that is already linked to
another Artifact, live or in Trash, keeps that link. The imported Artifact gets the
source without it.

The archive cannot hold every state of a source, so the export changes a source in
these cases:

- **Some files of the page are not in the library**, for example because they are in
  Trash. The source names only the files that the archive carries.
- **The latest capture differs from the source**, for example after you captured the page
  again. The source is written with its current details.
- **The page was captured by its URL and again with its item number.** The two sources
  become one, as they do in the library when you capture the page again. All images are
  kept. If both have your own value for the same field, the one with the item number
  stays.

A source without a capture, without an exported file, or with links that the archive
cannot hold is left out, together with its images and your edits to it. A link cannot be
held if it belongs to an older revision of the page, or if two pages give the same file
the same number and name. The Models and files themselves are always exported. The server
log says how many sources were changed, and how many sources and file links were left
out.

If a Model in the archive is in Trash, the import restores it. A normal upload is
different: it [asks before restoring anything](#upload-a-file-you-already-have). The
Model keeps its name, description and collection, or goes to the library
root if that collection was deleted. Its source images and part options come from the
archive.

## Privacy and retained data

Capture records keep the allowlisted source metadata needed for review and
provenance, not a replay of the source site. They do not retain raw HTML,
source-site cookies, OAuth authorization codes, signed download URLs, resolved
download credentials, or staging paths. URL capture strips secret-shaped query
parameters and rejects embedded URL credentials. Provider tokens and credentials
needed by an active provider connection are encrypted at rest; browser pairing
credentials are hashed. Neither is returned by Settings, diagnostics, audit
diffs, or capture errors.

The model browser supports URL-restorable filters for Artifact type, material,
slicer, printer model, Revision status, printed state, print outcome, vault or
external storage, and upload date. Values within one group use OR; different
groups use AND; repeated tags retain AND behavior.

## Saved views

A saved view opens the screen it was saved on, Models, Documents or Search, with its
filters, its order and whether it covers a folder alone or with its subfolders. The
Library menu and Search open the same view alike.

A view saved in a collection follows that collection when it is renamed or moved. If
another collection takes the old name, the view still opens the original. Views saved
before this change hold only an address, which may belong to another collection by now.
PrintStash asks once which collection each of those views means and remembers the answer.
It also asks when the collection is deleted or no longer shared with you, without giving
its name.

An imported view is not linked to a collection because the names match. It asks where
to look the first time you open it. A library export leaves out views whose collection
is not available.

## Search by text

Search ignores accents and capitals, so `calibracion` finds `Calibración`. Results show
each name as it was written. After an upgrade, the text index is rebuilt once in the
background.

When only an older Revision of a Model matches, the result names that Revision and links
to it. The recommended Revision does not change.

Search lists the guides kept in collections. A guide attached to a Model is not listed:
open the Model and read it in **Documentation**. The **Documents** section of the Library
has its own filter, which also looks inside Markdown guides.

## Upload several G-code files

Choose **Upload** and **Bulk**, then select the G-code files together. Each
new file gets its own Model. To keep a 3D model and its sliced file together,
use the single upload form and put each file in its own field. When you drag
one model file and one G-code file onto the Library together, they open in
that form. If you drop several G-code files together, each G-code or model
file opens as a separate entry in **Bulk**.

When you select a folder, keep folder review enabled to include G-code.
Importing a folder directly skips G-code files, images and guides.

## Upload a file you already have

When the Library already holds the same file, PrintStash asks before changing anything:

- **Use existing Model** keeps the Model's name and collection and adds the tags you chose.
- **Restore and use** brings the file or its Model back from Trash first.
- **Back to upload** returns to the form as you left it.

In an upload of several files, **Upload only the new files** leaves the known ones as they
are. You are only told about Models you can edit. Empty files are refused before they are
sent.

## Move a Model to Trash

Before a Model or one of its source files goes to Trash, PrintStash names the Multipart
Models that use it, with the parts they have available now and afterwards. Restoring it
fills those parts again.

## Collection documents on Model pages

Keep one copy of a guide in the Collection that owns it. In **Documents**, choose
**Show upload in** before uploading a file. For a new Markdown note or an existing
document, use **Show in** in the editor and save the change.

- **This collection only** keeps the document off Model pages.
- **This collection and its models** also shows it on Models directly in the
  Collection. This is the default, including for existing Collection documents.
- **This collection and all models in its tree** includes Models in subcollections
  at every depth.

Open **Documentation** on a Model to find its attachments and a separate group
for each Collection sharing a guide. The links open the original, so a change
applies everywhere. Readers need access to the source Collection. Moving a
Model updates the links. Deleting a Model leaves the shared guides intact.

For instructions that apply to just one Model, use **Add attachment** on that
Model. Multipart guides stay with their Multipart Model.

### Edit a guide

Saving sends only what you changed. If someone else changed another part of the document,
such as its title, both changes are kept. If you both changed the text, PrintStash shows
the two versions. You can copy either one, save yours, use the saved one or keep editing.

Leaving a guide with unsaved changes asks whether to save them. If the browser closes
first, **Recover draft** offers the text the next time you open that guide. The draft stays
in that browser for 30 days after its last change and is offered only to the account that
wrote it. A draft keeps the version it started from, so saving it never replaces a newer
version without asking. Discarding a draft in one tab does not discard text that is still
open in another.

A link to a heading, such as `[Assembly](#assembly)` in a table of contents, goes to that
section in the same tab. **Back** returns to where you were.

## Archive review

Before importing an archive, review its structure and destination collection.
Choose separate Models or a Multipart Model with editable piece names. Pieces that
share a filename get their folder in the suggested name, and two pieces cannot have
the same name. The review lists the full path of every collection the import fills.
Your selection, mode and destination stay in this browser until you import, or until
the prepared ZIP expires. Each
piece creates or reuses a Model; the Multipart references those Models. It is
created only after every required piece and selected guide has imported.

Select PDF, Markdown, text files or images to preserve as Documents. In Multipart
mode they become its guides; in separate mode they remain Documents in the
archive's collection. An archive with guides or images and no 3D files can be
imported as Documents. Unselected and unsupported files are shown as omitted.
Retries reuse committed pieces and guides; they do not restore deleted guides
or reassign a guide that you attached elsewhere. If some files fail, Tasks shows
**Partially completed** and a retry resumes only those files. Tasks links to the
saved Models and to the folder or Multipart Model that holds the guides.

Folder selection in Bulk retains auxiliary files and defaults to the same review.
The browser prepares a lossless archive, up to 256 MiB and 2,000 files. For larger
folders, prepare an archive locally or choose direct separate Models, which shows
that auxiliaries will be omitted. Folder review uses managed storage. Direct
uploads retain their existing mounted-source destination controls. Neither flow
moves or rewrites the original files. Archive path, size and ownership checks
also apply to auxiliary entries. Multipart review can select a JPEG, PNG or WebP
cover, normalized through the existing image checks. If its publication fails,
Tasks retains the completed Multipart and offers retry; a later user edit prevents
a stale retry from overwriting that decision.
