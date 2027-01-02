# Real end-to-end tests

These Playwright specs drive the **real** FastAPI backend against a throwaway
SQLite DB + temp data dirs — every create/edit/delete actually hits the database.
This is the difference from `tests/e2e/` (the fast mock-API smoke suite).

```bash
pnpm test:e2e:real
```

For the release-blocking subset (backup recovery, ingestion, organisation,
trash, scans and remote storage), run the repository-level lane instead:

```bash
./scripts/test-critical.sh
```

`backup-recovery.spec.ts` leaves a completed ZIP inspection unselected before
purging a Model and restoring it through Settings, then compares the recovered
Artifact bytes. Historical release archives are checked separately by the
[backup compatibility script](../../../scripts/check-backup-compatibility.sh).

`snapshot-recovery.spec.ts` creates an incremental backup repository in Settings,
takes one snapshot before purging a Model and one after, restores the older one and
compares the recovered Artifact bytes. It needs a supported `rustic` on `PATH`
(`scripts/install-rustic.sh <directory>`).

`playwright.real.config.ts` chooses three free loopback ports for the API,
Vite and the Moonraker/Spoolman emulator. You can pin them with
`PLAYWRIGHT_REAL_API_PORT`, `PLAYWRIGHT_REAL_PORT` and
`PLAYWRIGHT_MOCK_PRINTER_PORT`. Occupied ports stop the run.

`scripts/start-backend.sh` creates a private directory, runs Alembic and
starts uvicorn. Restarts within a run keep the database. Shutdown removes
the directory only while it still belongs to that run. Use a checkout
without `backend/.env`. Leave `PLAYWRIGHT_REAL_DATA_DIR` unset or supply
a new absolute path under an existing parent without symlinks.

To start, reset, inspect and clean a disposable installation from a command or a spec,
use the [installation harness](harness/README.md).

To look for unknown defects with random but repeatable journeys, use the
[explorer](explorer/README.md).

The former Model Overview caption editor flow is replaced by the hash display;
caption conflict handling remains covered by the caption API and component suites.

`model-hashes.spec.ts` verifies the uploaded file SHA-256, runs real geometry analysis, and checks the compact hash controls in desktop and mobile Overview layouts, including complete file and geometric SHA-256 values copied to the clipboard.

`interrupted-work.spec.ts` starts its own installation for each test and kills its
backend with SIGKILL while an upload, a thumbnail or a G-code reading is under way. The
page stays open, and must show the finished result without a reload. It also repeats an
upload whose answer was lost, and checks that one Model with the original bytes remains.

`account.spec.ts` verifies password confirmation, password visibility, optional email,
account deletion across reloads, and the API key receipt.

`materials.spec.ts` opens Materials from Spoolman settings, checks the
conditional inventory read, searches a real proxy response, and verifies
that a member cannot open the page or trigger an inventory request.

`print-spools.spec.ts` finds a spool by number in Prepare print and checks
the saved queue selection against its inventory. It also prints a revision
on the Moonraker emulator with a Spoolman spool active, imports the run,
checks the unverified number in printer details and Model Activity, and
confirms that Queue again keeps the picker empty until the operator
selects a spool. The test reads the saved plan back from the new attempt.

`print-filaments.spec.ts` ingests a two-filament G-code file and compares it
in Prepare print with the slots saved for a printer. It saves the missing
material while the dialog is open and checks that the comparison follows.

`spool-reservations.spec.ts` imports a sliced project with two 60 g plates
and uses a loopback inventory with 100 g on the selected spool. It verifies
the shortage, replacement, persisted hold and explicit release with the
emulated printer in drain mode. The inventory records any unexpected write.

`printing/` holds the journeys where the printer or a second page misleads
PrintStash. Each one starts its own installation and emulator:
`pnpm test:e2e:printing`. `uncertain-start.spec.ts` loses the reply to a start,
before or after the printer began. The printer's history settles it, or an operator
does when the printer keeps none.
`withdrawn-revision.spec.ts` withdraws or replaces a Revision that another page
has selected. `queue-material.spec.ts` runs three plates with material short for
one. `late-reports.spec.ts` delays, repeats and swaps status reports, and cuts the
printer's power. `emergency-stop.spec.ts` cuts the page off from the printer, then from the
server, and confirms an emergency stop that has to say it was not sent.
`skip-object.spec.ts` skips one of 60 objects and leaves the others printing.
`bed-label.spec.ts` opens a printer's label on a phone without an account and confirms the bed, so the
next print starts. The journeys compare the page and the API with the exact commands and
bytes that the emulator received.

### Journeys of the PR gate

`pnpm test:e2e:pr` and `pnpm test:e2e:pr:journeys` run the tests tagged `@pr-smoke`.
Deep CI runs all the others. Tag a journey of `printing/` or `sessions/` by its risk,
the product of three marks:

| Mark                                               | 3                              | 2              | 1               | 0              |
| -------------------------------------------------- | ------------------------------ | -------------- | --------------- | -------------- |
| What it protects                                   | saved data, or the wrong print | a permission   | anything else   |                |
| Commits in 90 days to the product files it crosses | 150 or more                    | 75 to 149      | fewer           |                |
| What cheaper tests prove                           |                                | not this break | each half apart | the same break |

A journey with a zero stays out, because a cheaper test already stops the change.
Take the rest from the highest down while the browser job ends within eight minutes.
Of two journeys that catch the same break, tag the shorter one.

`printing/local-queue.spec.ts` queues a local roll on an emulated printer and checks live measurements, the final deduction and a retried external report with Spoolman disabled. It also weighs a roll mid-print and saves the measured remainder through stock review.

`printing/local-inventory.spec.ts` registers separate rolls from the offline
database and a filament profile on fresh installations. It scans a saved roll
with a simulated Web Serial reader and verifies the port closes. It also checks
that retrying a Spoolman JSON import keeps one opening balance. A separate
case changes stock through the API while the inventory is open. It groups stock by
material, filters by location, weighs a roll and checks the balance and history after reload, then duplicates the roll, exports CSV, follows its printable QR link and verifies the Home widget. It logs a print on an unlisted printer and checks the deduction in Materials.

`spoolman-consumption.spec.ts` starts a dedicated loopback emulator on an
OS-assigned port. It applies the deduction once and drops the success
acknowledgement. The test checks the balance before and after the operator
reconciles the record, reloads Settings, and verifies that a printer grant
alone cannot expose vault administration controls.

`settings.spec.ts` verifies that shortening printer telemetry retention requires confirmation and that the confirmed policy survives reload.

`batch.spec.ts` reveals a Model checkbox on hover before starting selection and applying real tags, deletes and moves, including undo and viewer permission checks.

`multipart-models.spec.ts` selects and deletes sets in desktop and mobile galleries, checks the detail and build planning screens, and verifies that member Models and G-code revisions remain available. It also checks that the Library finds a set by a tag saved through its card and that the tag picker counts Multipart Models.

`library-filters.spec.ts` filters a real uploaded Model through file-type, printed-status and calendar dropdowns, restores the range after reload, and clears a print-history date to recover the result.

`library-ready.spec.ts` loads filament on an emulated printer, finds the matching sliced Model through **Ready to print**, and sends the print from its card.

Library navigation covers desktop grid and phone list reading positions through
detail, Back and Forward with 101 Models spanning several pages. Automatic
refresh traverses the virtual gallery to its last Model, changes the real browse
revision through an unused tag deletion, and verifies that the background update
preserves the visible Model and its screen offset without a Refresh library banner.
The shared outliner seed keeps its 501-Model default for separate large outliner flows.

Storage-provider setup is deliberately isolated because it must begin with an
unconfigured instance and restart after changing transports:

```bash
pnpm test:e2e:storage
```

`playwright.storage.config.ts` owns a separate backend, Vite server, and
loopback WebDAV server. The storage spec always runs the WsgiDAV contract. To
enable the additional real-Nextcloud contract, provide a reachable URL (the
storage launcher starts the official Apache image when Docker is available):

```bash
PLAYWRIGHT_STORAGE_NEXTCLOUD_URL=http://127.0.0.1:8780 pnpm test:e2e:storage
```

The launcher uses the same digest-pinned Nextcloud image and administrator
credentials as the backend provider contract. The contract configures Nextcloud
through Settings, restarts the API, verifies a non-empty remote G-code object,
checks the confirmation guard, and asserts guarded purge returns `blocked` while
the exact remote object remains. Without Docker or the URL it is reported as a
deterministic Playwright skip rather than a false compatibility pass. CI runs
both real-backend suites.

The optional SFTP lifecycle uses the OpenSSH contract harness when
`PLAYWRIGHT_STORAGE_SFTP_HOST` and `PLAYWRIGHT_STORAGE_SFTP_HOST_KEY` are set;
the port, username, and password can be overridden with the corresponding
`PLAYWRIGHT_STORAGE_SFTP_*` variables. It verifies guarded confirmation and a
blocked retained cleanup outcome.

`playwright.critical-backup.config.ts` owns a third clean instance for the
remote-only backup recovery contract. The browser creates the WebDAV backup
destination, disables local backup creation, purges an uploaded Model, restores
the remote archive, and verifies the downloaded Artifact bytes exactly. It is
part of `pnpm test:e2e:critical`, not the ordinary serial real-backend suite, so
state from another scenario cannot make recovery pass accidentally.
Its shared-provider form case opens the storage migration disclosure before
choosing Nextcloud, then verifies credential retention and linked-target protection
when editing the remote connection.

`helpers.ts` seeds the first admin via `/setup` once and injects a real JWT into
the browser, so tests boot authenticated. The suite runs serially on one DB, so
tests use unique (timestamped) names and clean up after themselves.

Requires the backend dev venv (`backend/.venv`); falls back to `uv run`.

## Library roundtrip

From `frontend/`, run `pnpm --silent test:e2e:library` to check collection selection,
the G-code filter, Model detail, Back and reload in desktop Chromium. The
[scenario](library-roundtrip.spec.ts) checks the URL and the Models shown at
each step. It uses the real suite's dependencies, including Docker Buildx for
the BGCODE converter.

The [command](../../scripts/library-roundtrip.ts) creates its own SQLite data
root and picks three free loopback ports. It refuses occupied port overrides
and a local `backend/.env` that could redirect the backend to personal data.
It never reuses a running server. Use a clean checkout if you have a local
environment file.

On failure, rerun the same command. If Playwright recorded a trace, the
failure line gives its path under `reports/library-roundtrip-*/trace.zip`.
Keep traces private. A failed run or a `--grep` filter matching no tests
returns a nonzero exit code.

## Sessions and accounts

```bash
pnpm test:e2e:sessions
```

One [installation](harness/README.md) serves every journey, and each journey has accounts,
Models and printers of its own. An [administrator](sessions/administrator.ts) arranges them
through the public API and judges the result there. Its audit log names the author of each
change, so a write stored in the wrong account's name is found whatever the page shows. The
browser's actions are small [steps](sessions/steps.ts) that other suites can combine.

- [Account switch](sessions/account-switch.spec.ts) changes account while an upload, an
  edit, a queued print or an unsaved draft is pending, in the same tab or in another one.
- [Session end](sessions/session-end.spec.ts) expires or revokes a session during an edit.
  Its last test is an expected failure: a typed draft is lost and nothing says so.
- [Withdrawn access](sessions/withdrawn-access.spec.ts) removes a grant while its Model,
  Collection or printer is open.
- [Reconnection](sessions/reconnection.spec.ts) stops the web server or the backend under an
  open page, and loses the answer of a write that the server stored.

`holdAnswer` lets a request reach the server and keeps its answer from the page. `holdReads`
keeps the page from learning of a change, so that its next write meets the refusal.
Each journey signs in from a client address of its own, because one address may only sign in
ten times a minute. A page waits up to 30 seconds between two attempts to reconnect, which is
why the reconnection journeys may take longer than the others.

## Two installations

```bash
pnpm test:e2e:installations
```

Each test starts the installations it needs with the [harness](harness/README.md)
and removes them afterwards. The [site fixture](installations/fixtures.ts) gives
each one its own secrets and signs in through the login form. A launch has its own
two-minute deadline and does not consume the test's.

A local backup only returns to the absolute vault path it came from, so the
installations of a test share a `vault` path, which needs Linux user and mount
namespaces and util-linux. Use a checkout without `backend/.env`.

- [Restore](installations/restore.spec.ts) downloads a backup from Settings,
  uploads and restores it in the other installation and restarts the backend.
  It compares the description, revisions and Artifact bytes, and then adds a
  Model to show that the restored storage accepts writes. A second test
  compares the printer telemetry history. A third checks that a session of the
  replaced installation is refused, before the restart and after it. The secrets
  come from the environment there, so only the restore itself can end it.
- [Refused archives](installations/rejected-archives.spec.ts) uploads damaged
  archives and one from another vault path. The receiver must give a reason,
  record nothing and keep its own Library. The files under `backups`, `files`,
  `staging` and `thumbs` must stay the same on disk. The intact archive must
  still upload under the same name.
- [Restored queue](installations/restored-queue.spec.ts) restores a print that
  was still queued. The printer is off while the source queues it. The Moonraker
  emulator logs every request, so the test can
  require no commands until an operator releases the print. It watches a ready
  printer for more than one dispatch cycle before the restart, and again after.
  A restored printer reconnects on a restart or when an operator saves it, so
  the test saves it for the first watch.

A failed test keeps the state of every service and its whole log. The
`installations` job of the pull request workflow runs this suite, and `PR gate`
requires it.

## Observer

```bash
pnpm test:e2e:observer
```

The [observer](observer/README.md) judges the product from outside after each user action.
It compares its own model of what the user did with the API, the printer emulator, the page
and the page loaded again, and records browser errors without credentials. The
[journey](observer/library.spec.ts) starts its own installation with the harness, performs a
Library and printing journey through Chromium and requires the observer to agree after
every action. [Browser evidence](observer/browser.spec.ts) needs no installation. The suite
runs separately from the PR suite and Deep CI.

## Seeded Library exploration

Run from a trusted checkout on Linux with user, PID and network namespaces,
util-linux, iproute2, the backend dev environment and Playwright Chromium.
Install dependencies beforehand. Use a checkout without local backend or
Vite environment files. Each run starts a real API, temporary account,
SQLite store and desktop Chromium inside a loopback-only network. Both
journeys run separately from the PR suite and Deep CI.

```bash
pnpm test:e2e:explore:list
pnpm test:e2e:explore 158
pnpm test:e2e:explore 158 --minimal
pnpm test:e2e:explore print 7
pnpm test:e2e:explore print 7 --minimal
```

Replay with the same unsigned 32-bit seed to keep the actions and latency.
For a post-delivery check, use the first eight hex digits of the delivered
SHA as a decimal seed.

- [Library](./exploration/library.spec.ts) varies history, reloads and
  browse latency. Its minimal path opens a filtered New collection link,
  cancels it and reloads. It checks focus, URL, collection, filter, dialog
  dismissal and unexpected domain writes.
- [Send to printer](./exploration/print-preparation.spec.ts) opens the
  inspector, selects another Revision and plate, then refreshes and
  replaces or withdraws a Revision. It checks cancellation, reopens and
  activates Send twice. Only an upload to the local emulator with
  `start_print: false` is allowed. The test checks the destination, exact
  bytes and a single delivery. It signals reconnection in the isolated
  browser. The minimal path drops optional steps.

The [runner](../../scripts/library-explore.ts) exits with 0 for a pass,
1 for a failed product check and 2 for invalid usage, an environment
problem or an unclassified result. An inconclusive run names its cause in
one line and gives a command to try next. It never prints process output.

- `browser-missing`: Playwright has no Chromium executable.
- `isolation-unavailable`: the sandbox could not leave only loopback, so
  nothing else started.
- `server-unavailable`: the application or the printer emulator did not
  start, or stopped answering during the journey.
- `browser-closed`: Chromium stopped during the journey.
- `interrupted`: the run was stopped with a signal.
- `unclassified`: anything else.

A failed check still needs confirmation.
On a clean checkout the runner repeats the minimal journey three times
with fresh data and retries disabled. The same check must fail at the
same step each time before it writes a private draft under
`reports/library-exploration/` keyed by commit. The draft includes the
seed and actions without page text or traces. Running with `--minimal`
skips automatic confirmation. Check the cause and look for duplicates
before proposing a change. The runner never publishes or merges changes.

## Model-detail review

```bash
# Supply an existing Model URL and account through the environment.
# Keep credentials out of shell history, screenshots and committed files.
pnpm review:model-detail
```

Requires `PRINTSTASH_REVIEW_URL` (an existing `/models/<id>` URL),
`PRINTSTASH_REVIEW_USERNAME` and `PRINTSTASH_REVIEW_PASSWORD`, plus Python 3
for reading the downloaded sliced archive. The opt-in `playwright.review.config.ts`
connects to that deployment directly. It starts no servers, resets no database,
and generates no Models or metadata. Ordinary real-backend CI excludes `review/`.

Four journeys inspect **details and previews in light and dark**, always at
**1920×1080, device scale 1**, with navigation collapsed. The target must have a
source 3MF and a sliced-3MF Revision with multiple plates. All seven detail tabs,
scrollable content, revision comparison, model/revision/cover/share/history/send
and queue dialogs, plate selection, camera/layer/display controls and expanded
views use the Model's actual data. Empty states remain empty; the flow never
creates extra revisions or history just to fill a screenshot. It downloads the
actual sliced archive, verifies its SHA-256 against the API, and records embedded
settings verbatim beside the persisted metadata.

The review opens forms without submitting them. Login and single-use events-stream
authentication tickets are the only allowed POSTs. Browser API writes are blocked
and fail the journey; the Model version and Artifacts must
remain unchanged. A labelled browser-only 503 checks Source error/retry presentation
before returning to the real response. No print, queue entry, share link, import,
edit or history record is submitted. This is a read-only inspection, not a
persistence or hardware test.

Open each journey's `index.html` under `reports/model-detail-review/` at the
repository root. The gallery links to viewport screenshots, ARIA snapshots,
control coordinates and computed typography. `metadata.json` records real input
evidence; `manifest.json` includes completion state and console/network diagnostics.
Partial evidence survives failed journeys. Tracing is off to avoid recording login
credentials; all artifacts contain private library data and must stay private.
A later run replaces the output directory, so copy any baseline you want to retain.

A passing journey is **not a clean design or accessibility audit**. Inspect every
captured state, including the before/after-Fit pairs. Compare shared controls and
plate context across modes; mesh-only shading does not imply an equivalent toolpath
action. `clippedBy`, `outsideScrollport` and `coveredAtCenter` are candidates that
need interpretation: scrolling, backdrops, disabled controls and custom input
wrappers can be intentional. For a later Impeccable pass, supply the galleries,
metadata and diagnostics with `DESIGN.md`; separate measured faults from hierarchy
and consistency judgments. This command does not install or execute Impeccable.

## Coverage

`production-costing.spec.ts` saves a connected printer's cost profile, launches
a managed print against Moonraker, and checks the stopped run's cost in history.
It also assigns an unpriced profile and opens that preset to configure operating costs.

`statistics.spec.ts` switches the reporting period across tabs and verifies a saved
panel choice after recording a failed print on a manually named printer. It also
selects a registered printer, checks its G-code revision results, and filters
the underlying job list to failures.

`cost-reading.spec.ts` checks what the figures cover: the file and run a budget
prices, expenses that start later or count later, a lot draft kept on leaving,
prints left out for a Model in the trash, the receipt of a deleted print, the
period of a report opened from a dashboard, 93 local dates across a clock change,
the entries Home counts, and recorded storage sizes. It shares report dates
with the other tabs, finds an estimate in another design version, and reads prints
without a Model, a time or a filament cost. It also saves the Spoolman
address after switching it on and leaves an open configuration file by tab.

`print-outcomes.spec.ts` keeps a sent file, a cancelled print and the answer to
whether it came out well apart in a printer's history. `printer-reception.spec.ts`
opens one printer in two tabs and silences one of them. `failed-destination.spec.ts`
asks before a file that failed on one printer goes to another, from the Library card,
the inspector and Model detail. `library-revision.spec.ts` checks that the card, the
inspector and their print dialogs all use the recommended Revision when a newer one exists.
On the Model page it delays the dialog download and checks that Prepare print keeps
the inspected Revision, holds its position and returns focus on Escape.

`library-inspector.spec.ts` uploads a real G-code Model, selects a loopback printer
emulator, records a failed outcome through the inline inspector's revision shortcut
and Mod+Enter note action, verifies the exact persisted record, then reloads the
Library and checks its history. The flow removes its Model and printer afterward.
Its toolpath flow also opens a real G-code preview in the narrow Library inspector,
switches to View, and exercises camera, travel and fit controls.

`library-inspector-send.spec.ts` chooses a different Revision in **Send to printer**.
The `@pr-smoke` case edits its label via the API, advances the browser clock
past the freshness window and reconnects. It checks the refreshed label,
destination, single upload and exact bytes on the Moonraker emulator without
starting a print. A separate case checks that cancellation creates no job
or remote file.

`collection-sharing.spec.ts` shares a Collection, asks for two copies from a browser
without an account, accepts them into the print queue and marks them ready. A second
case opens a Model, returns to the Collection and revokes the link while the visitor is on the page.

`avatar.spec.ts` adds, changes and removes a member’s profile photo. It checks
that a rejected upload preserves the current photo and that the administrator
sees changes in Users after reload.

Dropdown placement covers Statistics customization at phone width, an open-menu
resize, a short viewport, and member Model actions. Checkbox choices survive a
reload; Escape returns focus to the Model action trigger.

G-code layer controls use a real 31-layer PrusaSlicer file at 320px, 390px and
desktop widths. Pointer hit tests and actual layer changes cover both ends of the
slider; switching back to 3D restores the mesh camera controls.

First-run onboarding (`playwright.onboarding.config.ts`) checks centered desktop
and mobile layouts in Spanish, inline password visibility, immediately visible
server folders, keyboard step navigation, and the account → first Model flow.
The activation route also exercises the language/theme menus, the simplified
upload dialog, mounted-folder help, postponing/resuming, and connecting a folder
with automatic scanning. Screenshots include the Spanish chooser and dialogs at
mobile and desktop sizes. Dismissing the guide reminder is checked across reloads
and navigation between Settings and the empty library.

An environment-provisioned owner (`playwright.environment-admin.config.ts`) starts
with `VAULT_SETUP_MODE=environment` and `VAULT_SETUP_ADMIN_*` set, as an app-store
install form leaves it: sign in with the provisioned credentials, get redirected to
the storage step from any page, choose storage, then upload a first Model.

auth (centered login in both themes at desktop/mobile sizes, short-screen scrolling,
UI login, wrong-password, username + API-key login then revoke) ·
vault (search, tag filter, gallery cards, empty state, narrow responsive toolbar) · collections
(create / nest / anchored heading rename at 1080p preserving the visible tree, populated nested collection, Model identity and downloaded Artifact bytes across reload, plus keyboard pen/Escape cancellation / subtree count / delete / recursive-delete non-empty from the sidebar / lazy child expansion and Model move) ·
documents (markdown editor, collection README, GFM tables) · tags (quick create/assign from a card,
global delete) ·
uploads (real Job recovery after lost event/read delivery without reload, resumable transfer pause/reload, viewport-admitted bulk previews, legacy browser queue recovery and clearing across reloads, mesh-only source, BGCODE metadata, into a collection, ZIP preparation in Tasks → select all or select a folder → selected import) · full backup recovery
(purge → UI restore → byte-for-byte download) · filament & printer presets
(create / edit / delete) · model lifecycle (upload → quick rename with unchanged Model identity and tags across reload → edit details → trash → restore → purge) · model detail (heading double-click rename with reload persistence and keyboard pen/Cancel, edit tags with save/cancel, log a manual print, judge a stopped print from Record result without adding another, download
a revision) · G-code revisions (add, auto-recommend, re-recommend,
status, compare) · public share links (view-only vs downloadable, revoke → 404) ·
multipart sets (real tag/cover conflict review without silently rebasing composition drafts, empty-set first action, external cover, tags, favorites, reusable members, collection browsing with multiple part selection) ·
RBAC (create user, search a nested collection and grant access without a whole-tree read, grant access to all collection trees in one write, non-admin sees only granted
collections, view vs edit role gates editing + deleting) · user management
(promote/disable/reset password) · API keys · settings overview (system status
and vault stats) · supervised API restart · display currency · auto-mark-known-good toggle · metadata
export (JSON/CSV) · manual and uploaded backups · reusable remote storage
connection for backups and Library sources · notification channels (add webhook + delete; competing channel drafts and master-switch intents with explicit review/revised save) ·
remote storage loading layout and provider choice at desktop and mobile widths ·
About (running version + changelog) · design customization (metadata visibility,
card-metric slots + reset) · printer add/remove and short-screen provider setup (320px, 390px and landscape; accessible dialog name, reachable actions and keyboard cancellation) · cross-cutting (theme
persistence, health version, routes free of uncaught errors).

Fleet Status queues an uploaded Revision for a fixed destination through the
real backend and Moonraker emulator. The browser observes the print heat up and
cool, reloads to verify job history, and opens Queue and Maintenance selects
with the keyboard.

The Fleet overview shows measured nozzle and bed temperatures and a stopped
part-cooling fan on an idle Moonraker emulator. Enter opens the printer.

Completed printer Jobs can open the queue dialog with the original sliced
Revision, saved plate and destination. The browser confirms the repeat job
and verifies both print runs persist through reload.

`printer-file-history.spec.ts` browses synced Moonraker paths, starts and
deletes selected remote files, then compares recorded and unrecorded durations,
filters outcomes, and opens evidence from the resulting Jobs history.

`printer-library-upload.spec.ts` prepares a saved Revision from Files on a
disposable Moonraker emulator. It verifies the upload-only request, confirmed
remote filename, inspectable inventory entry, and absence of a printer start.

The mock-API browser suite also exercises operator recovery for an active fleet
job whose physical print has disappeared; the real printer contract covers the
automatic emergency-stop reconciliation path.

`util.ts` uploads a model through the real ingest flow; its G-code embeds the
model name so the backend's content-hash dedupe doesn't collapse separate
uploads. `helpers.ts` also exposes `authBundleFor`/`authedContext` to drive a
second browser as a non-admin user.

### Named storage presets

`playwright.storage-presets.config.ts` reuses the real WebDAV setup harness in an
isolated database. `storage-presets/storage-presets.spec.ts` saves a Koofr preset,
reloads its provider identity, probes the source, scans existing G-code and
downloads identical bytes through the linked Artifact. This is transport evidence,
not hosted-account certification. Run `pnpm exec playwright test -c
playwright.storage-presets.config.ts`.

Storage insights: reads real capacity evidence, persists a measurement, and confirms cleanup of a receipt-verified expired staging fixture in the disposable suite database. The file must remain until the confirmation is accepted.
Collection usage: compares readable sizes at desktop and mobile widths and opens the Uncollected Model drilldown using representative display data.
Settings navigation: checks that moving storage and reading storage insights stay discoverable, routine maintenance leads with a quick check, and Similar Models starts with Matches while keeping analysis settings and history in separate tabs on desktop and mobile. Its review flow exercises inline filters, explicit comparison modes and confirmation without changing Model or Artifact identity.

Workspace MCP setup (`workspace-menu.spec.ts`): open the provider chooser from the signed-in Library with the keyboard, then dismiss each menu level in turn.

Member MCP setup (`rbac.spec.ts`): open the provider chooser as a regular member and follow the setup guide in a new tab.
Maintenance: waits for both schedules and backup sources to load, opens both scheduling forms and advanced controls, checks matching mobile form and action widths without horizontal overflow, and saves an audit policy through the real API before reloading it.
Collection storage: keeps the two-column collection list and its container height stable while opening Models in the same area; links to Model details, fits every row above the pager for a 17-model collection on desktop and mobile, and keeps page navigation understandable; empty activity does not add a disclosure.

Native S3 browser delivery has a dedicated fixture and config:
`pnpm exec playwright test --config playwright.delivery.config.ts` (also included
in `pnpm test:e2e:storage`). It starts real SeaweedFS with test-owned TLS, a real
API backed by isolated SQLite, and Vite. Chromium invokes the production
`downloadAuthenticatedFile` helper and checks the saved Unicode filename, exact
bytes, actual provider CORS, omitted app credentials, and zero API body bytes.
Only the test certificate's trust check is relaxed; browser CORS remains enabled.

MCP OAuth sign-in has a production replica:
`pnpm exec playwright test --config playwright.mcp-oauth.config.ts` (also included
in `pnpm test:e2e:real`, and in Deep CI's environment suite). It needs Docker. It
starts the real API with `VAULT_MCP_PUBLIC_URL` set, builds the frontend, and
serves it through the shipped `nginx.conf` and `security-headers.conf` behind a
TLS proxy with a test-owned certificate. Chromium installs the service worker,
then a loopback client discovers the endpoints from the `/mcp` challenge,
registers, signs in, approves or denies consent with one click, exchanges the
code and lists MCP tools. The suite also checks the consent page's single
Content-Security-Policy, the cached shell after consent, and an expired request
shown as the server sent it. Only the certificate's trust check is relaxed,
including the launch flag Chromium needs to register a service worker on it.

- `artifact-cache.spec.ts`: persist cache limits in Settings, explicitly clear idle cache files, then reset to environment defaults.

- `migration/vault-migration.spec.ts` (isolated `playwright.migration.config.ts`): real backup, preflight, online delta ingestion, API restart, recovery/resume, explicit cutover, byte-exact Artifact downloads, Full audit and JSON report. Source cleanup remains disabled during grace. Included in `pnpm test:e2e:real`.

Search clarity: the AI-search flow verifies that Enter preserves the live library filter, explicit AI search opens results, and retrieval explanations stay hidden. Library workflows use visible Library tools beside Filters in the library toolbar, with the same actions wrapping on narrow panes.

AI Search settings: the Settings browser flow waits for loaded AI data, visits guided setup, search types, AI servers and technical options, captures desktop and mobile views, and checks visible choices and horizontal fit.

- ZIP uploads: a failed preparation retains input capacity; Tasks confirms and discards it safely.

`viewer-stl.spec.ts`: an adversarial 3MF displays a persisted memory refusal across browser reloads while its original remains downloadable. A 17 MB STL opens its 3D view automatically, with a visible canvas and enabled screenshot control.

`provenance.spec.ts` imports an actual browser capture, edits its Source metadata,
creates a competing conditional edit, and verifies that the retained draft is
persisted only after reviewing the current source version and explicitly retrying.

`workshop-home.spec.ts` exercises the per-account startup choice, direct Library
links, keyboard navigation to an emulated printer and visibility across sign-ins.

`library-navigation.spec.ts` returns from real Model detail to a paginated Library,
checking entry identity and scroll geometry in desktop grid and mobile list layouts,
including browser Forward/Back. It seeds and cleans up a unique scale fixture. It also
opens a Model and returns, checking that the page keeps one events connection and
sends no further setup probe.

- `sso-settings.spec.ts`: conditional edits across two tabs preserve the losing
  draft and require explicit review before saving against the latest version;
  SSO configuration still persists without returning client secrets.

- `external-libraries.spec.ts`: conditional source activation detects a competing
  configuration edit and requires explicit review before the revised command.
  The main Deep CI browser lane supplies a disposable mounted root, so exact-name
  upload, scanned-STL preview and root re-enrollment contracts all execute. For a
  selected local run, set `PLAYWRIGHT_EXTERNAL_LIBRARY_ROOT` to an existing
  test-owned directory; each case cleans only its own child root.

- `onboarding/first-model.spec.ts`: first-folder activation sends the reviewed
  configuration precondition before source creation and scan.

- `storage/storage-provider.spec.ts`: the WebDAV lifecycle includes a competing
  configuration edit, retained credential draft and explicit conditional retry.

- `printers.spec.ts`: two settings editors detect a stale save, retain the losing
  draft and explicitly save revised changes without replacing untouched settings.

- `production-costing.spec.ts`: normalizes filament spool pricing, configures printer expenses, uses Moonraker print measurements, and verifies saved per-piece estimates and reusable pricing rates.
- `project-profile.spec.ts` checks saved project settings and, with the native converter available, reviews and acknowledges a converted 3MF before download or handoff.
- `profiles.spec.ts` covers selecting a printer model and nozzle, saving the
  operating cost defaults, and reloading custom overrides. Two editors per
  preset kind also recover a conflict while preserving the other editor's notes.

- `browser-pairings.spec.ts`: issue a pairing code, claim it without an account session while the dialog waits, resolve competing browser-name drafts through explicit review, then disconnect the browser.

- `collections.spec.ts`: ancestor heading/bulk renames through browser Back, reload and persisted Recent, retaining the Model and downloadable Artifact. Two tabs edit the same description and the same name: the later save is refused, its draft stays, and only a reviewed save replaces the first one.
- `saved-views.spec.ts`: keyboard save and rename starts in the named field, replaces the selected name, and persists after reload.

- `uploads.spec.ts`: repeated identical STL uploads report the existing Model, retain the destination after reload, and link to the unchanged Model and downloadable bytes.

- `slicer-profiles.spec.ts`: real G-code uploads group repeated filament/printer settings, preserve changed values, and expose source/process details at desktop and mobile widths. Consultation opens without editable fields; the explicit editor and overview fit both widths without horizontal scrolling.

- `resin.spec.ts`: CTB/GOO source upload, persisted print metadata, rendered embedded preview, original-byte download.
- `documents.spec.ts`: a shared PDF opens from a Model and disappears there after a collection-only edit and reload. Collection spreadsheets and binary resin attachments remain downloadable with their original filenames and bytes.

- `model-covers.spec.ts`: source selection, upload, real 3D-view capture, preservation through thumbnail regeneration, and reset to automatic.
- `gcode-plates.spec.ts`: upload sliced 3MF exports with or without meshes, then switch between distinct plate toolpaths in the real viewer.

`inbox-capture.spec.ts`: pairs a browser, interrupts a two-file transfer, resumes only the pending file, imports both Models through review, and verifies revocation denies importer recovery. Provider bytes are controlled; the API, staging and ingestion are real.

- `gcode-plates.spec.ts`: upload sliced 3MF exports with or without meshes, switch plate toolpaths, preview a dense 750-layer revision, and send the selected revision to a printer emulator. Desktop layout cases check that Layers and View controls fit without clipping or overlap in normal and expanded previews and across model tabs. The default render is 1920×1080 with the main navigation collapsed; explicit 1280×720 and 1440×1000 cases reproduce the reported sidebar clipping.

The default Klipper dashboard scenario in `fleet.spec.ts` homes and jogs an axis,
applies an override, then preheats, feeds filament, and cools down. It verifies
the reported position, speed, and extrusion availability from real emulator telemetry.

- `scheduled-start.spec.ts`: queue a print for a chosen time, read its start on the
  queue after reload, then send it with Start now. A second print takes the
  cheapest hour of a tariff and moves when a new revision changes that hour.

`printer-sections.spec.ts` exercises the combined per-printer materials and maintenance
workspace on the Moonraker emulator, persists routing and notes, and verifies
Diagnostics and browser history at the desktop viewport.

- `printer-config.spec.ts` uses the throwaway Moonraker config root to check nested navigation, dirty-draft guards, keyboard save, exact CRLF readback after reload, external-edit review, and read-only files. It switches to reported provider values with an unsaved draft and verifies the same draft can still be saved. It also verifies gutter alignment while paging and scrolling to the end of a long source file with horizontal overflow.

- `farm-lab/printers.spec.ts` exercises Fleet → printer → Files → Jobs against the bundled app and independently provisioned native printers. Each browser upload is checked on the device. The [Farm Lab manual-testing guide](../../../deploy/manual-testing/README.md#opt-in-farm-lab-integration-tests) has the prerequisites, full command and single-printer selector.

`analytics/telemetry.spec.ts` registers an emulated printer, waits for committed
DuckDB samples, and opens a shareable telemetry range in the real printer view.
Run it with `pnpm exec playwright test --config=playwright.analytics.config.ts`.

- `printer-cameras.spec.ts` covers camera setup, fresh frame verification, primary selection, fleet and detail playback, outages, and independent grants with a private Linux Docker camera fixture. Set `VAULT_CAMERA_GATEWAY_URL` to a reachable go2rtc instance to also exercise live MJPEG.
