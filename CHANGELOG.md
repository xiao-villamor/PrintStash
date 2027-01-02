# Changelog

## Unreleased

### Added

- **Spoolman migration.** Preview current and archived rolls directly from
  [your connected server](docs/provider-support.md#switch-from-a-connected-spoolman-server).
  PrintStash checks balances again before switching and transfers verified
  manual feeds and queued plans. Review transferred jobs before releasing them.

- **Stock review.** Record measured grams per roll in one operation. Printer
  clients can follow committed [spool events](docs/provider-support.md#read-local-rolls-from-a-printer-client)
  over an authenticated WebSocket.

- **Live filament usage.** Follow measured grams in Materials or Prometheus
  during single-roll jobs. Printer clients can list local rolls and report
  grams or millimeters through the [inventory API](docs/provider-support.md#read-local-rolls-from-a-printer-client).

- **USB NFC reader.** Open a local roll in Materials with an optional
  [ESP32 and PN532 companion](integrations/esp32-nfc/README.md).
- **Spool database.** Search 10,502 filament variants from 92 manufacturers
  offline in Materials. Select a product to prefill a new roll. Preview and import
  Spoolman JSON to start with existing balances and archived rolls on an
  installation without a saved Spoolman connection.
- **Materials.** Track rolls without Spoolman. Register partly used spools,
  weigh them and review their balance history. Duplicate a roll, print its
  QR label or export stock as CSV. When logging a print, enter the grams
  used to deduct them from a roll. Adding the first roll selects
  [local inventory](docs/provider-support.md#track-spools-locally). Select local rolls for printer
  feeds and queue reservations. Completed, failed and cancelled single-roll jobs deduct measured
  usage when the printer supplies a matching final reading. Record purchase
  prices, dates, lots and custom fields. Diameter and density determine
  how many meters remain. Reuse a filament profile and group stock by
  material, manufacturer or storage location. Administrators can monitor
  stock through a dedicated Prometheus endpoint. Open inventories refresh
  after committed changes. Choose a label size, details and copy count.

## 0.19.0

**Verify a backup before upgrading.** This release migrates the application
database. Stop all API and worker processes and restart them together on the
same image. Going back to 0.18.0 requires the backup. See the
[0.19.0 upgrade notes](UPGRADE.md#0190-notes).

**After updating, PrintStash rebuilds print analytics once.** Some statistics
panels may be unavailable while the rebuild runs. Your print history is preserved.
For older prints without a measured duration or reliable start and finish times,
the history may now show **Not recorded**. Closed receipts stay unchanged.

### Security

- **Container startup.** When PrintStash drops root privileges, programs it starts can no longer gain extra permissions through setuid or file capabilities. Docker builds now use pinned Python, Node.js and nginx base images.

### Added

- **Builds.** Restrict automatic routing to a printer group and keep that choice in saved plans and copies. [Builds](docs/multipart-builds.md#queue-pieces-and-confirm-results)
- **Bulk upload.** Select several G-code files to create a separate Model for each. [Uploads](docs/vault-maintenance-and-capture.md#upload-several-g-code-files)
- **Files you already have.** Uploading a file the Library already holds asks first: use the existing Model, restore it from Trash, or go back. [Uploads](docs/vault-maintenance-and-capture.md#upload-a-file-you-already-have)
- **Drafts of guides.** Leaving a guide with unsaved changes asks whether to save them, and a draft is offered again for 30 days if the browser closed. [Edit a guide](docs/vault-maintenance-and-capture.md#edit-a-guide)
- **Build plans.** Save the pieces per file, the number of prints and the printer for each part of a build, and queue it another day. [Builds](docs/multipart-builds.md#queue-pieces-and-confirm-results)
- **Match renamed parts.** Choose which part to compare when two design versions use different names. [Compare versions](docs/design-versions.md#compare-versions)
- **Filter documents.** Find a guide by its name or by the words inside it, in the folder you have open.
- **Unmarked revisions.** The Library counts and filters Models whose current Revision has no mark yet, apart from **Needs test**.
- **MCP for print farms.** Copy a setup message for Meta Muse on WhatsApp. Give an assistant read-only access, check what needs attention, schedule checks for failed prints, and see which filament is running low. With separate permissions it can inspect a camera image, save a public URL to Pending Imports or schedule a batch after you review the plan. [Connect an assistant](docs/mcp.md#monitor-with-dots-or-grok-bot)
- **Shared guides.** Open a Collection’s instructions from each Model’s Documentation tab. Choose which guides also appear on Models in subcollections. [Collection documents](docs/vault-maintenance-and-capture.md#collection-documents-on-model-pages)
- **Incremental backups.** Keep encrypted snapshots on disk or in S3, verify a date and restore it on another server. Review and confirm each cleanup in Settings → Backups. [Recovery guide](docs/disaster-recovery.md#incremental-backups)
- **Shared pages.** Switch between thumbnails and a list, then open a Model to see its size, files and available actions beside the 3D view. [Sharing](docs/sharing.md)
- **Profile photos.** Add a photo in Settings → My profile. You and your administrators can see it. Remove it to use your initial again.
- **Bambu timelapses.** Save a recording from the memory card with a completed print and download it later from history. [Printer guide](docs/provider-support.md#light-speed-start-options-and-memory-card)
- **Send from your slicer.** The Upload button of OrcaSlicer, PrusaSlicer, Bambu Studio, SuperSlicer and Cura sends G-code to PrintStash. A printer's own address also queues the print, with a key that can only read, upload and print. [Connect a slicer](docs/slicers.md)
- **OrcaSlicer plugin.** A PrintStash tab in OrcaSlicer 2.5.1 or later. Search your library beside the plate, add a Model with Enter, and see which settings printed them well before. Every G-code you export is saved on its Model with its 3MF project, a label and notes. If PrintStash is off, exports wait and are sent later. Tried on Linux only. [Install the plugin](docs/orcaslicer.md)
- **Ready to print.** See the Models a free printer can start now with its loaded filament, in the Library, on Home and through assistants. [Ready to print](docs/ready-to-print.md)
- **Scheduled start.** Queue a print for a set time, or for when electricity is cheapest before a time you choose. The printer is kept free for it. [Choose when a print starts](docs/scheduled-start.md)
- **Finish photo.** PrintStash keeps a camera photo when a print ends, can send it with the notification, and asks whether the print came out well. [Finish photos](docs/cameras.md#photo-when-a-print-ends)
- **Failure alerts.** Get an alert with a photo when a print may be failing. Turn it on in the first setup or in Settings: PrintStash downloads Obico's detection model (about 200 MB) and runs it itself, or asks your own Obico ML server. It never stops the printer. [Set up failure alerts](docs/failure-alerts.md)
- **Share a collection.** Visitors browse it from a link without an account and, if you allow it, ask you for a print. Answer in **Requests**. A new notification event, off by default, tells you when a request arrives. [Sharing](docs/sharing.md)
- **Printer needs you.** A new notification event, off by default, tells you when a print pauses by itself, when a full bed keeps the next print waiting, and when a queued print is put on hold. [Notifications](docs/known-limitations.md#notifications)
- **Telegram bot.** Connect your Telegram with a QR code and get a photo when a print ends, fails or may be failing, with buttons to pause it, say how it came out, release the bed or print it again. Its keys show your printers with their cameras, the queue, past prints and charts of prints, filament, failures and costs. Each person sees and controls only their own printers, in the language they use in PrintStash. [Telegram bot](docs/notifications.md#telegram-bot)
- **Bed label.** Print a QR code for a printer that waits for a clear bed. Whoever takes the part off scans it with a phone, says how it came out and confirms the bed, and the queue goes on. Choose who can open the label and, separately, who sees the finish photo until the bed is clear. Photos are hidden by default. [Bed label](docs/provider-support.md#bed-label)
- **Backups from the start.** Home's setup list turns on nightly backups with one press.
- **Printer discovery.** **Add printer** lists the printers on your network and asks only for the missing password or key. Docker's default network needs an address range or [host networking](docs/deployment.md#printer-discovery-and-host-networking). [Find printers](docs/printer-discovery.md)
- **OctoPrint keys.** Add an OctoPrint by pressing **Allow** in OctoPrint instead of copying an API key.
- **Printer condition.** The printer page shows the print stage, faults, finish time and AMS condition. **Diagnostics** explains why a printer does not connect and creates a report without its identity. [Condition and diagnostics](docs/provider-support.md#condition-and-diagnostics)
- **Why a print stopped.** Elegoo Centauri and UltiMaker printers say what paused or stopped the print. Not tried on a printer.
- **Prusa printers on your network.** **Add printer** finds them. Not tried on a printer.
- **Creality prints made while PrintStash was off.** Stock Creality printers get them back with their result, duration and filament length. Not tried on a printer. [Creality history](docs/provider-support.md#creality)
- **Bambu light, speed and memory card.** Turn the light on, change the print speed, choose bed leveling, timelapse and other start options, assign AMS 2 Pro feeds, and download or delete files on the card. Implemented, not tested on a printer. [Bambu controls](docs/provider-support.md#light-speed-start-options-and-memory-card)
- **Bambu filament in Spoolman.** A print you send to a Bambu Lab printer deducts the slicer's weight from each spool you chose, and a stopped print deducts only what it used. If the AMS moves to a backup tray, PrintStash asks which spool was in it. If consumption write-back is already on, this starts with the update. Not tested on a printer. [How it is worked out](docs/provider-support.md#bambu-lab-printers)
- **Bambu cameras and trays.** Bambu X1, H2, P2S and X2D cameras use the saved connection. They need the go2rtc gateway and LAN live view, and nobody has tried them on a real camera. AMS trays are named A1 to D4.
- **Creality K2, QIDI and Anycubic with Rinkhals.** Add them by name. Change the setup of a Moonraker printer in its Settings and keep its history. Not tried on a printer. [Printer setups](docs/provider-support.md#creality-k2-family)
- **Sending to printers PrintStash only watched.** Allow it in the settings of a Creality K1, Flashforge 5M or 5M Pro, Duet 3 or Raise3D Pro2. Not tried on a printer. [Allow sending](docs/provider-support.md#native-lan-queues)
- **Skip an object.** Leave out one failed part of a Klipper print and finish the rest. Not tried on a printer.
- **Bambu without Developer Mode.** Send a file and start it on the printer's screen. PrintStash links the print to the revision you sent. Not tried on a printer. [Send and start at the printer](docs/provider-support.md#send-a-file-and-start-it-at-the-printer)
- **Bambu lights.** Switch both chamber lights, also without Developer Mode. Not tried on a printer.
- **More material stations.** The printer page shows the slots of a QIDI Box, Creality CFS on stock firmware, Elegoo Canvas, Happy Hare or ACE unit, Snapmaker U1, Flashforge AD5X and Creator 5, and lanes written to Moonraker. Display only, not tried on a printer. [Material and tool state](docs/provider-support.md#material-and-tool-state)
- **Bambu printers with two nozzles.** Both temperatures are shown, and upkeep requests appear under Maintenance instead of as faults. Not tried on a printer.
- **Printer care.** **Maintenance** shows how many print hours are left until each printer needs lubrication, belts or a nozzle, with the most pressing first. You set the intervals. The page also shows what is planned and what was done. [Look after your printers](docs/printer-maintenance.md)
- **`.local` names.** Reach a printer by its `.local` name when PrintStash runs directly on your network.
- **Bark, WeCom, Feishu and DingTalk notifications.** Send print events to these apps besides Webhook, Discord, Telegram and ntfy. [Notifications](docs/notifications.md)
- **MakerWorld China.** The browser extension saves designs from makerworld.com.cn. [Chinese guide](docs/zh-cn.md)
- **Export a set as 3MF.** Export a Multipart Model as one file, with each part named and laid out on your bed ([#1072](https://github.com/xiao-villamor/PrintStash/issues/1072)). [Export a set](docs/multipart-builds.md#export-a-set-as-one-3mf)

### Changed

- **Saved views.** A view opens the screen it was saved on and follows its collection when you rename it. Views saved before this version ask once which collection they mean. [Saved views](docs/vault-maintenance-and-capture.md#saved-views)
- **Importing a ZIP.** The review is kept when you close it, tells apart pieces with the same name and lists the full path of each folder. A ZIP with only guides can be imported. [Archive review](docs/vault-maintenance-and-capture.md#archive-review)
- **Moving to Trash.** PrintStash names the multipart sets that lose parts before you confirm.
- **View-only access.** The Library says that you can only view, instead of offering uploads that would be refused.
- **Another printer after a failure.** PrintStash asks before it sends a file to a different printer from the one where it last failed.
- **Known good.** A Revision marked by a print result says so until someone confirms it.
- **Expenses.** The template picker names templates that start later, and the month's ledger splits what counts already from what is dated later. [Costs](docs/statistics.md)
- **Cost estimate.** Costs read per print and per piece, and other files with a saved estimate are named. [Estimate a print](docs/statistics.md#estimate-a-print)
- **Home.** The Library widget counts Models, multipart sets and all your collections.
- **Storage figures.** Settings says which sizes are recorded and that space on disk is not measured. [What each figure measures](docs/storage-capacity.md#what-each-figure-measures)
- **Library filters.** Find **Ready to print** in **Filters** alongside the other quick filters.
- **Printer tabs.** Open **Energy** for meter readings, plugs, tariffs and alerts. The reminder to clear the bed is shorter.
- **Telegram bot.** Set up the bot and connect chats in **Settings → Telegram bot**. Manage channels and deliveries in **Notifications**.
- **Easier to read.** Text uses three weights and is never smaller than 12 px, words such as "Unavailable" no longer look like figures, and labels are no longer in capitals. Icons share one line thickness, each has one meaning, and those that only decorated a title are gone.
- **Empty screens say what to do.** Builds, Materials, the queue, printers, documents and cost reports show what goes there and the button that starts it.
- **Search.** One row holds the type, filters, sort and view. Choose one type at a time. Saved links with several types still work.
- **Materials.** Spools show the name of their color, and **Running low** lists only the ones to buy.
- **Settings.** Save has one name and one place, and a switch says when it has saved. Trash retention is a choice of 7, 30 or 90 days or Forever. Preview options use plain words.
- **Selected items.** The background alone marks what is selected in the sidebar and in the revision list, without a bar at the side.
- **Library bar.** A list beside the order says whether you see a folder with its subfolders or alone, and Ready and Needs test have the colors of their cards.
- **New multipart set.** The description has room to grow, twelve parts fit at once, and the window keeps its size and its buttons however many you pick. It asks for a name and at least one model.
- **Model activity.** Each print takes one line with how it ended, where and why, and opens the rest when you press it. A revision shows one line for each printer it was printed on.
- **Design versions.** Only the newest version is called latest, and one button compares, naming both versions.
- **Pending Imports.** A page that only the browser extension can save offers the extension instead of a retry that fails again.
- **One window to print.** Sending and queueing use the same fields and the same size from a model, the Library and Printers, and **Add to queue** in Printers takes copies. It proposes a printer that is ready, shows its state, and says beside the button when the print goes or what is missing.
- **Printer cards.** All have the same size and three parts: name, job and a foot with filaments, power and camera. Each state has its color. A printer that cannot be reached says so where its job was, with when it last answered and a button to check the connection.
- **Printer page.** Emergency stop is red and stays on every tab, the heading says how old the last reading is, and the save bar appears only when you have changed something.
- **Klipper dashboard.** Its panels line up and fit on one screen. **Pause** and **Cancel print…** sit at opposite ends, a material preset is marked only when the printer uses its temperatures, and during a print only `M600` can be chosen among the macros.
- **Forms.** Every field name has the same size and the same distance to its box, and text fields and lists share one fill and one edge in the whole app.
- **Queue map.** Names stay at reading size however many printers you have, each print goes by its Model, and a waiting one says which printer it waits for and why. The queue opens in the view you chose last, map or table.
- **Printer history.** It asks how a print came out only for the latest one. Press any print to answer for it.
- **Insights.** Each printer opens with what is wrong and what to do. Its findings are grouped by what they are compared with, and pressing one shows its prints day by day.
- **Cost reports.** Summary, prints, trends and records sit in one row with lots, shipments and expenses, without opening and going back.
- **One figure for each cost.** Filament cost is the same amount on Home, Statistics and Costs, and Total cost adds machine and power. The days start at your midnight on every screen, and money is written one way, such as $607.16.
- **Home and navigation.** Home puts what needs you first, and Statistics is in the side menu. Sign-in errors say what to check.

### Fixed

- **Prints sent from the slicer.** A print you start from OrcaSlicer on a Klipper printer appears on its Model while it prints, on the Revision it used, even if another slice has the same name or PrintStash was off. This also works when Moonraker adds object labels to the file. [Printer files](docs/provider-support.md)
- **Uploads that changed other Models.** Uploading a known file no longer restores a Model from Trash or adds your tags to it without asking. A slicer, which cannot ask, creates another Model.
- **Two people editing a guide.** Saving a new title no longer replaces a paragraph that someone else saved. If both changed the text, you see the two versions and choose. [Edit a guide](docs/vault-maintenance-and-capture.md#edit-a-guide)
- **Accents in searches.** `calibracion` finds `Calibración` in Search, folders and documents. The text index is rebuilt once after the update.
- **Matches in older Revisions.** A search result says when only an older Revision matches, and opens it.
- **Links inside guides.** A table of contents opens its section in the same tab, and Back returns.
- **Library filters.** **Clear all** keeps the open collection, a cleared search no longer comes back, and a list limited to multipart sets shows its filter.
- **Partial imports.** An import with failed files says **Partially completed**, and a retry resumes only those files. Empty files are refused before the upload.
- **Failed previews.** Settings counts files and failed operations apart and lists them by file.
- **Covers.** A Model keeps a valid cover when the file it came from is moved to Trash and restored.
- **Back to your place.** Returning from a Model to a long Library no longer lands two rows away from the card you left.
- **Undo after a move.** Moving Models out of an open folder no longer reloads the Library and removes **Undo** when the server answers slowly.
- **Cost estimates.** The prices and quantities you type stay in place when PrintStash finishes analyzing the G-code. The fields you left empty fill in from the file.
- **Stopping the all-in-one container.** A stop request that arrives while the services start now ends them cleanly.
- **New previews.** A Model opened while its preview was finishing now shows it without a reload.
- **Library while the panel moves.** Opening or closing a side panel keeps the Models you were looking at in view, without a blank moment.
- **Print history.** PrintStash recognizes the last movements after an OctoPrint completion so they do not count as another print. You can find photos from dismissed failure alerts on the corresponding job.
- **Print queue.** Direct starts respect bed release. The queue keeps the selected destination, shows the full batch size and explains maintenance waits and earlier dispatch failures.
- **Statistics.** Completed prints use measured time first, then a reliable start and finish, then the slicer estimate. Time spent waiting to reconnect after a print ends no longer counts as printing. Small filament amounts are easier to compare, and the utilization and maintenance panels handle the full history.
- **Files sent to a printer.** They read **Sent to printer** in the history, not as a print.
- **Cancelled prints.** A print cancelled right after it starts is recorded once. Duplicates already in the history stay there.
- **Silent printers.** When updates stop, the printer page shows the age of the last reading after about 20 seconds during an active or paused print, or two minutes when idle.
- **Exported sets.** The result says how many of the requested pieces are in the 3MF, and its name says when parts are missing.
- **Aligned versions.** Comparing design versions says how far a turned part really moved.
- **Cost reports.** A report opened from a dashboard keeps its dates, time zone, currency and amount after a reload.
- **Lot drafts.** A production lot draft asks before you leave it, and stays open when saving fails.
- **Prints left out.** Statistics says how many prints it leaves out because their printer was removed or their Model is in Trash. [Which records count](docs/statistics.md)
- **Spoolman address.** Saving it after switching the integration on no longer reports a conflict.
- **Shared collections.** Open a Model and return to the collection without a page error in browsers that scroll asynchronously. The sharing dialog names the collection and keeps the switches aligned.
- **Retry in your language.** The Retry button of a failed read is translated on every screen.
- **Printer screens.** Fleet, Home and Status show the filament loaded in Klipper, Snapmaker, Creality and Elegoo stations. A failed print says why in the queue and the history. A printer that takes no jobs says the reason and what to do, and waiting jobs say what they wait for.
- **Prints that end unseen.** A print whose end was missed is closed when the printer begins the next one. Sending the same file twice no longer skips the second print. An Elegoo Centauri print keeps its duration, its failure and a single record. Found with simulated printers of ten brands.
- **Files sent without a start.** A file that was only sent to a printer, or whose upload failed, no longer counts as a print in statistics, filters and model pages. Reports are worked out again once after the update.
- **Notifications after a network cut.** A notification sent while the network was down is tried again later. Before, PrintStash discarded it if it could not look up the address.
- **Bambu Lab.** Model names are correct, a print that cannot start says why, and a cancelled print is recorded as cancelled instead of failed. Without Developer Mode a start is refused before the file is sent.
- **Part fan of a Sovol SV08 or Zero.** PrintStash showed the fan and refused to change its speed.
- **Bambu Lab readings.** The chamber shows its real temperature, or none on models without a sensor, instead of a constant 5 °C, and the upgrade removes that value from past prints. A cancellation that arrives seconds after the failure is no longer announced as a failure, so a failure without a code can take up to 20 seconds to appear. Normal AMS trays can be assigned while an AMS HT is connected. The notice of a paused print has the printer's error code, the A1 is photographed before it moves the bed, and an AMS lite on an A2L goes by its name. None of this has been tried on a printer.
- **Files for another printer.** The queue sends a file only to a printer it was sliced for, and says so while it waits. If you choose another of your printers, PrintStash asks first.
- **Prints started at the printer.** The queue waits for that part too before it starts the next print, when the printer waits for its bed. That includes a print made while PrintStash was off, if the printer keeps a history. Adding a printer now asks about this. [Waiting for the bed](docs/provider-support.md#waiting-for-the-bed)
- **Creality CFS.** The queue no longer starts a file with several filaments on a printer with a CFS, where the wrong slot could feed it.
- **Slow Klipper macros.** Pause, resume and cancel wait up to two minutes for the printer's macro instead of failing early. A second command is refused meanwhile, and a lost answer is shown as not confirmed. [Moonraker](docs/provider-support.md#moonraker--klipper)
- **Starts that did not happen.** A Flashforge start counts only once the printer shows the file printing, an Elegoo start waits until the printer sees the file it just received, and stock Creality printers stay connected and list large file stores. A stock Creality printer with a CFS is never started, because PrintStash cannot choose its slot. None of this has been tried on a printer.
- **Print results.** Each printer's client was checked against recordings that owners of these printers have published. None of these changes has been tried on a printer by us.
  - **Bambu Lab.** A print just sent no longer closes with the result of the previous one, a start that fails before printing is no longer recorded as completed, and the queue keeps the printer reserved until the new print shows.
  - **Bambu Lab after a power cut.** A print that goes on continues its job when the reports prove it is the same print. A print whose IDs arrive late stays one job, and a start the printer gives up on while idle is shown as failed.
  - **Bambu Lab reports.** They take effect in the order the printer sent them, so an older state no longer replaces a newer one.
  - **Klipper.** An emergency stop or heater fault ends the job with Klipper's reason, and nothing starts until Klipper is ready. Restarting Moonraker during a print no longer fails or duplicates the job. A print whose end G-code restarts the firmware is recorded as completed, and one that Moonraker 0.8 lost in a power cut no longer stays open. A print that Creality or Snapmaker firmware resumes after a power cut stays one job.
  - **Prusa.** Prints on a MINI, MK4, XL or CORE One complete the job that started them, and file sync reads folders. Files are listed under their full names.
  - **Prusa ends nobody saw.** A print that ends while PrintStash is disconnected keeps its result when the gap is short, and otherwise says that its outcome is unknown instead of failed. An error at the printer ends its print.
  - **Queue after a failed Bambu print.** The queue goes on, and says when an error at the printer blocks it.
  - **Notifications.** They use the name the queue shows, explain Bambu Lab and Elegoo error codes, and no longer call a print failed when nobody saw it end. [Webhook fields](docs/notifications.md#webhook-fields)
  - **Cost of resumed prints.** A Klipper print that goes on after a power cut is charged once in cost reports and cost lots, with the energy of all its parts. A Bambu print is not charged for the hours it stood still.
  - **Clock changes.** The printer page shows new readings at once after the server's clock is set back.
  - **Silent Elegoo Centauri.** A command without an answer says that it is unconfirmed instead of asking you to repeat it. On a Carbon 2 at rest this takes about 25 seconds instead of 90.
  - **Progress, reasons and names.** The queue and the printer page show the same progress. A failed print shows a readable reason or none, and Bambu prints show their name.
  - **OctoPrint.** Queued jobs wait while its printer is off, and a print in a folder is recorded once.
  - **Elegoo.** A failed print on a Centauri Carbon 2 is no longer recorded as cancelled, and a filament change no longer shows as a pause. A Centauri with too many connections says so.
  - **Elegoo Centauri connections.** Pause, resume, cancel, status checks and most history reads use the connection PrintStash already has open, so they work when the printer accepts no more clients. A cancel the printer does not accept no longer closes the job.
  - **Creality LAN and Duet.** A cancelled print stays one job and ends when the printer has stopped. Duet starts are confirmed and running prints can be cancelled.
  - **UltiMaker.** Pause, resume and cancel work. A print that takes a while to stop is no longer recorded twice.
  - **Raise3D.** A start waits, without uploading, until the printer leaves the screen of its last print.
  - **Flashforge.** The printer stays online in states PrintStash does not know. A cancel is refused when nothing is printing.
- **Printer controls.** Every control answers within 130 seconds, before a proxy with a limit of 150 seconds gives up.
- **PrusaLink files.** Syncing many folders logs in once, and a sync that runs out of time says so.
- **Printer clocks.** Prints are no longer hidden after a printer's clock that ran ahead is corrected. Correcting the clock of a Klipper printer no longer duplicates a print or distorts its duration.
- **Printer cards.** The status stays in the top right corner whether or not the printer has a camera. A printer that reports no filament now says so beside printers that do, instead of leaving most of its card blank, and the filament areas of a row line up.
- The counts above the printer cards sit on one line again, without a doubled border over the last two.
- **Chinese.** Print terms use one word for each concept, and the delivery status of notifications is translated.
- **Unfinished browser captures.** A capture whose review period ended while the server restarted, or whose partial upload was gone from disk, stayed in the Inbox for good: it could not be dismissed, and the files it had already uploaded were never removed from storage. It now expires, and one that was already stuck can be dismissed.
- **Printables packs.** When Printables answers the pack download with an error, PrintStash now downloads the files one by one instead of failing the import.
- **Damaged files.** G-code with an endless or absurd print time, weight or thumbnail size, or padded with zeros by a cut-off copy, no longer fails to read; the unusable figure is left out. The same goes for project files and GLB meshes with broken metadata, and a GLB can no longer declare a negative size to pass the memory limit. G-code metadata is read again in the background after the upgrade.
- **Empty slicer settings.** G-code whose printer name, print time, material or color was left empty no longer takes the next line of the file as the value, such as “Sliced for ; printer_notes =” in **Ready to print**.
- **Record result.** It lists the prints of that revision, so you can mark one as a success or a failure instead of adding it a second time. A print that failed or was cancelled after it started can be marked too, for a part that came out well anyway, and the history keeps what the printer reported. For a print that is not listed, your only printer is already chosen ([#1093](https://github.com/xiao-villamor/PrintStash/issues/1093)). [Did it come out well?](docs/cameras.md#did-it-come-out-well)
- **Results written by hand.** A print you recorded as completed keeps that result. When its finish time was empty, a later report from the printer could change it.
- **Comparing Revisions.** When the print results cannot be loaded, the comparison says so and offers to try again. Before, it looked as if neither file had been printed.
- **Layers below zero.** The G-code preview dropped a layer printed below the bed's zero, and the layer slider then never reached the top of the print.
- **Notification channels.** A channel that had already sent something could not be deleted.
- **Browser extension.** Choosing a theme no longer pushes the popup's header out of view and leaves a blank area below. The same happened in the page panel.

## 0.18.0

**Verify a backup before upgrading.** This release migrates the application
database and updates DBOS to 3.9.0. Stop all API and worker processes and
restart them together on the same image. Going back to 0.17.1 requires the
backup. The all-in-one image must now start as root unless you turn off its
camera gateway. See the [0.18.0 upgrade notes](UPGRADE.md#0180-notes).

### Security

- **Printer file deletion.** An old confirmation could delete a different file if the printer inventory reused an ID. PrintStash now checks the selected file and its PrusaLink storage before deletion. API clients must [send the file's `delete_etag` in `If-Match`](docs/provider-support.md#printer-file-sync).
- **Printer file names.** Sync, print and delete preserve spaces at the ends of file names. OctoPrint lists only files on local storage so an SD card entry cannot select a local file with the same name.
- **Revision access.** An edit or deletion that waited for another change could still go through after an administrator disabled the account or removed its privileges. PrintStash now checks the account and its current access again before writing.
- **Shared Revisions.** A link with a damaged list of selected Revisions could expose every Revision on the Model. These links now return 404. You can still revoke them in the Share dialog, where they appear as **Unavailable**.
- **Open live connections.** Signing out, deactivating an account, resetting its password or removing a printer or collection grant now also ends the live status and event connections that were already open, within five seconds. Before, they kept receiving updates until the page was closed.
- **Development server.** The app, browser extension and viewer pilot now resolve Vite 8.4.4. Reinstall dependencies before starting a development server. [GHSA-p4f5-76q4-ffq7](https://github.com/vitejs/vite/security/advisories/GHSA-p4f5-76q4-ffq7) affects Vite development servers exposed to the network. The static production build does not run that server.

### Added

- **Collapse sets.** A button above the collection tree lists each multipart set once, without repeating its Models beside it. The Library, the tree and its counts follow, and search still finds every part by name. [Multipart sets](docs/multipart-builds.md)
- **[Assistant tools](docs/mcp.md).** Ask for Home’s totals, browse filtered Models and multipart projects, look up collections and Design Versions, or inspect a printer’s Jobs and compare planned and reported spools. An assistant can also prepare a link to change the startup page after you confirm in your browser.
- **Portable dashboards.** Export a Statistics dashboard or your Home layout as a JSON file and import it in another vault. The import page previews the panels and asks which printer or collection to use when it finds no match. [Move a dashboard](docs/statistics.md#move-a-dashboard-to-another-vault)
- **Model documentation you can browse.** Photos show as pictures and documents as a list. Open one and move through the rest with the arrows, the keyboard or the thumbnails beside it. Drop more files anywhere on the tab.
- **Dashboards from an assistant.** Over MCP, an assistant can create and edit your Statistics dashboards, and prepare a Home layout that you preview and save yourself. Authorize the assistant again to grant dashboard access. [Build dashboards](docs/mcp.md#build-dashboards)
- **LAN monitoring.** Add Flashforge, stock Creality, Duet 3 SBC, UltiMaker and Raise3D printers to Fleet to see live prints and record outcomes in Statistics. UltiMaker can also recover missed runs. Connections start in read-only mode. Operators can [enable text G-code queues](docs/provider-support.md#native-lan-queues-beta) for individual supported machines and confirm bed clearance between jobs. [See models and setup](docs/provider-support.md#read-only-lan-integrations).
- **More printer readings.** See the print speed override beside the part cooling fan on the **Telemetry** tab. Bambu and PrusaLink now report this override. PrusaLink, OctoPrint and Elegoo Centauri report remaining time. Centauri also reports layers and part cooling. New Moonraker presets cover Sovol, Snapmaker U1, RatRig and Voron. The U1 follows the active nozzle through tool changes.
- **Filament in Statistics.** Completed Bambu prints use the selected 3MF plate's weight and cost when available. PrusaLink prints can use the slicer's weight from the printer when the Library has none. Statistics counts both as estimates. [How filament totals work](docs/statistics.md#reading-counts-costs-and-missing-values)
- **[Design Versions](docs/design-versions.md).** A Model keeps the history of its design. Upload changed geometry as a new version based on one or more earlier versions, with a name and notes about what changed. Design history shows branches and merges as a graph or a list, **Compare** reads two versions in one table, older first, or measures their geometry changes, with a deviation map in millimetres, a coloured side-by-side view with one camera, an overlay, automatic alignment of re-exported parts and pairing of multi-part versions, and `?version=` links open a specific version. Each version keeps its own Revisions, recommended G-code and print history. Adding a version never changes what the library prints; activating a version does, and a version without G-code is never printed with another version's G-code. Existing share links keep showing the version they were created with, and portable exports carry the whole history. Upgrading gives each existing Model one version holding all of its files. A version added by mistake can be removed while nothing depends on it, which releases its file for the Model it belongs to, and the Model page suggests activating a newer version once it has printed successfully.
- **Charts that move with the time range.** Statistics charts stay on screen and slide to the new dates when the range or step changes, and ranking rows glide to their new place. Charts in Statistics, Home, cost reports and printer history draw themselves in when they first appear. Reduced motion turns all of it off.
- **Assistants can file a sliced design.** Over MCP, an assistant can add G-code to a Model as a new revision and set the Model's source link. Those revisions start as **Needs test**, and only a signed-in person can mark one known good. API keys with **Upload** access can add revisions the same way. [Try it with your library](docs/mcp.md#try-it-with-your-library)
- Dashboards such as Homarr can show how many Models and files are in the library. `GET /api/v1/models/stats/library` accepts a **Read library** API key and returns only the totals the key's account can view. See [Show library totals on a dashboard](docs/dashboards.md).
- **Materials** shows how much filament each spool has left as a gauge beside its weight, with spools at 15% or less marked as low.
- Printer cards show a **Filaments** strip with a tile for each loaded feed: its colour, material, spool and how much is left, with a detail panel to assign or change the spool. Levels come from Spoolman for anyone who can view the printer, or from the printer's own estimate.
- Printer cards show the bound smart outlet under **Power** with its latest power reading.
- **Prepare print** lists the filaments a plate or G-code file needs beside the slots of the chosen printer. It marks a material no slot reports, a different color and a material the printer cannot confirm. The printer's slots are now always visible there. The comparison never picks a slot or blocks a print. [Material and tool state](docs/provider-support.md#material-and-tool-state)
- Creality K2 printers with a CFS show the material and color loaded in each slot. The printer's **Materials** tab and Prepare print list them by unit and position. A slot whose contents the printer cannot confirm reads as unknown. The readings are for reference and never block a print. [Material and tool state](docs/provider-support.md#material-and-tool-state)
- Moonraker printers with a QIDI Box report whether each Box slot holds a spool. The printer's **Materials** tab and Prepare print show the slots. The Materials tab adds the spool number FilaMan recorded for a loaded slot as an unverified reference. [Material and tool state](docs/provider-support.md#material-and-tool-state)
- **Edit connection** on a printer card now lets administrators assign, change or remove the printer's outlet. Saving waits for a valid reading from the last Shelly outlet selected.
- Browser extension users can search files and print profiles, select matching items and see how many selected files are outside the search.
- Choose **Use downloaded file** to attach a model or ZIP directly from the extension's review and keep the selected photos.
- The browser extension previews local covers and keeps file and photo choices when the file picker needs its own window.
- The browser extension can import free MyMiniFactory parts offered to guests and convert AVIF gallery photos to PNG before upload.
- Browser extension: **Group into one multipart model** turns the files you select on a page into one multipart model, with a part for each file and the print profiles of a design as options of one part. It starts checked and remembers your choice. Clear it to import separate models as before. When a design uses its profiles for pieces you need together, such as a base and its lid, check **These profiles are different pieces** and each one becomes a part. The review page in PrintStash has the same option, and the API accepts it as `grouping` on a capture. See [Several files from one page](docs/vault-maintenance-and-capture.md#several-files-from-one-page).
- Browser extension: an import now reads as one screen from the first byte to the end. It keeps the model's picture and name in view, counts the files as PrintStash adds them, and finishes by saying which collection they went to and how many models there are.
- Browser extension: the review step is a one-screen summary with the cover, and **Files** and **Images** open their own pages. Each image has its own **Set cover** button.
- Browser extension: the page panel has the same **Capture**, **History** and **Settings** tabs as the toolbar popup.
- Browser extension: the page button lifts on hover and turns into a close button. The panel starts loading when the pointer reaches the button, so it opens with its content.
- Browser extension: a **Theme** setting chooses System, Light or Dark for the popup and the page panel.
- Browser extension: the popup has a visible edge and rounder corners, and capture history is one list with a status under each title.
- Browser extension: the popup and the page panel keep one size on every tab.
- Browser extension: while an import runs, a progress view replaces the form, with a link to open it in PrintStash without waiting.
- Browser extension: **History** lists the last ten captures sent from this browser on any page and follows the ones still importing.
- **Spool reservations.** Prepare print and the queue show the first plate that needs more filament, the available grams and compatible replacements. A stock hold pauses that job for review. PrintStash rechecks the roll before starting. Making a reservation leaves the Spoolman balance unchanged. [Review stock](docs/provider-support.md#reserve-filament-for-the-queue)
- **[Stateless backend](docs/deployment.md#stateless-backend).** The full API uses durable sessions, request limits, printer observations and upload state. PostgreSQL deployments with shared storage can continue requests across process changes. SQLite keeps its single-process default.
- **Materials.** Administrators can search the connected Spoolman inventory by spool number, material, color, manufacturer or location. Check remaining weight and the last successful read, then find the same spool in Prepare print. Recorded printer feeds appear separately. [Find a spool](docs/provider-support.md#find-a-spool)
- **Printer electricity.** Link Home Assistant sensors to printers, review measured and estimated energy for each print attempt, and set local tariff schedules and optional alerts. Direct Shelly Gen2 and Tasmota MQTT connections are experimental.
- **Production and delivery costs.** Save expense templates, track workshop expenses, and close production lots. Add packaging and postage once per shipment and see the share assigned to each piece. Administrators can review receipts, save dashboard panels and export the breakdown as CSV.
- **Statistics time range.** One picker sets the range for every Statistics tab: last 7, 30, 90 or 365 days, this or last month, this quarter, this year, all history, or any span of days on a calendar. The range stays in the page address. **Time series** filters printers, materials and collections from searchable lists. `GET /api/v1/models/stats/prints` and the printer history routes accept `from` and `to` bounds.
- **Home opens by default.** See prints and imports that need attention, follow running prints, and reopen a recent Model or collection. To start in the Library instead, choose **Library** under **On startup** during setup or in **Settings → Appearance**. Existing choices are preserved.
- **Printer cameras.** Add multiple cameras per printer with a primary view, fresh camera tests, separate camera grants, and a go2rtc gateway for network video protocols and live feeds. The all-in-one image includes the gateway, and the advanced Compose stack runs it as a separate service.
- French (**Français**) and Japanese (**日本語**) interface languages. Choose a language from the workspace menu, the sign-in screen or Settings.
- **Bambu AMS feed assignments.** Choose the physical feeds for a sliced plate in Prepare print, Send, or printer Files. Queued prints stop for review if their assigned feeds change. The plate's filament weights are labeled as slicer estimates.

### Changed

- **A calmer Queue map.** An unassigned job no longer draws a line to every printer. Its rule says how many printers it can use, and selecting the job or a printer shows the possible routes. Lines turn at right angles in the space between columns, and the map fits again when a printer card grows.
- **[Language settings](docs/first-run.md#change-the-language).** Search Settings for a language by its own name to find the language picker. Printer controls, multipart builds and file imports use clearer wording across the five translations. Simplified Chinese now distinguishes a G-code Revision from a Design Version. The spool calculator accepts decimal commas and points. Shorter time labels keep the layer height visible on German library cards.

- **The Model header is quieter.** Favorite sits beside the Model's name, and Edit details moves into **More**, so the header keeps only text commands such as Compare and New version.
- **Share links.** Choose **Load more** in the Share dialog to manage older links. The management API `GET /api/v1/models/{model_id}/shares` now returns the newest 100 links by default. Clients can request 1–200 links with `limit` and pass the last returned ID as `before_id` to continue. The response remains a JSON array.
- **Settings** puts what you come to do first. Sections have plain names, related choices share one save bar, and the search opens the match.
  - **Users** lists everyone with the collections and printers they can use. Open a person to add several collections at once and change what they can do with each collection, printer and camera. Every choice applies immediately.
  - **API & assistants** holds API keys and assistant connections, also for members. Create a key in one dialog that explains each permission and copy it once.
  - **Browser extension** starts with **Add to Chrome** and connects this browser in three steps. A pairing code connects another one, and the page shows when it arrives. The Provider connections and MakerWorld cards are gone; connections saved before keep working.
  - **Backups** opens with the date of the last one, **Upload backup** and **Back up now**. The daily time uses your time zone, and restore, download and details are on each backup.
  - **AI assistants** has a switch, **Let assistants connect**, so an administrator turns MCP on or off and changes its address without editing a server variable or restarting. `VAULT_MCP_PUBLIC_URL` still works until a choice is saved. [Enable MCP on your server](docs/mcp.md#enable-mcp-on-your-server)
  - **Storage**, **Maintenance**, **GPU & rendering** and **Background work** say in everyday words what each option does and what happens to your files. **Background work** has one switch for each choice instead of ten, where seven changed the same setting. The results of a check name the problem and are translated.
  - **Single sign-on** shows the redirect URL to copy, checks your provider before you save and previews the sign-in button.
- **Pricing** moved from Settings to **Profiles**. Each template shows its price for an example cost, and one of them is the default for new estimates.
- The MCP setup links in **Connect MCP** and **AI assistants**, and the guide that connected assistants are given, now open the [web documentation](https://www.printstash.org/en/docs/guides/mcp-clients/) instead of the file on GitHub.
- **Printer integrations** no longer carry a Beta label. Printer pages and **Diagnostics** list what each integration cannot do, and the [compatibility table](README.md#printer-compatibility) names the printers each one works with. The API drops `support_level` from printer capabilities and diagnostics; read `support_notes`, `notes` and `unsupported_actions` instead. Storage providers keep their own label.
- The background engine uses DBOS 3.9.0 (was 3.7.0). On first start it updates the disposable engine database schema, and queued Jobs resume. Stop every API and worker process and restart them together on the same image. DBOS 3.7.0 is not guaranteed to read the migrated engine database: to roll back, stop every process and discard the engine state (the `-dbos` SQLite sibling with its `-wal` and `-shm` files, or the PostgreSQL `dbos` schema) before starting the previous image; Jobs are recorded in the application database and are submitted again. The image's SQLite queue notification patch is regenerated for 3.9.0.
- The full image builds Apache OpenDAL 0.60.0 (Python binding 0.48.0) with Rust 1.100. Building the image yourself needs no new steps.
- The page where you allow an assistant to connect over MCP has a new design and follows your PrintStash language and theme. It shows who is asking, what they can do in your library and on your printers, and when access ends. Expired and blocked requests say what to do next.
- The fleet routing map marks active prints with a stationary dashed line and a steady printer outline. Printing and assigned routes stay distinct with reduced motion enabled.
- **The 3D preview opens sooner, most of all on phones.** Each mesh gets a compact viewer copy, about a tenth of its STL, that downloads alongside the viewer and stays cached until it changes. Shared links use it too. The original file is unchanged, and a server without the native kernels keeps sending the STL. The frontend's Content-Security-Policy now allows `'wasm-unsafe-eval'` so the viewer can decode it; copy that into any proxy that sets its own policy.
- **Pages open sooner on a slow connection.** The browser now asks for the opened screen's code and its language as soon as the page arrives, instead of after the app's main code has downloaded and run. Opening a model from the library on a phone starts its 3D preview while the details panel slides in. The library's card pages, filter counts, model details, collection tree and tags now travel compressed. If your own reverse proxy compresses responses, see [Deployment](docs/deployment.md#https-and-reverse-proxies) for which API responses it may compress.
- **Home** greets you by name with today's date and the size of your library. A new workshop gets a **Set up your workshop** checklist that ticks itself off as models, a printer, filament profiles, a first print and a second account arrive, with a button for each remaining step. A new member gets a short welcome listing the library, search, imports and printers they can reach, and is told when nothing is shared with them yet. Either guide can be put away. Below them, Home is a grid of widgets each account arranges for itself: **Customize** lets you drag a widget anywhere, resize it from its edges or corner, remove it, add others from a dialog that files them by topic and searches their names and descriptions, and restore the default, by pointer or arrow keys, and **Done** keeps the arrangement for your account on every device. Widgets cover recent models, the last collection, attention items, library figures with weekly growth, largest collections and models, pending imports, printers, a clock, the last 30 days of printing, printer utilization, most printed models, printer activity, storage use against free disk space, Spoolman spools drawn as spools in their filament colour and the server's live processor load and memory; the last seven are for administrators. The default arrangement leaves out what the workshop does not have yet, such as printers or recent prints. Rows scale with the page width, so a 2K monitor shows the same Home as a 1080p one, only larger, and each list ends on the last entry that fits instead of scrolling inside its widget.
- **Files** lists the newest version of each source file first, and source file cards no longer repeat the notice that processing is turned off. [#756](https://github.com/xiao-villamor/PrintStash/issues/756)
- **Prepare print** selects the only printer that can take the selected revision, for sending and for the queue, and follows the revision until you change the destination. With several eligible printers you still choose one. [#747](https://github.com/xiao-villamor/PrintStash/issues/747)
- The printer's **Telemetry** tab places the temperature history across the top, then the outlet's power and energy beside its outlet, tariff and alert setup. Each reading shows its latest value above its chart, and charts pick their window from **1h / 24h / 7d** buttons.
- Electricity reads one way everywhere: power in watts with one decimal and energy in kWh to the watt-hour, on the printer, in cost reports and in **Statistics**. Statistics and printer charts share one style, hover card and legend.
- At startup, PrintStash removes access for other host users from its data directories. The `PGID` group keeps its access. The all-in-one image runs its camera gateway as the reserved user `10002`, which cannot read the data. That image must start as root, and `PUID`/`PGID` cannot be `10002`. To run the image as a non-root Docker user, set `VAULT_CAMERA_GATEWAY_URL=` to run without the gateway.
- **Select all matching items** takes seconds instead of minutes in a large library. It shows how many items it has read, can be cancelled, and continues from where it stopped after a lost connection. Up to 250,000 items can be selected at once. If you already have folders selected, the Library spends less time checking which matches those folders cover.

### Fixed

- **Plates of a new 3MF.** The plates and file details of a 3MF you just uploaded no longer stay as pending until you reload when they become ready while the page is opening.
- **Tags in any alphabet.** Tags such as 送人 and 实用 no longer merge into the first one created, and neither do `PLA` and `PLA+`. Before, tagging a Model with one of them added the other, and removing a tag from several Models could take off the wrong one. Names that differ only in case, spaces, hyphens or underscores are still one tag. Tags that already merged keep the name they have.
- **Job names in the queue.** The queue, the Fleet table and map, printer cards and Home now call a print job by its file name in the Library. A name in Chinese, Cyrillic or another alphabet lost those characters, so many jobs read `0.2mm_PLA.gcode`. Printers still receive a plain name that their firmware can store. API clients can read the new `display_name` of a job. `current_job_name` and `next_job_name` in `/api/v1/fleet/summary` now carry this name instead of the delivery name.
- **Smoother dialogs and menus.** Dialogs, menus and the selection bar grow and fade together instead of jumping to full size on the first frame. A photo or PDF attachment starts loading when you point at it and fades in, without a blank panel first.
- Pending Imports keep working when a reboot or remount changes the device number of the staging volume, as ZFS can. Before, PrintStash refused the unchanged files, so they could be neither imported nor dismissed. Startup now proves each file by its SHA-256 and accepts it again. A replaced file is still refused. Deleting stored files and checking local backups no longer depend on that number either. [#1063](https://github.com/xiao-villamor/PrintStash/issues/1063)
- With SQLite, searches find names in Cyrillic, Greek or accented letters in any case. The collection pickers in the app and the browser extension missed them even when the name was typed exactly. This covers collections, Models, multipart models, documents, the Library outliner and cost records. Document and multipart searches now treat `%` and `_` as ordinary characters. [#1064](https://github.com/xiao-villamor/PrintStash/issues/1064)
- **Moonraker status after a Klipper restart.** The printer no longer stays frozen on its last print after Klipper restarts, for example after `FIRMWARE_RESTART` or on a Creality K1C, which restarts it after each print. PrintStash subscribes again as soon as Klipper is ready, and shows the printer as offline if Klipper stays away for a minute. [#1065](https://github.com/xiao-villamor/PrintStash/issues/1065)
- **Prints sent from the slicer find their Revision.** `bracket.gcode` on a printer now matches a stored `bracket.gcode.3mf` when only one Revision has that name, both in the **Files** tab and in imported print history. History also recognizes files inside printer folders and files PrintStash uploaded, and the **Files** tab ignores letter case. [#1066](https://github.com/xiao-villamor/PrintStash/issues/1066)
- **Last 30 days.** The full-width Home widget now fits all six readings and both trend lines without an internal scrollbar.
- **Home.** Opening or closing the sidebar no longer makes widgets slide a second time. Lists adjust to the available space once the sidebar settles.
- **Keyboard shortcuts.** The dialog now scales smoothly as it fades in and out. With reduced motion enabled, it stays at full size.
- **Printer readings and history.** The telemetry chart and [series API](docs/statistics.md#printer-telemetry-series-api) now report half fan speed as 50%. Chamber temperature reaches the chart even when it comes from a chamber heater. The printer heading follows live pauses. Moonraker history sync keeps separate runs whose start times round to the same microsecond.
- Deleting or dismissing a Pending Import no longer fails with `staging_cleanup_failed` on TrueNAS SCALE datasets whose NFSv4 ACL gives new folders group access. PrintStash now makes its private staging, scratch and compute folders owner-only itself instead of refusing them. [#836](https://github.com/xiao-villamor/PrintStash/issues/836)
- **Uploads survive a lost connection.** Model and G-code uploads, one file or many, now wait when the connection drops or the server restarts, and then continue with the part that was in flight. Before, a short Wi-Fi drop failed the file and every file queued behind it. **Notifications** shows that the upload is waiting, and **Cancel upload** works meanwhile and for queued files. ZIP archives still start over. See [Interrupted connections](docs/artifact-uploads.md#interrupted-connections).
- Cancelling an upload whose import had already started no longer deletes the file under that import.
- In the **Library**, pressing **Done** while all matching items are being selected no longer brings the selection back afterwards, and opening another folder no longer leaves **Select all matching items** disabled.
- **Library.** Filtering by print outcome or by similar Models no longer hangs when the library has thousands of Models and prints. The list, the filter counts and the folder tree answer about as fast as without the filter.
- **Statistics → Rankings** and the **Never printed** panel load in libraries with more than 32,766 Models to list. They used to fail.
- **Printer files.** If Moonraker, OctoPrint or PrusaLink returns an incomplete list or conflicting details for the same path, PrintStash keeps the last confirmed inventory and reports the sync failure. A confirmed empty list still clears missing files from the active list. Files with the same name in separate OctoPrint folders keep their distinct paths.
- **Printer configuration.** If Moonraker returns an error or a malformed configuration document, PrintStash reports a failed read without displaying a partial configuration.
- The printer monitor now marks an invalid initial status as offline and retries before showing new readings.
- **Vault audits.** Repairing a missing recommendation now keeps the Revision you chose after the scan. If the repair cannot be recorded, the choice stays unchanged and you can retry the finding.
- Choosing a Revision while someone deletes it now leaves a surviving G-code Revision recommended. If the deletion finishes first, the edit reports that the file is gone.
- Similar Models ignores a cached vector when its Artifact has moved to another Model.
- Sliced 3MF imports keep the other plate details when the estimated print time rounds beyond the supported range.
- **Admin Trash.** Deleting the recommended Revision promotes the newest remaining one. Restoring a Revision keeps your current choice, even if the restored file was once recommended. Restoring the only Revision recommends it automatically.
- **Revisions.** Saving a label, status or note with **Keep current recommendation** preserves the recommended G-code, even if someone chose a different Revision while the editor was open.
- **Visual search.** Indexing now skips work that another worker has taken over and checks for removed or replaced meshes before preparing the encoder.
- **Sharing a Model.** If the list of links fails to load, you can retry it in the dialog. A link you just created stays available to copy during the retry. Revoking that link or switching accounts clears it.
- **Natural language filters.** If you withdraw consent or an administrator disables the feature while a search is waiting to start, PrintStash keeps the original query local.
- **Shared links.** When two people open a link at the same time, both visits now count. Links and Model captures with identical timestamps appear in a consistent order, newest entry first.
- **Similar Models** now checks the parts of each file pair even when other files on the same two Models are identical. Run detection again to check pairs skipped by earlier versions.
- **Bambu LAN** keeps recording a print when the printer sends an invalid plate number, layer number or nozzle diameter. A new print no longer inherits the previous print's counters.
- **Print history** uses the reported print duration when the total duration is invalid. Looking up an identified print in a long history now uses its run ID first.
- When Moonraker identifies a print just after you cancel it, the run identity and filament usage are saved together. After a reconnect, a later start of the same file stays separate from the cancelled print.
- On SQLite, rolling back a search index update now restores the index entries and their progress together, including interrupted rebuilds and cleanup.
- If the GPU runs out of memory while preparing or resizing a preview, the next attempt rebuilds any missing textures and buffers. Incomplete frames stay out of the preview cache.
- Printers with the same name now keep a consistent order. The printer dashboard counts active jobs in the database without loading the complete job history.
- Restoring a local backup now preserves archive and cache receipt times without relying on Python’s deprecated SQLite date adapter.

- **Printer service history.** Maintenance totals now count each displayed printer once, even when its service windows overlap. A retired printer no longer inflates the total. Equal timestamps have a stable order in the maintenance log and schedule.
- **Service dates and manual prints.** New and edited maintenance records and newly logged prints keep the correct instant when the submitted time includes a UTC offset. Older records stay unchanged because their original offsets were lost. A maintenance category or note must contain more than whitespace.
- **Document names.** Creating or renaming a Markdown document with only whitespace now returns 422. A rejected edit leaves the name and body intact.
- **Collection moves.** A destination made of slashes and spaces is rejected before any changes are saved, both for individual Models and for batch moves. An empty destination still moves Models to the root.
- **API clients.** OpenAPI describes validation errors, including the reduced details returned by sensitive settings, and conflicts when creating a print batch.
- **Resumable uploads.** Cancelling an upload during finalization or ingestion now returns a conflict and leaves the staged files available to the active operation.
- **Saved views** reject names made entirely of spaces. A rejected rename leaves the original name and filters intact.
- **API timestamps.** Responses for Models, printers, jobs, saved views, resumable uploads and other resources now include the UTC offset on stored timestamps. Clients can read the original instant in any time zone.
- **Printer history** now records chamber temperatures reported by Bambu LAN and Elegoo Centauri printers, including 0 °C. Earlier gaps remain empty.
- **Printer progress.** Missing or invalid progress from Bambu LAN, Elegoo Centauri, OctoPrint and PrusaLink leaves a gap in history. An unreadable OctoPrint percentage no longer interrupts readings from other printers.
- **Documents.** The list now shows the correct time since your last edit in any time zone, even when an older server omits the UTC offset.
- When you review a conflicting Model edit, an older reply can no longer replace a newer version. A tag created after you close the editor no longer appears in a new draft.
- Building the images from a checkout works again. `docker buildx bake` builds the single container, and [deployment](docs/deployment.md#images-from-a-fork-or-a-local-build) shows how to build every image for your own registry.
- **Statistics → Time series** keeps days without prints on the axis, so the chart runs to the end of the chosen range.
- The **Library** panel on Home draws the columns of earlier weeks, which were invisible.
- **Backups** no longer offers your own backups as unknown files when the data folder is a relative path or a symbolic link.
- **Run history**, notification deliveries, similar-model runs, file checks and storage measurements show your local time. They showed the server's UTC time as if it were yours.
- Browser extension: double-clicking **Import** no longer cancels the import. **Cancel import** takes that button's place, and the second click used to land on it.
- Browser extension: the highlight around **Import** and the other buttons is no longer cut off at the edge of the panel.
- Browser extension: the review shows the whole **Collection** field above **Import** instead of cutting it in half. The rest of a longer form fades out at the edge.
- Browser extension: when a site's files can't be read, the message points to **Choose file** in the same panel instead of Pending Imports.
- Browser extension: popular MakerWorld designs import. The extension used to refuse a listing over 512 KB or with more than 64 profiles, and one with "<" in a profile title.
- Browser extension: a MakerWorld profile titled "Grip v2.1" or "P1/X1 plate" keeps its name and downloads as a 3MF file. It used to lose its extension, or be saved under a number.
- Browser extension: a design MakerWorld shows translated is saved with the title and profile names you see on the page, not the original ones.
- Browser extension: when MakerWorld wants to check that you are human, the message says so. It used to say the download was not authorized.
- Browser extension: MakerWorld imports keep the design's description, with its assembly and printing notes, like the other sites do.
- 3MF project settings are read from MakerWorld files with a long description, or with attached pictures whose names differ only in capitals. PrintStash used to refuse them. Files already in your library are read again in the background after the update.
- Browser extension: the list of print profiles leads with the printer and shows the print time in hours and minutes.
- A model imported from a MakerWorld or Creality Cloud print profile takes the page's title instead of the profile's settings, such as "0.2mm layer, 3 walls". When you import several profiles, each adds its own name to the title. Models already in your library keep their names.
- Browser extension: opening the panel no longer flashes the connection form or a form that disappears once PrintStash says it already has the model. Reviewing the files no longer moves the fields below them, and **Escape** on the files or images page returns to the summary instead of closing the panel.
- **Creality Print plates.** Projects for printers such as the SPARKX i7, K1 and K2 can now show each plate when Creality Print saved them with wider spacing between plates. PrintStash used to mark those plates as not verified, or cut off part of the model on the lower rows. Files already in your library are read again in the background after the update.
- **3MF plates.** Projects from Bambu Studio, OrcaSlicer and Creality Print whose objects stand away from their own origin or hang over a plate's edge now offer their plates. When PrintStash cannot confirm what is on each plate, it shows the slicer's saved previews as not verified and says what to check, instead of a generic failure. Unreadable plate or project data no longer offers a retry that cannot succeed. Existing 3MF files are read again in the background after the update, and their plates return as each one finishes. ([#901](https://github.com/xiao-villamor/PrintStash/issues/901))
- **Moonraker printers.** Changing the active spool no longer marks a running print as failed or sends a failure notification. PrintStash now waits for the printer to report that it is idle; spool, temperature and history updates alone cannot end a print. ([#867](https://github.com/xiao-villamor/PrintStash/issues/867))
- **Similar Models.** Opening the matches of a Model no longer fails after an update while an analysis started by the previous version is still pending.
- **Elegoo Centauri Carbon and Carbon 2.** A lost start reply now keeps the printer reserved even after it becomes idle. Check the printer and resolve the outcome before retrying. This prevents a second start after a lost acknowledgement.
- **OctoPrint and PrusaLink.** If the printer may have received a start command but its reply is lost, redirected or unreadable, PrintStash now keeps the printer reserved. Check the printer before resolving the outcome in the queue. Retrying an earlier transport failure could start the same print again.
- **Trash.** Restoring a Model or document whose collection was deleted in the meantime now returns it to the library root, also when the same file is uploaded or imported again. Previously, it stayed attached to the deleted collection, and that collection could no longer be purged.
- **Fleet queue.** When a printer goes idle and its running print has disappeared, the next queued job is now checked at once. Previously, it could wait up to 30 seconds. The lost print stays failed, and held jobs stay on hold.
- **Fleet queue.** A queued job no longer goes to a printer that was just sent a print directly and has not reported it yet. The printer counts as busy during the upload and for one minute after it accepts the start.
- **Send to printer.** If a revision is deleted while PrintStash checks its file, the send now answers that the revision is no longer available. Nothing reaches the printer and no job is recorded. Previously, a permanent deletion at that moment ended in a server error.
- **Fleet queue.** If the printer accepts a start but PrintStash cannot save the confirmation, the queue keeps the printer reserved and blocks retries until the outcome is resolved. Previously, retrying could start a second print.
- **Backups.** New backups record the size and digest of their database, so a copy whose database was replaced is refused even where no receipt exists. Older backups stay valid. Verification also refuses telemetry that a restore could not read, and no longer leaves temporary database files behind.
- Vault cleanup now leaves pending remote backup deletions for the backup service to retry. Previously, cleanup could block a retry by checking the backup against the Vault’s storage provider.
- Vault audits list remote backup deletions that 0.15.0 to 0.17.1 stopped by mistake. An administrator can retry each one; PrintStash shows which copy it is, deletes only the exact version it can still prove, and keeps it if another backup may use it. [Recover a stopped deletion](docs/disaster-recovery.md#backup-deletions-stopped-by-an-earlier-release)
- **Recreate all images** in Settings stops submitting requests when the account changes. Late notifications stay out of the next session. Background work refreshes even if the server accepts the angle views and then rejects the thumbnail request.
- **Tags.** Deleting a tag now needs edit access to everything that uses it, including items in Trash, or an administrator. Creating one needs edit access to at least one collection. Previously, any signed-in account could delete a tag from the whole library. The page says why a tag was refused.
- **Collection tags.** The first click after adding a tag to a collection is no longer lost. The hint of the **New tag** field now stands beside it, and leaving the empty field no longer moves the page under the pointer.
- **Model tags.** A Model page now lists only its saved tags. If adding or removing a tag was refused or could not be confirmed, the page names the unsaved change and offers **Retry** and **Use saved tags**. Previously, it showed the change as if it had been saved until the page was loaded again.
- **Similar Models.** On SQLite, a decision about two similar Models by anyone but an administrator is now saved with its record and confirmed. Previously it was saved but answered that the Models had changed.
- **Multipart models.** A part that lists a Model with a zero or negative number is refused as an invalid request instead of ending in a server error.
- **Start a print.** When the start of a file stored only on the printer is refused because of its filament assignment, PrintStash no longer leaves an empty placeholder Model and file behind.
- **API description.** The published OpenAPI document now states the real answers of permanently deleting an item as an administrator (204) and of the single sign-on redirects (302).
- Rotating a phone while the library is still scrolling keeps the focused card on screen.
- A swipe over a 3D preview scrolls the page while the model is still loading. Previously the preview captured the swipe until it finished.
- **Backups.** Restoring on a server that does not have the encryption key of the backup no longer leaves a server that cannot start. Library data and the files in the backup come back, and PrintStash lists the credentials to enter again. With or without the key, a restore no longer sends secrets from environment variables to an address that only the backup names: the service stays disconnected and is in the list. Settings now says how to keep the key.
- Destructive confirmation buttons are high-contrast again in both themes, including on hover.
- Backup verification, upload, adoption and restore now refuse the same damaged archives. A wrong checksum, a cut-off end or extra data after the archive used to pass, and some damage stopped a Vault audit before it reached the remaining backups.
- Uploading a damaged backup, or one from an installation that keeps its files somewhere else, now explains why it was refused instead of showing an error code.
- A backup that changed after PrintStash took ownership of it now fails verification, and its last verified time stays at the last good check.
- Backup archives that contain printer telemetry can now be uploaded.
- **Fleet queue.** If the reply to **Add to queue** is lost, choosing it again no longer adds the job or the batch twice. `POST /api/v1/fleet/batches` accepts an `Idempotency-Key`, like the single job.
- **Library tree.** Renaming, moving, deleting, restoring or importing a Model from any page now updates the tree at once, also in other open tabs. Before, it could keep the old name or a deleted Model until you reloaded the page.
- If the reply to a change of a Model's name, description, tags, collection or favorite is lost, the page now shows what PrintStash stored and says that the save was not confirmed. Before, it kept the old values until you reloaded it.
- **Documents.** Adding, editing or deleting a document now also updates its lists in other open tabs, and a change whose reply is lost shows what PrintStash stored.
- **Local HTTP installations.** Confirming a physical build result and comparing similar Models relied on a browser feature that is missing when PrintStash is opened over plain HTTP by its network address. They no longer need it.
- Backup verification now flags incomplete storage metadata, duplicate destination keys and undeclared files before recovery. Restore now also rejects version 3 entries missing `provider` and version 2 manifests missing `file_count`. PrintStash still reads numeric and text version numbers.
- **WebDAV.** Concurrent uploads from the same PrintStash installation now take turns publishing to the same destination. The second upload reports a conflict when the first one succeeds.
- **Browser extension.** A paired browser can send a downloaded file to PrintStash again. On installations that use SQLite, the default, the upload failed with a server error in 0.14.0 to 0.17.1.
- **Vault audits.** Repairing the missing metadata of a file in an external library works again on installations that use SQLite. In 0.15.0 to 0.17.1 the repair failed with a server error after holding up other changes for 30 seconds.
- **Local storage.** Cleanup and replacement now check file contents even when a rewrite leaves the size and timestamp unchanged. Older files without a recorded content hash are kept if ownership cannot be verified.
- **Collections.** Two people editing the same Collection no longer overwrite each other. If its name, description or tags changed after you started editing, PrintStash refuses the save, keeps your draft and lets you review the latest version first. API clients can send the Collection's `ETag` as `If-Match`; requests without it still work as before.
- **Emergency stop.** The printer page now always sends a stop you confirm, also when it has lost its live connection. If the stop is not confirmed within ten seconds, the error stays open until you close it or choose **Retry**. Previously, the stop could be dropped without a word. When the connection is lost, controls that depend on the state of the printer are withheld until it reports again.
- **Printer files.** Starting a known upload now checks its linked Revision even when the request omits the Revision ID. A conflicting ID can no longer attribute the print to another Revision.
- **Moonraker.** When the printer may have received a start command but its reply was lost or the server returned an error, PrintStash keeps the printer reserved until the outcome is known. This also protects jobs without a verified spool selection.
- **Library.** If the browser saved a collection path with invalid Unicode, the PrintStash logo now opens the Library root and keeps your last tab.
- **3D viewer.** If you close or replace the preview while a screenshot is being encoded, PrintStash now discards the old image.
- **Preview G-code** no longer shows an old toolpath when you switch Revisions and quickly return. A change to processing settings also cancels pending work before the viewer reloads.
- Restoring a backup no longer starts prints that may already have finished. Queued jobs come back on hold until an operator chooses **Release**, and an upload the backup caught halfway asks for its outcome. [The restored print queue](docs/disaster-recovery.md#the-restored-print-queue-is-held)
- If PrintStash stops during a restore, or the disk fills up, you can now repeat the restore of the same backup once it runs again or has room. If a full disk stopped it before its first file, another backup works too. Previously the installation could stay in restore maintenance and refuse every retry. A recovery record with damaged contents still needs manual attention. [Restore from a backup](docs/disaster-recovery.md#restore-from-a-backup)
- **Installations from source.** With an older SQLite, such as 3.45 or 3.46, a new installation no longer risks a **Home** page that reads every failed print. The order in which the database indexes were created decided it, and that order is now always the same. The Docker images were not affected.
- PrintStash now removes the temporary copy of the library that an interrupted restore left in the backup folder when it starts again.
- Retrying an interrupted restore now removes the partial file the first attempt left in the library folder.
- The audit log now records a restore as complete when only its recovery record was left to remove.
- A restore can be finished when SQLite reported an error although the restored database was already in place, and PrintStash stopped before removing the restore record. Restores left that way by 0.17.1 or earlier can be finished too.
- **Manage saved views** now opens the menu when you return to the Library from another page. Going back and forward leaves it closed.
- **Library.** Opening a New collection link now focuses the name field and keeps the selected filters as the collection loads. Closing the dialog and returning through browser history leaves it closed.
- Restoring a backup no longer brings back access that was taken away after it was made. Everyone signs in again, and API keys, paired browsers, MCP assistants and share links survive only if they still worked just before the restore. On a new installation they all have to be created again. [Everyone signs in again](docs/disaster-recovery.md#everyone-signs-in-again) lists what to review.
- **Print queue.** When a printer repeats the result of an earlier print of the same file, the job you just sent stays open and keeps its printer reserved. PrintStash now asks the printer for its last print before each start. Moonraker, Bambu, PrusaLink and Elegoo Centauri identify that print, so a wrong printer clock does not matter. OctoPrint only gives its state and file name, so PrintStash ignores a repeated result only until OctoPrint accepts the start.
- **Multipart models.** Any part of a set can now be removed. Before, removing a part that was not the last one, or merging it into an earlier part, ended in a server error and saved nothing.
- **Documents.** If the reply to saving a new document is lost, saving it again no longer creates a second one. `POST /api/v1/documents` accepts an `Idempotency-Key`, like the print queue.
- **Print history.** A print whose start reply was lost is no longer also recorded as a print started outside PrintStash, so it counts once. A result that follows a job you closed by hand is now recorded.
- **Printer history sync.** Importing an earlier print of the same file no longer completes a job whose start has no answer yet or frees its printer. A Moonraker print with a verified spool now gets its outcome when the printer's clock is wrong, and a clock ahead of the print no longer stops the history of that printer from being read.
- **Resolve in the print queue.** A job whose start the printer has not answered can no longer be closed by hand, because that let a second print go to the same printer. The message says what to do: check the printer and, if no answer arrives within 30 minutes, use **Resolve print outcome** in **Recent**. An administrator can close a job whose printer was deleted through the API.
- **Long uploads to a printer.** An upload that outlives its 30-minute reservation and then fails no longer closes the retry you started in the meantime.
- **HTTPS reverse proxies.** PrintStash now recognises an HTTPS visit when a chain of proxies sends `X-Forwarded-Proto: https, http`, and on image searches. Unknown values fall back to the scheme of the direct connection.
- Revoking access while PrintStash checks a printer or uploads a file now stops the next command even without a verified spool selection. Files already uploaded remain in the printer inventory.
- Moving a Revision to the trash during a printer status check now stops the pending upload or start. If the printer has already accepted the file, PrintStash keeps it in the printer inventory and checks the Revision again before starting the print.
- PrintStash now refuses to start a file on the printer when the selected library Revision is already in the trash.
- **Prepare print** keeps your chosen Revision, plate and printer when the library refreshes. If the Revision disappears, you must choose another before sending or queueing the job.
- Sending a Revision already in the trash now stops before contacting the printer, even when the Model is still active and the Revision’s bytes remain in storage.
- The G-code preview now reports a loading error if the parser sends an unreadable reply, so the preview can leave the loading state.
- The OpenAPI document now describes the public Model and file fields returned by `GET /api/v1/share/{token}`, including when the compact mesh URL can be omitted.
- OpenAPI now describes the Similar Models candidate list and detail responses, including the alignment matrix and how a missing source appears in a comparison.
- Importing a Printables ZIP through the browser extension keeps its STL files together on one Model with a shared publication gallery. Each STL remains available to download.
- **Starting a print.** A start no longer replaces a print that is paused on a Moonraker printer, and Elegoo printers get the same protection. On OctoPrint and PrusaLink, which refuse such a start themselves, the job no longer fails. **Send now** and **Files** say why the start is not offered, and queued jobs wait for the current print and show the reason. A Moonraker or Elegoo printer that does not answer receives no start. PrusaLink printers that need attention and Elegoo printers that are preparing a print also count as busy. See [Starting while a print is running or paused](docs/provider-support.md#starting-while-a-print-is-running-or-paused).
- Photos saved by the browser extension appear again on Model cards, in the expanded gallery and in the inspector’s Images tab.
- **Phones and tablets** keep navigation, search and page actions within reach, even in landscape or with the library tree open. Home, model details, printer history and reports adapt to the space available. On phones, **Home** is first in the bottom bar, **Search** is available from the top bar and administrators can open **Materials** from **More**.
- **3D and G-code previews** load when the bundled stylesheet uses shorthand colours. On shared models, long filenames sit below the preview so you can still rotate the model and switch layers.
- **Upgrades from v0.12.** **Home** now says when new uploads are blocked because a storage folder is waiting for confirmation, links administrators to **Settings → Storage**, and asks for the restart afterwards. A refused upload names the storage as the cause. Previously, Home said nothing needed attention and the upload failed with an internal code.
- **Print history.** Permanently deleting a finished print's file, or removing the print from history, while the printer still shows it as complete no longer brings the print back or stops PrintStash from following that printer for up to five minutes. Reading a printer's own history no longer gets stuck on such a print, so later prints are recorded.
- **Moonraker queue.** When the printer turns out to be running a different print from the one PrintStash sent, the sent print now always returns to waiting for its start. In some cases it stayed shown as printing.
- **Cancelling a print.** A print you cancel in PrintStash now keeps the filament and the time it had used, and its cost follows them. Previously PrintStash closed the print before the printer reported them. No spool is charged for a cancelled print, as before.
- **Known good.** A print sent from the Library that ends well now marks its revision even when PrintStash learns the end from the printer's history, for example because the reply to the start was lost. An open Model page shows the mark without being loaded again. A print that PrintStash did not send no longer marks a revision when it is read from the printer's history. Revisions marked that way before keep their mark.
- **Moonraker.** Starting the same file again at the printer no longer records the new print as completed, with the time of the one before it, while it is still running. Each print keeps its own outcome, time and filament.
- **Require operator release.** The next queued print now also waits for the bed release when you resolve an uncertain start as **Printed**, when PrintStash learns from the printer's history that a print finished, when a running print vanishes, for example after a power cut, and when a print fails or is cancelled. Retrying a print waits for the release too. Previously the next print could start on a bed that was still occupied.
- **Statistics** keeps the cost report period separate from the dashboard date range. You can open the affected records from the cost checklist and tap a failure day or an hourly utilization cell to see the details.
- **Library export.** The archive of a library can now be imported when a Model has only some of the files of its source page, for example because you did not import them all or moved one to Trash. Previously, the import refused the whole archive. Libraries with resin print files (`.ctb`, `.goo`) can be imported too. If you keep an archive as a backup, export it again.
- **Library import.** Importing a library archive on SQLite no longer fails with "database is locked" when it brings several source images, or a source image together with print history. If an earlier import stopped this way, import the same archive again to complete the library.
- **Source images.** If a source image failed while it was being saved, you can now import the archive again or upload a new cover. Previously, every new attempt could be refused.
- **Library import.** Importing an archive again no longer stops halfway when one of its captured files is in Trash or already belongs to another Model. The file is imported, and the source record you already have stays where it is.
- **Library import.** Importing an archive whose Model is in Trash restores that Model, as uploading the same file does. It keeps your name, description and collection, and takes the source images and part options from the archive. Previously, the import stopped halfway.
- **Library import.** An archive in which one Model has the same page captured twice, with and without its item number, no longer stops at the source images. The two sources become one and keep their images.
- **Uploads.** An upload that fails, for example because the disk is full, no longer leaves a Model without files in the library.
- **Interrupted uploads.** An upload or import whose server stopped just as its file entered the library now finishes after the restart. Before, it could fail for good and leave a Model without files.
- **Previews and metadata.** If the server stops while it is producing a preview or reading a file, it now finishes that work as soon as it starts again. Before, the Model page could say it was still preparing them for an hour.
- **Background work.** Work that a stopped server was starting no longer waits several minutes, or without end, to run after the restart.
- **Print settings.** While a new G-code file is still being read, the Model page says so instead of saying that its settings are not in the file.
- **Library import.** An archive from an old release no longer replaces the parts of a multipart model you made yourself under the name PrintStash reserves for imported parts. The imported parts get their own multipart model.
- A collection tree that cannot load says so in one quiet line inside the tree, followed by a **Retry** link that shows a spinner while it runs.
- Materials opens immediately after first-run account creation without requiring an account verification retry.
- Choosing a cover from **Edit Model details** and then pressing **Save changes** saves the draft instead of reporting that the Model changed elsewhere. The drawer now says that a cover change is saved right away. An edit made by someone else before the cover change is still reported. [#816](https://github.com/xiao-villamor/PrintStash/issues/816)
- Collections whose different names share a URL segment, such as Cyrillic or Chinese names, can be created, renamed and moved beside each other. This includes a typed path such as `Workshop/工具`. Creating a collection no longer restores a trashed collection with a different name, and moving a collection keeps its URL when it is free. Imports, model edits and uploads that name a collection by path find it by name or by URL segment, so they no longer file a model into a different collection that shares the segment. [#785](https://github.com/xiao-villamor/PrintStash/issues/785)
- Renaming or moving a collection onto a name or path that a trashed collection still holds, directly or through one of its subfolders, is refused with an explanation instead of failing with a server error, and nothing changes. Renaming and moving folders, alone or several at once, now say why the server refused them. [#809](https://github.com/xiao-villamor/PrintStash/issues/809)
- Deleted collections appear in **Trash** for the people who administer them, with **Restore** and **Delete**. Restoring brings back the subfolders deleted with it. A restore is refused while its parent folder is in Trash or a folder beside it has the same name. Permanently deleting a collection no longer fails with a server error when a dismissed or finished Pending Import targeted it. While an active import, a model, a document or an External Library still uses the collection, the deletion is refused and says why. Automatic cleanup skips such a collection instead of stopping. Deleting a folder no longer strands its documents where no list shows them: a plain delete is refused while the folder holds a document, and deleting a folder with its contents moves its documents to Trash along with its models. [#815](https://github.com/xiao-villamor/PrintStash/issues/815)
- Connecting an MCP client such as Claude Code now reaches the sign-in and consent pages in a browser that has opened PrintStash before. Pages the server redirects or answers with an error now appear as sent instead of as "Page not found". [#810](https://github.com/xiao-villamor/PrintStash/issues/810)
- With the bundled frontend image, one click on **Allow access** now returns MCP clients that sign in on `localhost`, such as Claude Code and Codex, to the client. Previously the browser blocked the redirect and a second click reported an expired request. [#812](https://github.com/xiao-villamor/PrintStash/issues/812)
- On a phone-width screen, a long translated action in a Settings card, such as the French backup actions, wraps inside the card instead of spilling past its edge.
- The printer page reconnects its live updates after the server was briefly unreachable, instead of staying on **Reconnecting…**.
- After a restart, PrintStash reuses printer readings it already saved. Missed intervals stay empty so a later reading cannot appear at the wrong time.
- Signing in and out in Chrome on Android no longer waits about a minute. The browser keeps library thumbnails for a day for each account, so the next person on a shared browser never sees your pictures and removed access takes effect within a day.
- The browser extension follows the selected print profile when you switch profiles on a model page. It asks you to choose if the requested file is unavailable.
- The extension finds additional print settings on Creality Cloud, recognizes Cults links with underscores and lists printable files alongside source projects on Thingiverse and MyMiniFactory.
- The extension recognizes translated Cults pages, keeps the displayed title and finds earlier imports across languages. For a Cults model that requires manual attachment, you can choose which photos to include.
- Thangs models with a display title for the part now show the original filename. The image picker excludes unrelated photos on Thangs, includes more photos from Cults and Creality Cloud and removes duplicate sizes on MyMiniFactory.
- Attaching a downloaded file after an automatic download fails keeps the selected photos and cover. Collection suggestions stay visible above the action button.
- Declining photo access keeps your attached file and photo selections ready to retry. The extension points to the available action when a browser permission is missing.
- Enabling the panel for one site now works when Chrome closes the popup to ask for permission. Model titles keep words such as “Support Free” and omit marketplace slogans.
- The extension shows which model needs review and opens its existing Pending Import. Changing **Review before importing** updates other open panels.
- When you import from the toolbar or a separate window, an open panel for the same model shows the result. **Import again** starts a fresh review.
- Returning to a model page after finishing a review in PrintStash refreshes the panel and its open history.
- Browser extension: moving to another model without reloading the page opens a fresh panel. The panel used to keep the previous model, and an attached file was saved under it.
- Browser extension: files the server received are no longer discarded when its reply gets lost.
- Replacing or removing the browser extension's connection clears its local history and stops other windows from using the old connection. Reopening a model's panel picks up the new connection.
- The browser extension can list up to 5,000 files on a Printables publication, 100 at a time. You can choose up to 64 files or use a ZIP when available. Above 500 files the extension asks you to check the server's archive limit before choosing the ZIP.
- Browser extension: the cross on the page button is centred.
- Browser extension: when the server is down or silent, the popup stops after 10 seconds and offers **Try again** instead of loading for minutes.
- Browser extension: **Stop waiting** during an import no longer reports it as cancelled, and a server that never answers no longer leaves **Import** disabled.
- **Moonraker spool numbers.** A reported number can refer to a different Spoolman server. PrintStash now shows it as an unverified reference in printer details, Activity and Queue again. Material checks and automatic routing no longer infer a physical spool from that number.
- **Printer feeds.** Changing one feed preserves other tool assignments and manual records hidden by a current printer report. An unchanged heartbeat no longer interrupts edits. PrintStash still warns you about concurrent edits and changes reported by the printer. Switching Spoolman servers preserves recorded spool details even when the new server reuses a number.
- On Linux, PrintStash no longer rejects a mesh job at startup when the first memory reading belongs to the parent process.
- **Spoolman consumption.** PrintStash now checks the individual Moonraker printer before deducting material. A missing setting or a timeout can no longer authorize a second deduction. Administrators can check tracking under **Materials & maintenance** and reconcile uncertain records in **Settings → Spoolman**. The old force override no longer applies. [Configuration and recovery](docs/provider-support.md#spoolman-consumption)
- Statistics now averages filament cost over completed prints with a recorded cost in both the Overview and the printer table. Dashboard panels label filament costs explicitly and distinguish missing costs from zero.
- Printer telemetry shows the time covered in each chart interval when you zoom in or change the sampling rate.
- A Bambu start uses fresh printer status, refuses to start while slicing, and avoids replaying a start if the MQTT connection drops. The queue keeps an uncertain start visible for operator resolution.
- 3MF conversions identify the slicer that saved a project and refuse conflicting signatures. Review what the target slicer may change before downloading a conversion or opening it in a slicer.
- Multipart Model details are beside the parts list when the editor has room, and long part lists stay within the editor's scroll area. ([#784](https://github.com/xiao-villamor/PrintStash/issues/784))
- Tag suggestions include Multipart Models in their counts, and searching for a Multipart Model's tag finds the set. ([#783](https://github.com/xiao-villamor/PrintStash/issues/783))
- **Storage migration.** Trying to recover a migration that does not exist, or while files are still being read, no longer leaves the library read-only.
- **Spoolman.** An address with an invalid port is refused before it is saved. If one was already saved, you can open the settings and correct it.
- A printer address with an invalid port now shows as a printer connection error instead of a server error. A print whose request could not be sent is no longer held as an unknown outcome.
- **Maintenance.** You can change only the start or the end of a maintenance window. Clearing the date, category or note of a maintenance record is refused with a clear reason.
- Backup storage connections that hold no backups can be deleted on the lite image, which does not include OpenDAL.
- **Collections.** A collection can no longer be created in or moved into one that is in the trash, which blocked emptying it. The same applies to new documents. Collection previews also work for deeply nested folders.
- API requests with a number wider than 64 bits now get a 422 response instead of a server error.

### Performance

- **Print queue.** A queue with hundreds of waiting jobs stays responsive while active prints report progress. On SQLite, members with access to several printers load the queue faster when the print history is long.
- **Long Pending Imports lists.** Typing a source URL or selecting a file no longer redraws every item in the list.
- **Many user accounts.** Typing a new user's details or a replacement password no longer redraws the whole list of people.
- **Comparing Revisions.** Print results for the compared files use less memory when a Model has thousands of prints.
- **Large G-code previews.** PrintStash sends plain-text G-code to the viewer in small chunks, so a slow connection no longer keeps the whole file in memory.
- **Design Versions.** Comparing meshes is faster on flat faces and uses fewer temporary objects when splitting long edges. The bundled proxy compresses long design histories for faster downloads. Activating a version with many Revisions uses less memory to choose its thumbnail. Importing a portable archive checks long histories faster.
- **Library filters.** Administrators can find Models with a rare Revision status faster when filtering the whole Library by that status alone.
- **G-code preview.** When you select an earlier layer, the viewer skips drawing extrusions above it. This saves the most work near the start of a large print.
- **Trash.** Creating a preview is faster when many Models have expired. PrintStash counts every eligible item but checks file sizes and storage keys only for Models it reaches while filling the batch. It also uses less memory, because it no longer loads every expired Model.
- **Filters with thousands of tags.** Opening Tags in the Library filter picker, searching it and clearing the search no longer freeze the page. The picker draws only the values around the visible part of a long list. Every tag is still there when you scroll or use the keyboard. The browser's own page search finds only the drawn values, so use the picker's search box. The list loads when you point to **Filters**, focus it or open it, so the Library itself has less to download. On a phone, a category now starts at its first value after you scroll down to reach it.
- **Library cards.** Cards that show G-code read their revision and print results together, in one request for the cards that come into view instead of two for every card. The print results on a card now count every print of its revision; before, they missed prints older than the Model's 50 most recent ones and could say **Not printed yet**. An open Library also shows a print that just ended without a reload.
- **Tagging, moving and deleting many Models.** A bulk edit is now written as one set instead of Model by Model, so a selection of 500 saves in well under a second and other saves wait much less behind it. Deleting or restoring a folder with thousands of Models is several times faster. A Model that someone else changed in the meantime is still reported on its own and left as it was.
- **Sliced 3MF files.** PrintStash uses less memory when reading plate metadata or sending a plate to a printer. It copies the selected G-code to a temporary file in small chunks and releases the memory before the transfer starts.
- **Pending Imports.** The navigation badge now requests just the total from `GET /api/v1/inbox/count` every 30 seconds. This saves bandwidth on large queues.
- **Undo after deleting many Models.** Undo now restores the whole selection at once instead of one Model at a time, so 200 Models come back in about the time it took to delete them. A Model that cannot be restored no longer holds back the display of the others. The API has the same operation as `POST /api/v1/models/batch/restore`.
- **One-word searches.** Searching for a single word of five letters or more no longer checks every Model you can open before looking at the word, so results in a large library arrive several times sooner. Near spellings are now found even when thousands of other words start the same way. Every search also loads the names on a results page together instead of one by one.
- **Storage inventory.** Opening Settings > Storage, the hourly storage sample and the start of a backup use about a tenth of the processor time for the inventory. With 20,000 files that is 3 seconds instead of 33. The figures are the same.
- **Costs after a print.** Finishing a print, issuing a receipt, closing a lot, updating a shipment or compacting a power meter now updates only that record in the analytics database. Before, each one read every receipt, lot, shipment and meter total again, which kept background work busy for seconds in a large workshop. The first start after the update reads everything once.
- **Vault audits.** Quick and Full audits start checking files sooner in large libraries, especially when many Models are in the Trash.
- **Statistics rankings in large libraries.** **Most printed Models** and **Top collections** read the first rows instead of every Model and collection, and totals and shares still count all of them. Sorting by another column asks the server for that order when the library has more than 50 rows. Scripts can do the same with [`limit`](docs/statistics.md).
- **Background Jobs.** With a long Job history, SQLite can now check for duplicate work without reading finished Jobs of the same kind.
- **Sending large files.** Sending a G-code file from an external library or remote storage no longer stops PrintStash for everyone while the file is read. The same applies when you queue a sliced 3MF.
- **Printer history on a slow connection.** A printer's job history, the print queue, the fleet summary and the Models in the Library sidebar now travel compressed, about a tenth of their size or less. The Jobs list and **Background work** stay uncompressed, because an error there can quote a private address. [Which API responses are compressed](docs/adr/0022-compressed-api-reads.md)
- **Large Library pages.** Opening the Library, a folder or the next page no longer reads and sorts every card first. With 100,000 Models on SQLite, pages in date order take about a tenth of the time, and scrolling is as fast at the end as at the start. On PostgreSQL the next page and filters such as **Untagged** are faster too. Sorting by name, cost or print results still reads every matching card. The one-time index update takes a few seconds and pauses writes on SQLite.
- **Searches on PostgreSQL.** Searching for a common word no longer reads the whole library again for every match. In a library of a few thousand Models the results took several seconds, and in a very large one they did not arrive. They now take a fraction of a second with a few thousand Models and about a second with 100,000. Installations on SQLite were not affected.
- **Tasks.** On SQLite, the task list loads faster for administrators with a long history of system Jobs.
- **Printer telemetry and disk wear.** Saving a telemetry sample no longer rewrites megabytes of the analytics database. With one printer sampled every 30 seconds, PrintStash writes about 0.2 GB a day for telemetry instead of about 10 GB.
- **Statistics after a restart.** PrintStash keeps the analytics database's write log short and folds a log left by an earlier run into the file the first time it opens. The first Home or Statistics read after a restart no longer waits several seconds while that log is replayed.
- **ZIP imports.** PrintStash can unpack the next file while saving the current one. It still confirms each file in order and checks that there is space for both. Import workers skip redundant queue checks as they finish batches. Advanced Compose forwards both [batch limits](docs/deployment.md) to the API.
- **Large libraries.** Saving a file looks up its storage key directly, even with a long history of deleted files. The one-time index update pauses writes on SQLite. On PostgreSQL, reads and writes to the two storage tables can wait for the update to finish.
- **Local storage upgrades.** When checking an older library at startup, PrintStash now verifies large files in chunks to keep memory use low.
- **Search indexing.** PrintStash uses less memory when turning SPLADE model output into weighted search terms, especially for longer documents.
- **Model geometry.** The bundled CPU extension groups connected faces for volume measurements. Closed meshes need less work, and STL previews reuse measurements after checking that the vertices match. Large STL previews can go straight to WebP. The renderer adapts to the processor and also works on CPUs without AVX2.
- **3MF imports.** The isolated geometry worker reuses the package check that admission already made while sizing its memory, instead of reading the 3MF's model parts again before lib3mf loads them. A package that changed since then, or that admission could not check with certainty, is checked again as before. The bundled CPU extension converts each mesh's coordinates and triangles into the scene in one pass, with less temporary memory.
- **OBJ thumbnails.** The bundled CPU extension reads common OBJ files for thumbnails, including files with stored normals. The thumbnails, size and time limits and refusals are unchanged, and other OBJ syntax still uses the existing reader.
- **Costs of past prints.** After an upgrade or a printer history import, PrintStash works out the costs of past prints in pages instead of queueing one background job per print. A thousand prints now take under a minute, and other maintenance runs between pages. Under **Background work**, cancelling or retrying one of these jobs applies to its whole page. A print that fails gets its own job with its own error.
- **Background work on SQLite.** PrintStash spends less time checking which Jobs need to wait before running again when the Job history is long.
- **Finished prints.** A printer that keeps showing its last print as complete no longer makes PrintStash read that printer's whole print history every five seconds. With tens of thousands of prints this held up everyone else's saves.
- **External libraries.** Rescanning a folder in which nothing changed no longer reads the database once per file or per archive folder. With 2,000 files it needs about a twentieth of the processor time, so backups and other maintenance wait less.
- **Printer history.** Recording readings updates only the affected time ranges. Idle printers need fewer background writes at the same sampling rate.
- Large Library grids keep Model cards and thumbnails in place when the sidebar changes the column count. Scrolling and selecting more Models update fewer cards, and each card loads its menu on first use. Upload loads when you point to it, focus it or open it.
- Library card images and previews read only the requested Models and their files. On SQLite they no longer check sliced-archive metadata across the whole catalog first, so card images stay fast as the library grows.
- **3D preview.** The viewer spends less time checking large STL files before displaying them.
- **Similar Models.** Scans reuse prepared geometry for fingerprints and views. The bundled CPU extension computes geometry hashes in small blocks, skips hidden faces when shading fingerprint views and speeds up surface comparisons. Existing fingerprints and review decisions remain valid.
- **Model imports.** The bundled CPU extension speeds up STL volume checks and smooths thumbnail surfaces in small groups of neighboring faces. Measuring closed meshes skips unused mass calculations. CPU thumbnail rendering skips corner normals for hidden faces and uses less temporary memory when shading the final image.
- A collapsed sidebar loads the collection tree when you first open it. Settings loads library totals only on Overview.
- **Printer pictures.** The drawing shown for a printer without its own picture is 39 KB instead of 872 KB, and the browser keeps it. Before, Printers and each printer page downloaded it again on every visit.
- Printer pages keep form fields and job history stable during temperature updates. Configuration and diagnostics load when you open their tabs.

## 0.17.1

### Added

- German (**Deutsch**) and Simplified Chinese (**简体中文**) interface languages. Choose one from the workspace menu, the sign-in screen or Settings; the browser remembers it.
- Browser extension: **Cancel import** stops a running import.
- Browser extension: the in-page panel grows out of its button and closes along the same path, tabs and review steps fade in with the app's section timing, buttons respond to presses, gallery images fade in as they load, and the chosen gallery cover is marked **Cover** on its image. Reduced motion shows every change at once.

### Fixed

- A 3MF's plates appear without reloading the page when they are ready before the page starts listening for them.
- Validation messages in Chinese show their reason instead of "This request could not be completed".
- Cost and nozzle-diameter fields accept a decimal comma as well as a point.
- Dates, sorting, similarity scores and file counts follow the app language instead of the browser language, and backup summaries use the singular for one file.
- Switching language updates text already on screen: background tasks, upload progress, printer command results, form errors, queue names and job titles.
- Settings tiles, storage location labels, drain reasons, Vault Audit findings, failure codes and screen-reader drag instructions are translated instead of staying in English.
- Quickly changing language no longer leaves the page language or install manifest on an earlier choice, and the installed app caches every language's manifest.
- Browser extension: Printables imports request download links with the visitor's Printables session, and a signed-out visit asks to sign in or attach a downloaded file instead of reporting that Printables changed its file response. ([#767](https://github.com/xiao-villamor/PrintStash/issues/767))
- Attaching a downloaded file after a failed browser import, or importing the publication again, replaces the abandoned import instead of failing because a capture is already pending. ([#768](https://github.com/xiao-villamor/PrintStash/issues/768))
- Browser extension: a large file on a slow connection is no longer cut off by a total time limit; a transfer stops only after 60 seconds without progress. Dropped connections and busy servers are retried, an expired provider link is requested again once, and an import that received no files is released when it fails. Thangs and Creality Cloud download hosts are requested with the marketplace's other hosts, so no second permission prompt appears mid-transfer.
- Browser extension: recoverable uploads follow the PrintStash account, so reconnecting with a new API-key session resumes them.
- Browser extension: on Linux, macOS and Firefox, **Choose file** and **Add cover image** in the toolbar popup open the import in a small PrintStash window, because the browser closes the popup when its file dialog opens and the chosen file was lost. The window keeps the attach step and the collection and tag suggestions.
- Browser extension: Thingiverse imports keep every gallery image instead of one, and wait for the Files view on a slow page. A slow page reports a timeout instead of a block.
- Importing a publication again into a Model that already has its gallery cover no longer fails with `storage_ownership_unverified` on storage without file identity (FUSE shares such as Unraid, NFS, SMB).
- Importing a publication again with fewer images no longer keeps the earlier capture's extra images, so the gallery shows only the images you chose, each once.
- Browser extension: Printables imports keep the gallery of newer publications, which store each image in its own folder, instead of showing **Gallery unavailable**.
- Browser extension: when the server no longer knows this browser, for example after a reset or a fresh data directory, the popup asks to pair again as soon as it opens instead of showing **Connected** until **Import** fails.
- Browser extension: a long import shows a progress bar for the whole selection and keeps naming the file in flight; the byte count no longer replaces the step. The bar clears while PrintStash imports the files.
- Browser extension: the on-page **Import to PrintStash** button opens again on Cults3D, whose page stopped every click before it reached the button.
- PrintStash no longer restarts in a loop on x86-64 CPUs older than Haswell, such as Sandy Bridge and Ivy Bridge Xeons. DuckDB 2.0 publishes its x86-64 builds for newer CPUs only, so the analytics projection crashed the whole process with `Illegal instruction`. The amd64 image now also carries a DuckDB build for any x86-64 CPU and uses it automatically on an older one. Analytics keeps working there, slightly slower than on a newer CPU. An installation that runs from source on such a CPU pauses analytics instead of crashing.
- Discarding staged ZIP input from Notifications works again. The confirmation used to close the Notifications panel as it opened, which removed it before the input could be discarded.
- The Preparing previews notification counts only the previews of the current run. An import used to show every preview in the library as if all of them were being generated again.

## 0.17.0

**Back up before upgrading.** This release migrates the application database,
including the Statistics catalog, print failure categories and Library source
settings. Stop all API and worker processes and restart them together on the
same image. Printer telemetry now samples every 30 seconds by default, and
PrintStash is now licensed under the Elastic License 2.0. See the
[0.17.0 upgrade notes](UPGRADE.md#0170-notes).

**Development builds with ClickHouse analytics require a telemetry backup before
upgrading.** See the [DuckDB upgrade guide](UPGRADE.md#switching-from-clickhouse-to-duckdb).

### Added

- Statistics opens on a redesigned overview read from the analytics catalog: the period against the one before it, daily completed prints against the previous period, failure causes split by printer, and each printer against the fleet success rate. Members see the collections they can view. Without the analytics projection the previous overview remains.
- Statistics Insights list the printers and Models with findings, most striking first and searchable, beside the selected one's findings. Each finding reads as a sentence with both sides' rates and counts, and the headline says how much more often the printer fails and against what. Failure causes say where each cause comes from instead of colouring a bar per printer, and every ranking and table can be sorted by any column, either way.
- Insights flag a printer that fails more often than the rest of the fleet over the last 30 days, and headline the printer with that comparison. Fleet analytics fits the page at any width: utilization is a heatmap with a legend, and state history names its colours.
- The Statistics overview is each user's own dashboard: it starts from the period summary, daily prints, failure causes and printers against the fleet, and can be rearranged like any dashboard or reset to the default.
- Each user can build their own Statistics dashboards. Add panels from a gallery previewed with the selected period, then change what each one shows, how it groups and which printer it covers from its header, reorder panels by dragging and set their width. Dashboards are private to their owner and read the catalog with the viewer's permissions. Every catalog metric can be a panel, including library, fleet, accuracy and temperature measures, and any panel can be narrowed to a printer, collection or material its metric supports.
- Statistics rankings read the analytics catalog, so they follow collection permissions and name Models, printers and collections as they are now. Catalog reports return those names alongside their rows.
- Statistics rankings, time series, insights and printer history use the same framed panels as the overview. Rankings are sorted tables with each entry's share; time series show totals in each panel header and failures in red. Insights group by printer, so a printer that fails on every setting reads as one problem with its settings as evidence, with snooze, dismiss and feedback in a row menu. Printer history opens on a printer with its weakest G-code revisions first, its failure causes against the fleet, and its jobs listed below.
- Add monthly print aggregates, bounded printer temperature series, editable telemetry retention, and projection health in embedded DuckDB.
- Statistics now lets administrators inspect outcomes by printer and G-code revision, see frozen filament costs and their coverage, and open the jobs behind the totals.
- Administrators can classify a failed print when recording it and correct the category from the Model or printer history. PrintStash recognizes supported Bambu filament runout codes and Klipper heater errors.
- Printer Telemetry reads live and historical temperatures, heater targets, fan readings and state coverage. Share a selected range or open telemetry and its thermal summary from a print run.
- Statistics includes local business time series, and Fleet analytics shows utilization and state history across printers.
- The analytics API returns bounded printer and print telemetry with explicit coverage gaps, alongside local calendar series for print outcomes, success rates, cost and filament.
- The analytics catalog measures printer utilization from recorded states and maintenance windows, with separate totals for known offline time and gaps in coverage.
- An optional DuckDB command exports monthly print outcomes, filament usage, and recorded cost by printer.
- Administrators can choose the supersampling of generated Model images (1×, 1.5× or 2×) in Settings → Previews to trade edge smoothness for render time.
- Statistics surfaces print insights with sample counts, confidence intervals, daily charts for the exact print cohort and personal feedback. Administrators can confirm duration corrections and maintenance windows, subscribe to insights and see matching failure history before queueing.
- Mounted Library sources are read-only by default. Adding and scanning a folder writes nothing into it, so it works on a `:ro` mount, and new revisions of its Models are saved to the vault; the revision dialog says so. Write-back into the folder is now a per-source switch in Settings. Sources enrolled by an earlier release keep write-back on.
- A scan that finds many indexed files missing, on a mounted or remote source, now stops and lists them in Settings. Approve that exact number to remove them; files moved to another folder of the source keep their Model and history.
- Archive imports open archives inside the uploaded archive, such as a ZIP of per-part RAR or 7z files, as folders of the review, up to three layers by default (`VAULT_MAX_ARCHIVE_LAYERS`). Their models import into collections named after each archive. An inner archive that is password-protected, damaged, nested too deep, over a limit or in an unsupported format is listed with its reason while the rest stays importable.
- Library sources can list the ZIP, 7z, RAR and tar files they hold. Choose **List archives for download** for a source in Settings; each folder then shows its archives, which download straight from the source without being copied into the vault.
- **Download an STL or 3MF as a compact 3MF.** The file's menu in a Model's Files tab offers *Download compact 3MF*: a geometry-only package in millimetres with one object per unique mesh and one build item per placement, without slicer settings, thumbnails or metadata. An STL usually shrinks to a fifth of its size (3DBenchy: 11.3 MB → 2.2 MB) and keeps its float32 coordinates exactly. The original is never changed. Scripts use `GET /api/v1/files/{id}/canonical-3mf`, which answers 202 while a background Job prepares the package. See [3MF capabilities](docs/3mf-capabilities.md#compact-3mf-downloads).
- **Move projects between OrcaSlicer and Bambu Studio.** PrintStash now knows which slicer saved a 3MF project. *Open in slicer* converts an OrcaSlicer project before opening it in Bambu Studio, and a Bambu Studio project before opening it in OrcaSlicer; the file's menu also offers *Download for Bambu Studio* or *Download for OrcaSlicer*. The conversion keeps plates, profiles and settings, rewrites the settings the two slicers save differently (infill line widths, paint penetration layers, the vertical shell rule), and refuses sliced, signed or ambiguous projects with the reason. The original is never changed. See [3MF capabilities](docs/3mf-capabilities.md#converting-projects-between-orcaslicer-and-bambu-studio).
- Library sources can index the models inside their archives, and inside the archives those hold, without extracting anything into the source. Choose **Index models inside archives** for a mounted or remote source in Settings; each archive and its folders become collections, and a model opens or downloads by extracting just that file on demand. Unchanged archives are not read again, moved archives keep their Artifacts, and parts that cannot be opened (password-protected, damaged, too deep, over a limit) are listed with their reason in the scan summary.
- **Prints a printer finished while PrintStash was away still count.** Moonraker, OctoPrint and Elegoo Centauri printers are read for the runs in their own history when they come online, when one of their prints ends, and hourly. Each run PrintStash missed becomes an attempt, on its G-code revision when exactly one Library file has its name and unattributed otherwise; a run PrintStash saw start but not end takes the printer's outcome. The first read starts when the printer was added. See [Printer history](docs/provider-support.md#printer-history).
- A run's production cost uses the energy the printer host measured, where a Moonraker power sensor records it, in place of the estimate from the printer's power rating.
- **Import from printer** on a Model works for OctoPrint and Elegoo Centauri printers as well as Moonraker.
- **Repeat a print with the spools it used.** Each print attempt records its planned spools, per G-code tool or for the whole print, apart from the spools the printer reported. Moonraker print-history import reads the `spool_ids` that Spoolman and other providers add to a run. A Model's Activity shows both, and **Queue again** is offered there as well as in printer Jobs, for failed and cancelled prints too. It starts from the previous plan, or from the one Spoolman spool the printer reported, and warns about a spool that is gone or not loaded. Scripts send a per-tool `spool_plan` when queueing, sending or logging a print, and read an attempt's spools from `GET /api/v1/fleet/queue/{job_id}/spools`. Existing prints keep their spool as a whole-print plan.

### Changed

- The default `docker-compose.yml` rotates the container's logs, keeping three files of 10 MB, so a long-running install no longer grows its log without limit. Docker applies it when the container is recreated (`docker compose up -d`).
- Statistics catches up with a large print history several times faster. Each batch of prints passed its ids to the analytics database in a form that took ten times longer to read than the lookup itself.
- Search indexing after a library scan does a fraction of the work. A scan indexed each Model once for every folder above it, because each folder it created asked for its whole contents to be indexed again; a new collection now indexes only itself. Each indexing page also reuses its prepared queries instead of building them again, which halves its cost when Models change one at a time.
- An open Tasks panel downloads less while imports and scans run. `GET /api/v1/jobs` lists an archive, page or collection review manifest without its entries, files or members; `GET /api/v1/jobs/{job_id}` still returns the whole result. A library scan reports its progress once a second instead of four times.
- **Printer telemetry is sampled every 30 seconds by default, instead of every 5.** The first-run wizard has a **Telemetry** step between Appearance and Review, and Settings → Maintenance → **Printer telemetry sampling**, to turn telemetry off or sample every 5, 15, 30 or 60 seconds (`VAULT_ANALYTICS_TELEMETRY_INTERVAL`). A longer interval stores a sixth of the readings and runs a sixth of the background Jobs; charts, coverage and thermal summaries account for the interval each reading was taken at, so earlier 5-second history reads as before. Without a printer that reports live status, sampling stops and only retention runs, hourly. See [UPGRADE.md](UPGRADE.md#printer-telemetry-interval).
- **PrintStash is now licensed under the Elastic License 2.0** instead of the GNU AGPL-3.0. Self-hosting, including inside a business, and modifying PrintStash stay allowed; offering it to others as a hosted or managed service does not. Earlier releases keep the AGPL-3.0 they were published under. Pull requests now require an issue a maintainer has accepted; see [CONTRIBUTING.md](CONTRIBUTING.md#pull-request-policy).
- The browser extension's Settings tab groups its preferences like PrintStash Settings. The page button's style and corner sit beside a live preview and dim while the button is off. Its switches match the app's.

### Fixed

- Resizing the window or the inspector keeps the card you were reading in view. After the column count changed, the grid could land about two thousand pixels away from it.
- A server error no longer shows the server's own error text. The message names the error only when it is a code, such as `index_rebuild_unavailable`, and keeps its Reference; free text from the server could include file paths or a provider's response.
- The library scrolls smoothly while printers are connected. Printer heartbeats, print progress, file sync and sign-ins counted as library changes, so open views refreshed their pages every few seconds; now only changes a card or filter shows do. A background refresh keeps the cards already loaded and your position instead of dropping the grid back to its first page, and it waits until you stop scrolling.
- Scrolling a large collection no longer stutters, jumps or bounces. Cards keep one height, so a row no longer moves when its revision details or a long title arrive, and scrolling back to the top no longer overshoots and springs back. The grid reads up to 100 cards per page, and opening a folder draws the cards it shows first and the rows below once their thumbnails are in. It then loads thumbnails a screen ahead so they are there when you reach them, and shows them without a fade when they arrive off screen. Thumbnails load as ordinary images the browser schedules and decodes itself, so the cards a fast scroll lands on fill in sooner and scrolling does less work. Cards that slide under a resting pointer while you scroll no longer light up, show their view controls or reflow their footer; hover returns once the grid is still. On a display at 100% or 125% scaling the grid now scrolls on the compositor instead of waiting for each wheel step to be drawn. Each card does much less work as it scrolls into view: a Model without G-code reads no print history, the gallery opens on demand, and cards whose data did not change are not drawn again.
- An installation upgraded to 0.16.0 on SQLite lost three sets of database triggers when migrations rebuilt their tables: two people editing the same printer or library source could overwrite each other without a conflict, and library views did not refresh after a printer or a Model's source covers changed. Upgrading restores them; a new installation always had them.
- Background work that found its lane busy with other kinds of work looks again a few seconds later, instead of waiting up to five minutes for the next sweep. Statistics could stop catching up with print history for minutes after a couple of short maintenance Jobs queued behind its projection.
- Printer telemetry keeps sampling during a long library scan, backup or audit, and background-work housekeeping keeps its schedule. Short scheduled upkeep now runs on its own `periodic` lane (`VAULT_JOBS_PERIODIC_CONCURRENCY`) instead of waiting behind the maintenance lane's one slot, where a one-hour scan cancelled every telemetry sample.
- Failed imports no longer block uploads. A failed import keeps its staged input for a retry, and it used to count toward the four uploads in flight a user may have, so four ordinary failures (for example archives over `VAULT_MAX_ARCHIVE_ENTRIES`) refused every upload by that user for 24 hours. Only uploads being received, queued or running now count toward `VAULT_STAGING_MAX_ACTIVE_PER_USER` and `VAULT_STAGING_MAX_PENDING`. Failed imports and Pending Imports awaiting review still count toward `VAULT_STAGING_MAX_GB`.
- Restarting with background work pending no longer logs `KeyError: <LaneName…>` tracebacks. Work the engine recovers while it starts now waits for its lane to be registered instead of failing.
- Uploading several files into the same new collection at once no longer fails one of them with `UNIQUE constraint failed: collections.path`. An import that finds the collection or tag another import just created uses it.
- A reprint finished while PrintStash was disconnected is recorded as its own attempt instead of being taken for the previous run of the same file, using PrusaLink's job ID, the Centauri task ID, the Moonraker history job and the run start Bambu and Moonraker report. A print just sent to a printer is no longer closed by the previous run's report of the same file.
- OctoPrint status follows OctoPrint's push socket where it is available, so a cancelled print is recorded as cancelled instead of as a failed print that disappeared.
- The library grid and collection covers load while a large library is being scanned or imported, on SQLite and PostgreSQL. Each page is now read from one consistent snapshot, so catalog changes committed during the read no longer reject it and leave the grid on placeholders; on PostgreSQL every page was rejected while a scan ran, so folders stayed empty until it finished. A permission change during the read still requires a refresh.
- The library stays scrollable while a newly added library's meshes are being measured, which takes hours for a large one. Each measured size used to count as a library change, so open views kept reloading their pages and refused to load more. Measurements now only refresh views filtered by size, and cards on screen pick up their size as it arrives, like thumbnails.
- Scrolling the library keeps loading more cards while a scan or import changes it. Each next page now continues after the last card shown instead of at a fixed count, so changes elsewhere in the library no longer stop it with a refresh. Cards added above your position appear at the next background refresh, which slows down to once every 32 seconds while the library keeps changing. A search ordered by relevance and a permission change still refresh the list first. A page link issued by an earlier release asks the open view to reload once.
- The task list asks the server for a running job's progress at most every 2 seconds instead of several times a second, so a long library scan no longer keeps every open tab polling. A job that starts, finishes or fails still updates within a quarter second.
- Scrolling a large folder does less work per page. Once the first row's thumbnails have loaded, the library stops measuring every card each time an image arrives, and loading another page no longer re-measures every card to remember your place.
- Opening a folder in a deep library no longer reloads the whole folder tree. The tree used to fetch every open level again and pause while it did, which slowed each click during a scan; now only the newly opened level is read. A folder reached from a link with its id also lists its subfolders without first waiting for the folder itself to load.
- Loading more cards or hovering folders during a scan no longer sends an extra revision check for every page. Each page already names the library state it was read from, and the view uses that to decide whether to refresh.
- Scrolling the library with the mouse wheel no longer loads the details of whichever card or folder stops under the cursor. Cards and folders now get ready to open only when you move the pointer onto them or focus them.
- Background work no longer stalls when two workers look for new work at the same moment. If the other worker released its claim just then, the search failed with an error instead of stepping aside, and the next search for that kind of work waited up to five minutes for the periodic check.
- Scrolling a large folder pauses less. The library now windows its grid after 60 cards instead of 120; laying out the extra cards natively made each page that loaded take up to ~400 ms of the browser's time.
- Moonraker history import records each run of a G-code file as its own attempt, so reprints appear on the Model and count in Statistics. Importing again, or importing a run PrintStash already tracked, no longer adds a duplicate. An unattributed live capture of the run moves onto the Model instead. Runs still in progress wait for a later import, and Klipper shutdowns or disconnects record as failures instead of completions.
- The container image runs SQLite 3.54.1 on amd64 and arm64 instead of Debian's 3.46.1, which carries the WAL-reset corruption race fixed upstream in 3.51.3. The build keeps Debian's compile options and connection defaults and refuses to build if Python would load any other SQLite.
- Exclude prints from Statistics while their printer, Model, Artifact, or collection is in Trash. Restoring those records restores their contribution to the totals.
- Fix browser-extension uploads returning a server error on filesystems that use unsigned 64-bit inode numbers.
- Fix importing a reviewed browser capture into the library on those filesystems. The upload reached review, then the import failed with `Python int too large to convert to SQLite INTEGER`.
- Fix deleting, cancelling or expiring a browser capture in Pending Imports when the data volume cannot keep a file's identity: a FUSE volume such as an Unraid user share or mergerfs, Docker Desktop's virtiofs, or an NFS or SMB mount. Each attempt failed with `staging_cleanup_failed`, and an imported capture left its uploaded files behind. PrintStash now removes those files only while their size and the SHA-256 checked at upload still match, and keeps changed files. A refused cleanup logs its reason.
- Keep MakerWorld packages selectable when a print profile name contains a greater-than sign.
- Fix the thermal deviation calendar series in the analytics API, which returned a server error.
- **Scan large NAS libraries on PostgreSQL.** Folder names up to 255 characters, deep folder trees, long file paths and long slicer header values no longer fail with `value too long for type character varying`. A file that does fail no longer stops the rest of the scan. Very long folder names get a shortened, unique collection slug.
- Workers started together with a fresh API wait for first-run setup instead of running Jobs with the settings they found before it, which made library scans fail with `root_marker_mismatch` until the workers restarted.
- Workers deriving G-code at the same time no longer fail when they detect the same printer or filament profile.
- Vault migrations on PostgreSQL can record entering recovery; the audit entry no longer exceeds its column.
- The share dialog says when copying the new link failed instead of reporting it as copied. Copy buttons for pairing codes, printer details and file hashes also work on installs served over plain HTTP.
- A Model's source details, saved search views and per-collection storage show an error with Retry when they cannot load, instead of looking empty or unrecorded.
- Removing a custom header row from an inference endpoint no longer moves the remaining headers' values into the wrong inputs.
- A vault audit reports a cover image it could not read as unreadable instead of missing.
- Failed backup downloads and restores return a stable error code instead of the internal error text.
- The audit log, Jobs, notification deliveries, vault audit runs, backups and storage history keep a stable order when several entries share a timestamp, so paging no longer repeats or skips entries.
- When Spoolman is enabled but unreachable, the spool list answers 503 `spoolman_unavailable` instead of an empty list. Spool, printer file, cost source, scope and suggested folder pickers show an error with Retry, and saving a printer's materials keeps its stored spool.
- Spoolman and notification failures record a fixed reason and HTTP status instead of the provider's response text, which could repeat tokens or webhook URLs. Notification channels and deliveries return `last_failure` and `last_failure_http_status` in place of `last_error`; upgrading converts the stored text.
- Damaged stored data is reported instead of read as empty. A damaged storage provider configuration keeps storage offline and is explained in Settings, an audit finding with damaged details can only be marked reviewed, a capacity reservation shows "size unreadable", and a damaged Pending Import cannot be imported or retried. The rest of each list still loads.
- On S3, WebDAV and SFTP storage, an object that no longer exists is recognized from the provider's error type, so reading it reports it as missing instead of as a storage failure.
- An unexpected server error tells you more than "something went wrong". The message adds a **Reference** to quote in a bug report, and the API log records the full traceback under `request_id=` with that same reference at every log level, not only `DEBUG`. A failure the app has no sentence for names its code or recorded reason, for example `Error: backup_retry_target_changed`. Printer settings, sending or queueing to a printer, telemetry history and revision uploads show this message instead of the raw `[502] printer_unreachable`.
- Recovery steps that used to give up silently now log a warning naming the record and the failure: deferred source cover recovery, backup ownership probes, backup retry copies that could not seed a retry, and S3 upload completion probes. Backup and provider warnings name only the error type, never its text.

### Removed

- Remove the `VAULT_PORTABLE_MANIFEST_MAX_MB` and `VAULT_MEDIA_WORKER_TIMEOUT_SECONDS` settings. No release ever read them, so setting them had no effect; existing values are ignored as before.

### Performance

- Speed up long printer telemetry ranges and fleet state history by reusing derived state intervals and complete measurement rollups.
- Statistics time series for users with shared collections answer in about a quarter of a second at 100,000 prints and 25,000 collections, instead of more than a minute.
- Daily, weekly and monthly Statistics series in a local time zone are about twice as fast, because only bucket boundaries are converted to local time.
- Reduce the work needed to generate CPU thumbnails by reusing WebP setup across workers and finding duplicate triangles faster.
- Let large binary STL covers rendered by streaming share the worker memory budget with other thumbnails.
- Reduce temporary geometry copies when computing normals for CPU thumbnails.
- Read ASCII STL sources with the native reader when the image includes it, with the same facets, limits and errors as the Python reader, which remains the fallback.
- Render CPU covers with native kernels for the floor grid, hit ordering, normals and studio shading when the image includes them. Covers stay byte-identical, and the renderer falls back to NumPy when the module is missing or incompatible.
- Reduce database work when listing Documents and profile usage, exporting assemblies and provenance, and preparing search index batches. Printer inventory sync now matches files in batches and commits a complete refresh together.
- Scan libraries where many files share a name, such as `Base.stl` in every folder, without slowing down as the library grows. On a 16,000-file test library the previous code indexed 5,020 files in 20 minutes; the whole library now scans in 4 to 8 minutes. Scans also resolve each folder's collection once and write each new file in one commit, which makes a 16,000-file scan on PostgreSQL 20% faster (527 s to 423 s) with 23% fewer database statements.
- The Printers page no longer reads the whole print history for its fleet summary, so it stays fast as history grows. With 100,000 recorded prints the summary takes about 12 ms to compute instead of about 9 s. Failed prints still count as needing attention.

## 0.16.0

**Back up before upgrading.** This release updates the application database and
the DBOS engine. Stop all API and worker processes and restart them together on
the same image. See the [0.16.0 upgrade notes](UPGRADE.md#0160-notes), including the
[intermittent DBOS restart error](UPGRADE.md#intermittent-dbos-error-on-restart).

### Fixed

- Retry discovery of pending background work when another source holds the shared lane, so new model covers can start before the next periodic scan.
- Keep the Library reading position when a resize changes the number of columns while the viewport starts between two card rows.
- Keep Connect MCP aligned beside the workspace menu when it opens during the parent menu's animation.
- Return the OAuth `invalid_grant` error when a remote MCP authorization code or refresh token can no longer be exchanged.
- Restore browser extension uploads from MakerWorld and other supported marketplaces on PrintStash v0.15.1. Older servers receive file captures for review in Pending Imports.

- Mark Moonraker printers offline when their status connection drops, so queued prints wait for the printer to reconnect.
- Report storage cleanup for the files in the requested purge, including any still pending, and retry authorized deletions hourly even with Trash expiry disabled.
- Keep Model descriptions readable as the 3D preview resizes by giving them the full inspector width and limiting line length.
- Give attachments a larger reading area, add fit-to-page and fit-to-width controls for PDFs, and use the standard field and tabs in the Markdown editor.
- Keep the server responsive when removing a printer during a concurrent database write.
- Keep keyboard focus out of action menus as they close.
- Let keyboard users close a read-only Model actions menu with Escape.
- Show a new capture in Pending Imports as soon as the server confirms it.
- Put the calculated geometric SHA-256 in the source file facts.
- Keep Library filters, sorting, and More on the same row at phone widths.
- Preserve the Library reading position after removing a favorite from the card menu.
- Show saved 3MF project settings before the first sliced G-code revision is added.
- Keep collection search and the collection cover picker working on older SQLite versions.
- Keep archive review compact by separating optional Documents from omitted files and aligning file details beside long names.
- Label the header breadcrumb Library, matching the collection sidebar, and show it once on Model and document detail pages.
- Round the chosen segment of the two-state filter controls (Printed: Any, Printed, Not printed) instead of showing square corners inside the rounded border.
- Give multipart set cards the same right-click and keyboard context menu as Models and collections (open, favorite, edit tags).
- Keep Model details usable when its preview fails, and put the explanation and filled Retry button inside the preview pane. Keep multipart selections during library refreshes, and avoid refreshing the Library when a source scan only records new timestamps or storage markers ([#668](https://github.com/xiao-villamor/PrintStash/issues/668)).

- Keep one primary action on Pending Imports, Backups and the printer queue, align the Library title with other pages, use Library for its browsing controls, show failed import details inline, and skip unavailable Trash thumbnails and disabled external library reads.

- Close the seventh audit pass: the dark sign-in panel follows the theme, disabled primary buttons stay readable, the collections filter has an accessible name, Refresh has its icon on Builds, Backups, Background work and Storage, Pending Imports and Build history use one name in the top bar, "Vault only" becomes "Not on a printer" or "No collection", and the Search header and multipart content line up with the other pages.
- Align the Trash, Search and multipart headers with every other page, give Refresh and Retry their icon, tie every field error to its control, name the printer and channel fields in their errors, fill the Revision picker like the other pickers, keep disabled buttons readable, demote a "# Title" inside Markdown to a section heading, and give small text buttons a 24px target.
- Close the third audit pass: Add library source and Edit details explain what is missing instead of a toast or a silent disabled button, Move here says a destination is needed, pricing percentages mark the invalid field, Selection mode has one exit, breadcrumb links are 24px tall, and Search uses the standard page title size.
- State why a primary action is unavailable (upload, tag, access grant, spool cost, Spoolman), explain invalid pricing percentages, show Pending Imports rows with the same status chip and delete icon as their detail page, raise one toast for a ZIP, say "The server had a problem" for 5xx errors, name the field in required errors, and use one focus ring on tree rows and resize handles.
- Report two more invalid values beside the field: a Spoolman base URL that is not a full URL, and a negative Trash retention. Breadcrumb links are 24px tall.
- Close the second audit pass: a server error while confirming the stored login keeps you signed in, failed Pending Imports put the message and Retry in one padded block with the item title as heading and a status chip, new collection and Add source and Add revision explain what is wrong beside the field, ZIP files chosen in the Files tab point to the Bulk tab, toast descriptions and secondary text on selected rows meet 4.5:1, the rail hover is visible, checkboxes and switches have a 24px target, and header actions carry their icon.
- Finish the audit follow-ups: filament, printer, capture and channel forms report errors beside the field, Share rejects an expiry outside 1–365 days (also on the API), a failed Printers load shows one error with Retry, the pairing code has a Copy button, the library has one name and icon in every navigation, the Fleet summary reflows at narrow widths, offline printers no longer request heater history, and the task panel closes when focus leaves it. The login page no longer stacks an expiry notice, a connection error and a provider error for one outage.
- Make the interface consistent after a UI audit. Failed reads show one error block with Retry, forms report missing or invalid fields under the field instead of the browser bubble, optional fields say "(optional)", password fields share one reveal button, and tabs, selected states, field heights and focus rings share one look. Destructive actions use the danger button, settings toggles are switches, Retry is always an outline button, and header actions such as Upload, New collection, New multipart set, Add printer and Refresh carry an icon. Disclosure triangles became visible sections. Phones keep the collection title readable, stack the Add printer model row, fade clipped tab strips, use a two-column KPI grid and no longer leave a gap above the bottom navigation. Panels, cards, dialogs and boxes all use the same rounded corners, hovering a card no longer looks like the open one, status toasts use the status colour, and the notification bell shows how many tasks are running.
- Suggest IP addresses when adding a printer and explain that `.local` names usually can't be resolved from the container. Printer diagnostics now check the address first and name an unresolvable `.local` or other hostname instead of reporting a generic connection failure.
- Open Trash from one workspace with an aligned selection header and a clearer review of expired items.
- Keep the Model details title and actions clear while scrolling past the image preview. Show G-code in the full Model page and give its toolbar and layer controls dedicated space.
- Open the Library details preview without briefly showing the cover during loading.
- Round sidebar highlights, workspace menu highlights, and image preview indicators. Soften preview arrows with a filled background. Match Library loading cards to the current card design.
- Keep the Settings header in place. Scroll the sidebar options and the current panel independently. Use a shorter, inset scrollbar and align the paired Overview cards.
- Group identical confirmation notices, dismiss them sooner, and provide a visible close button.
- Focus the collection tree when opening it by shortcut. Use arrows or W/A/S/D to move between folders and Models, with a rounded focus outline on the whole row.
- Use the keyboard in filtered collections. Press G to focus Library results, then use the arrow keys to move between them.
- Keep keyboard focus in Collections when opening or closing Model details from the tree.
- Let each browser show or hide the view name and position on Model cards.
- Show a compact status label when AI Search is on. Use a neutral Library search focus border and consistent filled dropdowns with rounded menus.
- Anchor dropdowns below their controls when there is room, with upward placement near the viewport edge.
- Use cards for the Library gallery and simplify its More menu.
- Center first-run setup and let the administrator choose the preview color, floor grid, and number of views before reviewing the account and storage choices.
- Give sign-in and first-run setup a print illustration with a soft white background and a clearer grid in dark mode.
- Use the Encaje logo in the app and its icons, with graphite in light mode and soft white in dark mode.
- Keep reusable pricing templates in Profiles and show the rates applied to each Model revision. Use a separate editing view for one-off estimate inputs.
- Let cost estimates use printers with a linked cost profile. Prefer the printer recorded for that revision or an unambiguous match from the G-code.
- Select catalog printer models and common nozzle sizes in Profiles. Operating costs offer editable lifetime and published power defaults.
- Link printer profiles to assigned machines and filament profiles to printers with matching loaded material.
- Set default margin and tax in Settings → Pricing. Model estimates show their pricing breakdown with two decimal places.
- Give dark Library cards a neutral hover border and a shadow that follows the rounded corners. Use the same tighter corners on Models, Multipart Models, and their loading cards.
- Show all AI Search preparation steps with the current step highlighted. Put location choices in view when changing setup and use the shared Settings layout for readiness, index checks, and actions. Open search types, servers, and technical settings as dedicated views.
- Give the multi-plate tray its own row and keep the selected plate visible when switching views. Improve lighting on dark filament.
- Align the model's Print actions and add space to attachment rows.

- Upgrades from 0.13 or earlier preserve legacy `generic` background job records and translate them to the current upload job kind before installing the job-kind constraint.

- Bambu LAN connects on Python 3.14 with bundled Bambu CA certificates that lack the Key Usage extension.

- PostgreSQL library browsing works when none of the requested Models have an automatic thumbnail.

- “Preparing previews” completes after a successful rebuild even when older library failures remain, and gives a specific reason when new preview work fails.

- A card whose published views cannot be read now offers a compact retry icon that asks the server to recreate the Model's views (`POST /api/v1/models/{id}/previews/regenerate`), then looks again. The request is refused while multi-angle views are switched off.

- Library card controls stay visible over any cover. The selection box, the previous and next arrows and the view label are outlined chips with their own fill, so they no longer disappear into the dark area around a photo or render.

- Model details lead with the next print action, group revisions and production costs under Print, and keep source files, publication data, and recorded results in their own sections. Opening a source or profile preserves the return to the original library view. Overview shows the current revision, the estimate source, and the next print action. Tags save from the inline picker, and Prepare print carries over the selected preview plate.

- Printer errors appear in red on the farm routing map, and the fleet summary uses color to distinguish ready printers from those needing attention. The printer file explorer keeps file facts and actions closer together on wide screens.
- The Add printer dialog groups connection fields and labels optional model information. Account creation marks email optional, requires matching passwords, and lets administrators reveal both entries.
- Vault administrators can delete accounts while preserving their activity history. Disabled accounts can also be deleted.
- Browser extension setup explains how to finish connecting. Storage shows measurement details directly and gives the usage breakdown and history chart separate space.
- Maintenance explains each check, shows what a running check is doing, and loads the findings behind the latest result.

- Storage shows verification badges and a compact control for measurement details. Imports puts browser pairing beside extension setup and keeps upload capacity checks in the upload flow.
- Model screenshots offer resolution in the viewer. Generated Model images have three additional colour choices, and Settings is available from the workspace menu.
- Saved views actions open beside the sidebar's three-dot button. An empty list offers the action to save the current view.
- Fleet cards use the latest print status automatically. The routing map animates active prints alongside queued routes.
- Fleet cards keep their height when a print starts or finishes.
- Text fields, textareas and selectors use the same field surface throughout the app in both themes.
- Change Model card metrics directly on the example card and see the new sample value immediately.

### Performance

- Load and restore the library sidebar faster for users with access to shared collections.

- Model details shows the selected cover during opening and initializes the interactive body after the pane docks.
- The Library filter picker opens and closes immediately without rerendering the gallery for the toggle.

### Changed

- Move a multipart set between collections by dragging it in the collection tree, like a Model or a folder. Drop it on All Models to take it out of every collection.
- Make multipart sets easier to find and create. **New multipart set** is now a visible button in the Library header, and selecting Models offers **Group as multipart set**. The creation dialog puts the collection beside the name, lists the chosen Models with their previews above the browser, and lets you remove one without leaving the dialog. A multipart set page opens with its cover, counts and how many parts are ready to print, and each part shows whether it is ready, needs G-code, needs a variant choice, or has lost its Model.
- Collections moves the workspace as one surface and fits the grid after the slide. Model details reflows nearby and wrapping cards without a second layout change when the pane docks. Closing Model details returns focus to a card or control in the library.

- The Trash page uses rounded surfaces and icons on its actions, shows how many days each deleted item has left (the last three days in the destructive tone), and has an illustrated empty state.

- An empty collection now shows an illustration, one Upload files action and a drop hint, instead of also offering Import from URL and Connect folder or NAS, which add to the library rather than to that collection.

- Printers: each printer card now has a right-click menu (or Shift+F10) with Open page, Edit connection, Set model and Remove printer, replacing the card footer and the Manage printers tab. The fleet summary sits under the tabs, jobs that are printing animate on the routing graph, the Profiles page, slicer configurations and their dialogs follow the new surface style, and the printer detail page shows the printer photo and its status in the header, uses status pills in Files, Jobs and Diagnostics, and groups Settings into section cards with a section list, switches and a sticky save bar. The dark theme uses a softer destructive red.

- Library cards are 280 px wide and show the revision status as one badge beside the revision, with time, weight and layer height on one line. The model panel shows the same badge in its header, labelled key figures for the recommended revision, and the collection, creation date and source link under the description.

### Added

- View printers and manage the print queue over MCP. Compare tested G-code by estimated run cost, read saved production estimates, and review print statistics.

- Open Claude setup, ChatGPT's manual setup instructions, or the MCP guide from **Connect MCP** in the workspace menu.

- Start common MCP workflows with prompts for library organization, part search, design reuse, multipart projects, remote libraries, and upgrades.

- MCP clients receive setup documentation and workflow guidance when connecting to PrintStash.

- Connect assistants to PrintStash over HTTPS with OAuth. Users & Access has a prefilled web connector for Claude and links to the setup guide for Claude Code and Codex.

- Grant a user access to all collections at once, or choose whether an individual collection grant includes sub-collections.

- Download original designs from the MCP, preview bulk library changes, link printable variants, search by function or measured dimensions, and create multipart projects with assembly guides.

- Create API keys with a scheduled expiry and library permissions for reading, uploading, or editing Models.

- Play supported video attachments in the document viewer, with native playback controls.
- Set a printer failure rate to include expected reprints in production estimates.
- Fleet can show printer cards inside dotted frames labelled by their configured groups. The browser remembers the layout.
- Model guides and attachments have their own Documentation tab.
- Model attachments accept file drops and clicks on the empty upload area, and the Markdown editor shows a live preview beside the draft.
- Model attachments open in an in-app reader. Write Markdown directly on a model and export it using the browser’s Save as PDF dialog.

- The 3D viewer uses the saved material color of single-color 3MF projects when the file provides one.

- Press Ctrl+F (⌘F on Mac) in a collection to open an editor-style find bar. It counts the matching models, steps through them with Enter and Shift+Enter, rings the current one, and closes with Esc.

- Assign a printer cost profile to a connected printer. Prints launched from PrintStash show an estimated production cost, then record the cost of the completed, failed, or stopped run using available measurements. History identifies estimates and partial costs.

- G-code costing fills draft prices from matching saved presets or the embedded slicer cost and previews the selling price, profit, and a stacked per-piece cost breakdown as you edit.
- Model costing saves per-piece production estimates for STL and G-code Artifacts. Use filament presets or individual Spoolman spools, enter print time or copy it from measured print history, and include printer amortization, maintenance, electricity, and other hourly costs. Apply reusable profit margin and tax templates to calculate a price.
- Filament presets can calculate cost per kilogram from a spool's purchase price and net filament weight. Printer presets can store operating costs for reuse in estimates.
- Add optional Statistics panels for print outcomes, failures by printer, filament use by printer, and coverage of recorded measurements, slicer estimates, and material costs.

### Security

- Updated image decoding and outbound TLS dependencies, along with Python and uv in the backend image.

### Performance

- Search indexing can start while the final cover thumbnails are still rendering after an import. Cover generation also does less database work per thumbnail.

- Cover and plate work refills in batches during imports. When a GPU is ready to render covers, discovery can start one large cover early in each batch.

### Changed

- The backend uses SQLModel 0.0.50 and SQLAlchemy 2.1.9. Application timestamps retain their existing storage format on SQLite and PostgreSQL.

- Controls use 6px corners, floating menus and dialogs use 8px corners, and cards and panels stay square.

- Model preview places its controls inside the viewer and uses an icon button for screenshots.

- Print history separates the model and printer from the recorded result. Queue dialogs opened from a model or printer share dispatch details, searchable selectors, and the add action. Print forms and printer material presets share visible radio controls.

- Print History uses centered dialogs for manual records and printer imports. Printer Jobs and Model History use the same reproducibility badges. Profiles aligns with other pages, and the maintenance log action has the same label in the fleet and on a printer.

- The Add to queue compatibility option uses the shared checkbox with a clear checkmark, keyboard focus, and a clickable label.

- Edit connections and remove printers from the Manage printers tab. Warning dialogs share a compact layout, accessible consequence text, and high-contrast destructive actions.

- Printers and Model print controls share a 3D printer icon with a nozzle and build plate.
- Filament presets, Model costing, and Spoolman settings use a filament spool icon.

- Profiles shows material cost, a breakdown of the hourly machine rate, and the printers assigned to the selected preset. Printer settings show existing presets with their cost setup status and link to the selected profile.

- Costing shows the final price and the production cost side by side, with proportional bars for each expense. Statistics groups period totals above the activity chart and brings the first visible ranking alongside it on wide displays.

- The full image builds Apache OpenDAL 0.59.5 (Python binding 0.47.12) for S3, WebDAV and Google Drive Library sources and backup replicas. Image builds now fail if a supported remote storage service is missing from the OpenDAL build.

- Right-click a collection card to recreate thumbnails for the models directly in that collection.

- Model details are in Overview and mesh measurements and checks are in Source info, freeing the full preview pane for the viewer.
- Model Overview uses larger text and a readable Collection path. File and Revision navigation stays in the inspector tabs.
- Model Details tabs wrap in narrow inspectors. Overview shows the Model description and a shortcut to the recommended Revision. The description editor offers Write and Preview tabs for Markdown.
- Source 3MF project settings appear in Print settings, separately from recorded Revision settings.
- G-code layer controls fit above the camera toolbar in short Model previews.
- Right-click a Collection card to rename it in place or edit its cover. Preview a collage of up to four Models, upload an image, or restore the automatic collage.
- The Model tag editor opens with the tag field focused. Edit details starts at the Name field, aligns the Collection picker, and keeps tag suggestions inside the scrollable editor.

- The Revisions tab shows print results and time in the list. Notes and actions follow the selected Revision, with print setup and G-code file details available on demand.

- Printer artwork cards use a dark background in dark mode.

- Klipper Status now includes an administrator console with printer replies and loaded macros. Select a macro to supply its parameters before sending.

- Fleet admins can see waiting jobs that have no assigned printer in the queue and fleet totals. Replacing filament in an existing manual feed now saves and lets compatible work dispatch. Bambu printers preparing a print count as busy.

- Add to queue shows the selected Revision, plate, routing rule, destination and priority before saving. The queue list groups the Revision, destination, status and actions into columns, with routing holds written in plain language.
- Send to printer shows the Revision and named plates with their estimates before the printer choices. The same plate selection carries between Send now and Add to queue.
- Fleet Queue opens a routing map. Select jobs, routing rules or printers to inspect them, or drag a queued job to a printer and confirm its new destination. The dispatcher shows available capacity, and printing nodes show reported progress and time remaining.
- Bambu file transfers can resume the authenticated FTPS session on the data connection. Bambu LAN sends sliced Library projects intact and starts the chosen plate. A tracked project can also be started from the printer’s cache. Fleet Queue shows current work, progress, available time estimates, next jobs and dispatch holds per printer. The scheduler holds the next job while the previous dispatch awaits firmware updates.

- Bambu LAN uploads now use the configured FTPS connection timeout. Files can sync the printer’s cache and browse nested G-code and 3MF files. Status shows available chamber temperature, SD card presence and remaining print time.

- Open a printer from anywhere on its Fleet card. The roster shows work, routing holds, reported material colors, and available nozzle, bed and part-cooling fan readings alongside recent and queued prints. Fleet totals open the matching queue view or filter printers by readiness. Printer Status distinguishes idle machines from active jobs, shows a rolling history of actual heater readings and the reported part-cooling fan level, and can queue a saved Revision for that printer. Bambu Status groups the printer portrait and reported AMS trays beside the current job, live telemetry and recent runs. The job summary includes available layer counts during a print.
- Bambu LAN recognizes individually addressed external spools in firmware material reports and keeps their readings separate across incremental MQTT updates.
- Fleet Queue and Maintenance selects align their text and chevrons in Chromium's native picker. Bambu LAN forwards available nozzle and bed readings, targets and part-cooling fan levels. Moonraker reads the part-cooling fan when configured.
- Fleet cards keep status and temperatures inside the card with long job names. Fleet activity moves below the cards when horizontal space runs out.
- Printer details put machine controls, job actions and live feedback beside the heater graph. Hotend and bed history use aligned plots on a shared scale. Moonraker includes available controller history and shows material presets before you send a preheat command. The bed surface shows measured heights and variation, and operators with an automatic probe can measure the bed from the dashboard.
- Completed Vault prints have a **Queue again** action in Jobs. It opens the ordinary queue form with the original Revision, plate and printer selected.
- Printer Files has a folder explorer and searchable inventory. Operators can upload a saved Revision directly to the selected printer and inspect the transferred file before starting it. Jobs shows outcomes and durations, with the selected run’s evidence and actions alongside it. Both show the Model name for matched files. Materials & maintenance brings loaded feeds, service history and routing together. Diagnostics shows individual check results, and Settings tracks unsaved changes.
- The Moonraker Config editor keeps line numbers aligned on long files, including when a wide line adds a horizontal scrollbar. Selecting a different file opens its source at the top. Switch to Reported configuration to search the printer’s configuration sections without losing your file draft.

- Web captures can import directly from the browser extension. Pending Imports retains the result and opens the resulting Model. Captures that need a decision stay available for review. The extension remembers collection and tag choices and can be set to always review.
- Pending Imports shows saved destinations, simpler review controls, and single or bulk import actions for ready captures. Direct files appear as one selected file. The on-page panel fits its content and uses the marketplace title when available.
- The extension keeps the server URL, browser name and connection method while its popup closes to copy a pairing code. Pairing codes and API keys are never kept.
- Connecting the extension can grant the server and every supported marketplace in one Chrome prompt, so imports and the on-page button never ask again. With that switch off, each marketplace asks once, at its first import click, for all of its hosts together. Reopening the popup after choosing Allow finishes the connection that Chrome interrupted to show the prompt.
- The extension reaches more servers: `.lan`, `.home`, `.home.arpa`, `.internal`, `.intranet` and `.localdomain` names and Tailscale `100.64.0.0/10` addresses count as LAN and try HTTP, then HTTPS. A redirect to HTTPS on the same host is followed. Servers behind sign-in proxies such as Cloudflare Access or Authelia work after signing in once in a tab, and the popup offers that sign-in page or the server tab for accepting a self-signed certificate. Plain HTTP to a server outside the LAN needs explicit confirmation.
- Browser uploads go to PrintStash in parts, so a reverse proxy's request-size limit (nginx's 1 MiB default, Cloudflare's 100 MB) no longer caps model size. The extension halves the part size when a proxy refuses one.
- The browser extension previews marketplace files and images before importing. Choose which photos to keep and which one to use as the gallery cover. The floating panel stays focused on import, with History and Settings available from the browser toolbar.
- The floating import button no longer shows a label on hover. The icon-and-label style still displays its label.
- Opening Search keeps the collection and grid you were browsing. The Search sidebar searches the current collection and offers a switch to search the whole library and back. Recent searches can be removed one by one or cleared, and the AI Search status sits in one compact note. Switching sidebar tools no longer stalls the page and settles in 150 ms.
- The Filters picker leads with quick toggles for Favorites, Printed and similar candidates, then groups the remaining filters into Files and library and Printing with a distinct icon per filter and a summary of each active selection. A filter page can be cleared on its own.
- Model views fills the dialog with the selected image, separates renders from photos in the thumbnail strip, keeps the selected thumbnail in view, shows full view names and supports the arrow keys. Image controls in dark mode let the image show through.
- Library cards ease into new positions as Model Details opens or closes. Cards entering the viewport or changing rows on close move into their new cells alongside the departing panel.
- G-code previews colour each line by what the slicer says it prints (outer and inner walls, infill, top and bottom, bridges, support, skirt and brim) instead of a rainbow by height. A legend under Layers hides or shows each feature. G-code without slicer feature markers is shaded in one hue by height.
- G-code previews draw each printed line as a shaded tube as wide as the line itself, so a print reads as a solid object with visible layers instead of faint one-pixel lines.
- Favorites leaves the navigation rail: it is a Library filter, at the top of the Filters picker, and Collections no longer clears it.
- The 3D viewer shades Models in the library's preview look, with the same studio lighting as the card thumbnails, so a Model looks the same in its card and in 3D. Shared links use the look too.
- Settings → Previews → Preview look lets you try a colour or the floor grid in its sample cards without saving. Existing images re-render only when you select Apply look, and Discard returns to the saved look.
- Upload opens in place without re-rendering the Library, and its code loads in the background once the Library is ready, so the first Upload opens without a wait.

- The Library shows child collection previews in grouped rows, and selecting a collection checks its loaded Model cards. Clicking a Model in the tree reveals its card and opens the inspector.
- Model previews name each camera angle and mark the cover. The inspector preview can be resized and files can be downloaded or opened in the viewer from their rows.

- Library cards keep more of the Model visible: preview arrows and selection are smaller, and status sits in the image corner. An expand icon on card hover and in the details panel opens the full page. Model views adds previous and next arrows and centers its view indicator.
- 3MF files use their embedded picture as the automatic Model cover by default. Settings → Previews can render these covers instead. Existing automatic 3MF covers update in the background.

- Multi-angle previews render in the same pass as the cover, from the mesh it already loaded, on every native slot. A 60-file import with orbit views finishes in about a third of the time (239 s → 89 s on a 3-CPU host); a cover pass that stops early hands its views back so they are rendered again at once. Views follow the Model image quality setting (Compact, Standard or High) instead of a fixed 480 × 360, and Recreate all images rebuilds them with the covers; existing view sets update once in the background. A top or bottom view that would show only the edge of a plate is left out instead of failing the whole set.

- Model details now show the selected G-code revision’s print setup and named plate estimates alongside preview and delivery actions in Revisions. Inspector tabs lead directly into their content, and source-to-revision comparisons prioritize recorded values. Send and Queue carry the inspected plate into confirmation. Queue shows its per-copy estimates and revision test status, validates whole-copy quantities, and keeps the draft open during printer setup. Compare returns to its originating tab and summarizes empty print histories. Libraries without printers offer queueing and printer setup.

- Model-detail reviews have a repeatable desktop Playwright flow using existing Models and their actual files, covering tabs, preview modes, plates, revisions and dialogs with private screenshot, layout and metadata evidence for follow-up design audits.
- G-code previews use a slicer-style side panel with Layers and View tabs for plate cards, direct layer entry, camera and display controls. Expanding the preview hides the inspector to give the viewer more room. Plate choices stay available while loading or retrying a preview.

- New installations generate one thumbnail by default. Preview settings offer consistent oblique views for every Model, with optional top and bottom views; existing view sets update in the background.

- The browser extension popup puts pairing and capture first, with connection status in the header, a choice of pairing code or API key, and a direct review action after sending files.
- The Chrome toolbar popup has a consistent width, a searchable collection field, and a compact unsupported-page state. The new History and Settings tabs show previous captures and let users choose the on-page launcher style, position, and visibility. Pairing name conflicts appear beside the browser name, and the extension can attach explicitly selected files when a private URL cannot be downloaded.

- Model descriptions render Markdown in detail, inspection and shared views, with an edit preview. Browser capture can retain up to 64 publication photos, show them in the card gallery, and choose any captured image as the cover. Gallery transfers recover verified images, preserve source provenance, and remain included in Vault backups and portable exports.

- Browser captures can suggest an editable collection and tags, include a selected cover for every resulting Model, and show download and upload byte progress. Recovering an interrupted capture retains its original suggestions and verified files; a pending local cover must be selected again.

- Archive review identifies omitted images, documents and unsupported entries before importing Models, and explains how selected files and subfolders become Models and collections.

- New installations generate one thumbnail by default. Preview settings offer consistent oblique views for every Model, with optional top and bottom views; existing view sets update in the background.
- Flat-model previews now support arrow navigation through all five views and back to the cover. Single-cover and multi-angle cards share a larger image area, and the expanded gallery uses more room on large screens while fitting narrow displays.

- Preview settings now include the vault-wide multi-angle generation switch. Preview activity reports total, completed, remaining, skipped and failed image tasks across the library, including work waiting to enter the queue. Multi-angle orbits use the shared cover camera elevation; enabled generators refresh older view sets in the background.

- Library filters open beside the toolbar in a searchable picker. Search by category or value, combine selections, and see results immediately; resetting the picker preserves the current folder and search. Card context menus show the Model name once with concise actions for opening its page, showing details, Favorites and tags.

- Collection rows expand and collapse continuously as folders change, keeping the Model grid attached to their movement. Settings sections, Model detail tabs, Upload modes and main destinations use a stationary reveal instead of a zoom; interrupted selections continue from their current appearance.

- Nested folders read their Model page alongside child-folder listings. The measured first row starts downloading its authorized previews as soon as the page arrives, sharing those bytes with the cards. These thumbnails take priority over folder mosaics and revision details, while the first batch still fills the viewport. Shared application-shell code loads together with fewer startup requests, and the matched route's scripts load alongside its language catalog.
- Decoded Library previews and their card details appear immediately, without a second loading interval for placeholder and image fades. Shared framework code loads together to reduce startup requests while optional features stay deferred.
- Library cards reveal as soon as their own previews are ready. Release notes, Documents, bulk-selection tools and inspector editing controls load when opened, keeping the initial gallery smaller; the inspector header and close action remain available while its content loads.
- Library grids and tables size the first batch to fill the visible page and load subsequent pages as the reader scrolls, including scrollbar and assistive scrolling. Pagination shows a retry action only when a page fails.
- Search-index worker leases and progress no longer invalidate Library pagination. Catalog edits and search-generation activation still retire stale cursors.
- Collection mosaics read four authorized thumbnail references without loading full Model cards or counting the subtree. Secondary Library reads wait for visible collection previews to resolve.
- Library loading reuses eligible folder preview data, starts previews without waiting for card fades, and loads descriptions and dialogs on demand. Automatic folder scope resolves empty direct listings in one response while preserving bounded pagination.
- The Collections sidebar opens with a gentler ease and changes tools without zooming its contents.
- Search opens the sidebar and updates the global Library results; on phones the field appears above those same results. Favorites is a reversible filter that preserves the query, sidebar, toolbar and card layout. Explicit AI and image-search tools remain available.
- Workbench sections share one sidebar width and preserve its position when navigating to Settings. Settings navigation uses the same sidebar, and section, tab and card transitions follow a shared motion pattern with reduced-motion support.
- The frontend adopts the OpenDesign workbench: a compact navigation rail, neutral surfaces, square controls, technical library cards, and a wider model inspector. Model facts remain beside the preview while tabs change; inspecting another G-code revision changes the displayed settings and send selection without changing the stored recommendation. Source hashes are available in Files.
- Settings follows one compact layout in every section: each setting shows its label and help on the left with the control on the right, statuses are plain text, and buttons carry no decorative icons. Single sign-on, About, Imports, Backups, Maintenance and Background work use the same grouped sections. Automatic backups and SSO options are switches, model card metrics are three dropdowns, and paired browsers are renamed through an explicit Rename action.
- Trash shows its retention as one line above the deleted items, so it stays in reach with a long list; Save becomes available only after a change. Rows show their files, size and dates as plain text, and Delete uses the same outline button as other destructive actions.
- Settings controls come from one shared set: every button has the same size and weight, destructive actions use one outline style with a red label, toggles are one square switch, statuses are plain text, and notices are neutral panels instead of tinted boxes. Library sources list each source like other Settings lists with Scan now, Edit source and Remove….
- Dropdowns open one consistent menu across the app, matching the Sort and Display menus: a square popover with compact rows and a check on the chosen value. Browsers without customizable select keep their native list.
- Client navigation uses TanStack Router with the existing URLs, authentication, and Query cache. Larger loaded library grids use TanStack Virtual to limit mounted cards while retaining cursor pagination, selection, and return-position restoration.
- Sign-in and first-run setup share one frame and one field style. On the Storage step, Continue runs the storage check itself and moves on when it passes; Check storage remains for checking without leaving the step. The Account step reports every invalid field at once, Review labels Email plainly, lists the previews folder and offers Edit account and Edit storage, and the final button reads Create account. A refused sign-in no longer marks both fields invalid, and the sign-in page explains that another administrator resets a forgotten password in Settings → Users.
- Storage folders use one name everywhere: "Your files" and "Previews" in setup, its review and Settings, with a note that Docker installs enter the path inside the container. A failed storage check shows "Needs attention" like a passed one shows "Storage ready" and marks the folder it names. Remote providers explain their deletion behaviour in one plain sentence instead of tier names, and beta connections say so. Setup marks completed steps clearly, and the sign-in recovery hint sits below single sign-on.
- Library motion flows instead of cutting: the details panel eases in from its edge and leaves the same way, pointing it at another Model swaps its contents in place, opening the collections pane eases it in, and a filter, sort, layout or pane change settles the results in place. Cards no longer slide in again when the grid reflows or scrolls them back into view. Opening a folder from the tree, a breadcrumb or a folder card resolves it in one lookup instead of two.
- The background engine uses DBOS 3.7.0 (was 3.3.0). On first start it updates the disposable engine database schema, and queued Jobs resume. Stop every API and worker process and restart them together on the same image. DBOS 3.3.0 is not guaranteed to read the migrated engine database: to roll back, stop every process and discard the engine state (the `-dbos` SQLite sibling with its `-wal` and `-shm` files, or the PostgreSQL `dbos` schema) before starting the previous image; Jobs are recorded in the application database and are submitted again.

### Added

- Attach guides, photos and videos to individual Models under Files → Attachments. Preview PDFs and images, and download videos and other files. Documents follow the Model when it moves Collections or goes to Trash. Multipart Guides also accept MP4 and MOV.

- **Moonraker configuration editor.** Printer administrators can browse, edit, and verify saves to existing configuration files. The editor keeps local drafts when a conflict needs review.

- **Klipper printer controls.** Operators can home or jog individual axes, feed or retract filament once the primary hotend is ready, and adjust the part-cooling fan, print speed, and extrusion flow when available.

- Review folders and archives as separate Models or a Multipart with named pieces. Preserve selected guides and images as Documents, retain completed results when retrying, and open saved results from Tasks. Folder review is bounded to 256 MiB and 2,000 files; original files remain unchanged.


- 3MF projects show bounded saved printer, material, nozzle, layer, wall and infill settings, with per-plate estimates when present. File estimates remain separate from provider estimates and measured print results; original project bytes are unchanged.
- Opt-in corner import panels for MakerWorld, Printables, Thingiverse, MyMiniFactory, Cults, Thangs, Creality Cloud and MakerOnline publications, with per-file transfer recovery, owner-scoped capture history and direct links to Pending Imports review. MakerWorld profiles retain allowlisted provider estimates and link related, accessible Models without merging them.
- Advisory geometry checks, an import-readiness summary, and source/license summaries expose existing evidence without certifying printability or interpreting license terms.
- Sliced `.gcode.3mf` archives are G-code Revisions: import or attach them, retain the original download, recommend a revision, preview its plates, and choose a plate to send, queue or batch. Printer history retains the selected plate. Existing explicit sliced archives are recognized during upgrade.

- Custom recovery pages distinguish missing content, restricted access and connection failures, with retry and return actions that match the workbench.
- Model cards offer lightweight multi-angle previews with deliberate arrows and an expanded gallery, including Top/Bottom and shape-aware planar views. Visible-image admission, intent-based prefetching and bounded background generation preserve primary covers and avoid hover-triggered geometry downloads. Generation has its own Background work control (`VAULT_DERIVATIVES_PREVIEWS_ENABLED`). See [preview behavior and limits](docs/model-previews.md).

- Model covers can use an uploaded PNG/JPEG/WebP, the current 3D view, or an available source image. Chosen covers survive thumbnail regeneration and source-image changes; Reset to automatic restores the latest generated thumbnail. Cover edits support conflict review and are included in backup, storage migration, and purge.
- **Multi-plate G-code previews.** Browse the sliced plates inside Bambu Studio and OrcaSlicer `.3mf` and `.gcode.3mf` files, including exports without source meshes. Choose a file and a plate in the G-code viewer; ordinary G-code revisions keep their existing preview.

- CTB (v2–5) and GOO (V3.0) resin slices can be uploaded as source files with embedded previews and available layer height/count, exposure, estimated print time, resin volume, printer and slicer metadata. Original printer bytes remain downloadable. Resin printing and layer/toolpath simulation are not included.
- Collection Documents accepts spreadsheets, Word files and arbitrary binary attachments, including other resin formats, with original-byte downloads.
- Background work on SQLite starts as soon as it is queued instead of at the next poll: the image patches DBOS with hash-checked queue notifications, on by default. A 60-file archive's thumbnails finish 2.5 s sooner on a 3-CPU host, and an idle server uses 2% of a core instead of 11%. Set `VAULT_JOBS_SQLITE_QUEUE_NOTIFICATIONS=false` to return to polling. PostgreSQL is unchanged.

### Security

- A TAR upload or URL import can no longer exhaust the server's memory or CPU with a few hundred bytes. TAR headers are read with fixed caps: oversized long-name or pax headers and unknown member types are refused, folders and links count toward the entry limit, the whole unpacked stream is held to the archive size limit, and cancelling an import stops its archive check.

### Performance

- Thumbnails for an imported archive finish sooner: search indexing of the new Models now waits until their thumbnails and measurements are done instead of competing with them for the database. New Models become searchable shortly after their thumbnails appear.
- Mesh processing no longer stalls behind a job that has already started: admission could read a just-admitted job as still waiting, and every later job then waited for it to finish.
- Background discovery creates each batch of Jobs in one database write instead of one per Job, so it waits less behind thumbnail publication during an import.
- Search indexing of an import's new Models no longer starts early in the gap between two batches of thumbnail work, where it slowed the remaining thumbnails by about 5 s.
- The default number of simultaneous mesh jobs is now one per usable CPU (it was one more). With admission no longer stalling, the extra job only competed for the CPU: on a 3-CPU, 8 GB install a 60-file archive's thumbnails finish in 38.7 s instead of 44.9 s, at the same CPU cost. `VAULT_MAX_RENDER_JOBS` and *Models processed at once* still override it.

### Fixed

- Search groups filters and print history in one draft with an explicit Apply action. Library and Search use the same native sort control.
- Settings shows the active section in the fixed navigation bar while its content scrolls.
- Background work identifies the Model and Artifact behind recent derivative failures, including older jobs, and shows when each attempt failed.

- Desktop Search keeps the global header and filters visible while results scroll.
- Statistics, printer settings, and notification forms use the shared selection controls. Notifications and Spoolman use the standard settings switches.
- Remote storage, notification channel, and production estimate forms keep Cancel and their primary action in a consistent footer.

- Statistics excludes the internal `__external__` model from rankings while keeping its jobs in the totals. All-time activity charts handle monthly data.

- Background mesh thumbnail generation uses temporary space on the PrintStash data volume, so a full system temp directory no longer blocks it.

- The browser extension launcher can connect to HTTP PrintStash servers on marketplace pages that upgrade insecure requests to HTTPS.

- The desktop Pending Imports sidebar links to the full inbox, including when the queue is empty.

- Long Model names, Revision labels, and G-code filenames fit in the model details, queue dialog, and upload form. Revision numbers and measurements stay together in the revision table.

- OctoPrint shows Resume when a running job is paused externally. PrusaLink records an observed print as completed when the firmware retires its job details at the end of the run.

- The browser extension popup improves contrast, puts credentials before the browser name, and provides keyboard-accessible file selectors that show the selected filename.
- Partial imports show every file result and its failure reason. Expired browser staging prompts a fresh capture, and collection selection is distinguished from physical storage.
- Slicer handoff remembers the current user's browser preference, retains a download fallback for the selected Artifact and distinguishes a requested launch from a confirmed opening.
- G-code previews draw the printer bed where the print really sits on it, and frame the printed object rather than the start-up purge line, which used to push a print to one side of the view.

- Opening or closing Upload or New collection no longer makes Library cards and thumbnails flash.
- Generated Model covers and gallery views share a slate material and rim lighting on CPU, WebGPU, and STL fallback paths.
- Embedded slicer renders fit inside Model cards and image previews. In dark mode, a light backing keeps transparent plates visible. The preview API identifies these images as `slicer_render`.
- Uploaded, source and embedded 3MF photos fill Model cards and the inspector image preview. Generated views keep their margins, and the expanded gallery shows the full image.
- Expanded galleries use 1280 px generated views and load a separate strip of small thumbnails. Meshless models omit the geometry measurements panel.
- Meshless sliced 3MFs open directly in the G-code viewer and show available plate estimates and embedded gallery images. Large cover previews use the original cover resolution when available.
- GPU-generated Model covers use the same framing as CPU covers, including for rounded and diagonal shapes.
- Large sliced plates no longer hit the former one-million-segment preview limit. Arc rendering uses bounded curve error, and typed geometry storage supports up to four million segments without dropping layers.
- Model detail retains matching plate selection between source and sliced previews, keeps common view controls in reach, and labels measurement scope and illustrative bed placement. Sliced archives now recover shared print settings and per-plate estimates, including when existing metadata is reprocessed.
- Model detail keeps plate cards in the same place across 3D and G-code, aligns camera viewpoints and preview edges, and groups toolpath view options and bounds for easier comparison.

- Saved multipart descriptions stay visible in the overview. Multipart member names wrap without clipping, and the mobile composition editor keeps Add variant and Save changes at the shared touch-target size.

- Captured-source conflict recovery stays inside the edit dialog, keeping review and retry controls reachable. Keyboard focus remains on its card when a growing Library switches to virtual rows.

- Profile conflict reviews remain accessible inside the edit dialog, and cancelling a new profile returns keyboard focus to its creation button. Native dropdowns follow the app’s shared cursor preference.

- Collection previews remain visible during background Library refreshes, routine count updates no longer flash an Updating label, and Add tag is visible without hovering.

- The Library now refreshes automatically after catalog changes or expired browse cursors, including paged galleries. Updates preserve the reading position, wait until selection ends, and no longer require a Refresh library banner.

- Completing a ZIP import no longer leaves the Library empty with a request error when it interrupts an in-progress refresh. Interrupted reads recover automatically while preserving the displayed Models and reading position.
- Library refreshes recover automatically when an ongoing ZIP import changes the catalog during a read, keeping the displayed Models and reading position instead of showing a stuck request error.

- Model card arrows return to the cover in both directions and skip the repeated default camera angle. The expanded gallery keeps every generated view available.
- The login card is centered in the viewport, with scrolling preserved on short screens.

- Multi-angle preview controls stay readable in light and dark themes. The view count remains visible beside a separate angle label, arrow hover respects reduced motion, and the gallery uses the app's normal closing transition.

- G-code print settings use the selected build plate's bed temperature, including Supertack and textured plates, instead of always reading the hot-plate preset. Existing G-code metadata refreshes automatically in the background (#606).

- Model previews use a raised three-quarter camera and more directional studio lighting to reveal cavities and surface depth. Tall and narrow parts retain their upright view instead of being mistaken for flat plates.

- Real Library cards now reveal after they mount on both first load and cached returns, including development effect replays. Loading placeholders can no longer consume the entrance before the real cards appear. Search and Pending sidebar changes keep their stationary handoff; Favorites filters the cards without fading the whole page.

- Collection navigation no longer inserts a temporary subcollection gap above existing Model cards. Settings stays reachable from the rail and restores its section sidebar; Collections correctly exits Favorites.

- Library navigation uses one calm, interruptible reveal for cached folder visits, Back/Forward, and filters. New previews and loading covers fade into place instead of popping; cached images remain visible.

- Library cards and results appear at their final size with a brief fade instead of shrinking and growing when a folder opens.

- The API prepares route and validation metadata and collects initialization objects before accepting traffic, avoiding synchronous initialization and early full-collection pauses across concurrent first requests.
- Derivative Jobs that fail before claiming an output now record the failure with the normal backoff and attempt limit, preventing immediate rediscovery loops while retaining completed outputs.
- Library preview updates no longer flash a refresh banner or hide the details-panel toggle. The displayed list and open inspector stay in place during background refreshes; explicit refreshes and failures keep their feedback.
- ZIP and model selection searches keep the search icon inside the field. Selected entries use neutral highlighting, and the ZIP destination picker and import actions stay visible in the dialog footer on narrow screens.
- G-code preview views stay where you put them: choosing Front or Top, fitting, or changing layers no longer snaps the camera back, and orbiting still works after the top view. Layers are browsed like a slicer: a vertical layer rail with step buttons, the layer number and its height, plus a This layer toggle that shows only the current layer. A compact bar holds the view menu, fit, travel and bed; scrolling zooms.
- Mesh processing logs which 3MF reader read each file and, when the XML reader stood in for lib3mf, why (`mesh_phases`, `printstash_mesh_3mf_reads_total`).
- 7z archives with more than one folder (non-solid, appended or split into blocks) import instead of failing as invalid.
- Uploads interrupted by a crash or restart before they were recorded no longer stay in staging forever: on startup the API removes unrecorded uploads older than a day.
- API key and OrcaSlicer command copy buttons work on HTTP installations without the secure Clipboard API, with a visible error if the browser refuses copying.
- Confirmed Trash purges reclaim owned files, thumbnails and multipart covers on guarded local/FUSE storage using hash-checked quarantine. Previously blocked guarded cleanup intents are retried; changed objects and external originals remain protected.

## 0.15.1

**Back up before upgrading and restart every API and worker process on the same
image. Changed recipes refresh metadata and previews in the background; Similar
Models recomputes fingerprints on its next analysis. Rollback requires the
pre-upgrade backup.** See [0.15.1 upgrade notes](UPGRADE.md#0151-notes).

### Added

- **Multi-plate 3MF projects show their plates.** A Bambu Studio, OrcaSlicer or Creality Print project lists each plate on the model page with the slicer's number, name, object count and saved preview. Choosing a plate shows only that plate's parts in the 3D viewer; All plates shows the whole build. Existing 3MF files are read in the background.
- **GLB, glTF, PLY, Rhino 3DM and FBX models.** Upload, import or scan `.glb`, `.gltf`, `.ply`, `.3dm` and `.fbx` files like STL and OBJ: they get a thumbnail, measurements, the 3D viewer and similar-model analysis. Each format's own unit and axes are converted to millimetres with Z up, so a part reads at the same size and orientation as its STL. A `.gltf` must embed its buffers.
- **7z, RAR and TAR archives.** Upload or link a `.7z`, `.rar`, `.tar`, `.tar.gz`, `.tgz`, `.tar.bz2` or `.tar.xz` archive and review its models exactly like a ZIP, with the same size, entry and path limits.
- Model Overview shows each file’s SHA-256 in place of the AI caption panel, with its geometric SHA-256 when a current whole-mesh fingerprint is available. Compact seven-character hashes reveal the full value on hover and copy the complete SHA with one click.

- Library filters use compact dropdowns for upload dates, print history, file types and printed status. Date fields offer calendar pickers, file formats support multiple selections, and printed status offers All, Printed and Not printed using the same checkbox rows and count badges as the other facets. Printer location and Tags share these rows, including single-choice location selection and searchable tag multiselect. Neutral picker buttons show selection counts, while blue chips below show the active values.

- Filament and printer profiles use compact summaries and collapsible details with inline notes, an explicit editor and searchable slicer settings from G-code. Equal configurations are grouped with their source files, different presets and values remain separate variants, and print settings stay with each source file. Existing files are refreshed in the background. These are observed print settings, not restorable slicer preset backups.
- Builds is now reached from Multipart Models through Create build and Build history, keeping manufacturing out of general navigation while preserving existing runs and viewer access.

### Fixed

- Creating a subcollection waits for its parent to finish loading, so a quick submission is no longer silently ignored.

- Multipart sets can be selected in Library grid and list views, including select-all, and moved to Trash with confirmation while keeping their Models, files, revisions and guides. Trash restores the complete grouping with its parts and cover, supports selection alongside Models without ID collisions, and offers permanent grouping-only deletion through the normal guarded cleanup lifecycle. The detail header exposes deletion alongside consistent edit, build and history buttons. Build history and creation share the app’s framed work surface, with source-set context, responsive actions and clear loading and empty states.

- Library actions for Similar models and New collection are visible beside Filters in the library toolbar, wrapping within the same area on narrow screens. Models and folders offer direct selection checkboxes in grid and list views. On devices with a mouse, card checkboxes appear on hover or keyboard focus and remain visible during selection. Touch devices retain visible controls. Batch actions appear after the first selection and close when the last item is deselected.

- Buttons, links and clickable controls consistently show the arrow cursor, using shared action and disabled cursor tokens. Text editing, dragging and resizing retain their appropriate cursors.
- Settings → Imports links directly to the published PrintStash Chrome extension, alongside its source instructions.
- Multipart Models with uploaded covers can be deleted on Unraid/FUSE and other Guarded storage. Removing or replacing a cover also works: PrintStash verifies its recorded content hash, retires the reference, and retains the image bytes when safe physical deletion is unavailable. Unverifiable ownership returns storage guidance instead of a generic server error.

- Detail tabs keep keyboard focus through route changes, mobile Library sort and display menus stay open, and touch previews reserve enough space for interaction.

- Keep the ZIP and multipart model browsers steady while changing folders, with coordinated content loading, directional transitions, and reduced-motion support.

- New multipart sets let you browse collections, search and select Models before creating the set. The explorer shares search, breadcrumbs and selection cards with the ZIP importer, retains choices between folders and pages, selects whole folder trees through their checkboxes, and saves the selected pieces together. The destination dropdown shows readable folder names and full paths.

- Already-processed linked STL files show current storage-access failures in the viewer and their Source Files card, with safe credential guidance instead of a generic server error and no extra probe.

- New library thumbnails crossfade from their placeholder after decoding, while cached images stay visible on revisits without another download.
- Source File retry actions have visible button boundaries. Narrow cards give filenames more room, and mobile 3D toolbars no longer cover loading or error messages.

- Model details retain storage failure guidance in the 3D viewer and Source Files. Long filenames, error explanations and retry controls fit narrow panels.
- The Model Similar tab uses the same section headings, surfaces and compact empty states as the other detail tabs.

- Collapsing All Models hides its folders as well as root Models, including folder-only libraries, and preserves branch expansion when reopened.

- Remote storage checks explain expired credentials, rejected authentication, missing permissions and invalid signatures. Connection warnings include recovery guidance without exposing provider details or ending the PrintStash session.

- **Previews, metadata and 3D views work again on hosts whose kernel or container predates pidfd (Linux 5.3+), such as some NAS systems.** Since 0.15.0 every native mesh worker failed there; workers now fall back to process-group supervision and the server logs a warning once.
- Failed previews, metadata and 3D views explain the cause in plain terms (unreadable file, too large, processing stopped, storage unavailable) instead of a misleading server-connection error, and outputs that failed for the same reason share one explanation.
- Similar comparisons keep aligned review actions, larger shared-scale previews, measurements and match evidence together without nested information dropdowns. Match rows show their explanation directly beside a clear Compare action, with a side-by-side comparison pictogram in place of the exchange arrows.

- Language choices open in a framed menu with keyboard navigation and return focus to their button. Saved views uses the full quick-access row with a visible open state and compact search focus.
- Model and collection names open a compact editor beside the title with Save and Cancel. Renaming keeps Add tags, Favorite and the page controls visible; full Model details remain a separate action.
- Similar models opens on visual matches with direct review tabs, separate analysis settings/history, readable pair previews and clear confirmation actions. Comparison links retain review filters, and empty states describe the selected review state accurately.
- The Model Similar tab keeps every review state visible without a horizontal scrollbar, with consistently sized action buttons aligned below the states in narrow panels.
- Library filter loading stays aligned with the filter controls without adding an empty spinner row.
- Wiki links open the PrintStash documentation site on desktop and mobile.

- Desktop Library filters open beside the results with active criteria and expanded dates visible, while collection browsing keeps quick access to Favorites, Saved views, Printers and Trash.
- Library tools opens beside its button and preserves Similar models, New collection and selection. My workspace keeps Builds and Statistics separate and avoids duplicating the Library printer shortcut.
- Keep the rename pen vertically aligned with Model and collection titles, including wrapped names.
- Empty collections offer an upload into the current folder; read-only members see permission guidance, and active filters offer filter recovery.
- Multipart member cards keep Model names readable when file badges wrap on desktop.

- Builds and Pending Imports now provide visible starting links and guidance for creating a build or capturing a model URL.

- Collection delete confirmations explain that folders cannot be restored and their Models recover from Trash into All Models.

- Keep multipart set names and counts readable on narrow screens by placing header actions below the title.
- Backup uploads explain invalid filenames, damaged archives, and existing copies so operators can correct the file and retry.

- Member Settings explain administrator-only remote storage access, omit unavailable version information, disable update checks that require an administrator, and explain why backup controls are unavailable.
- Empty Statistics periods explain that reports use completed jobs and offer a direct link to manage printers while keeping the period controls available.
- Canceling a new filament or printer preset discards its draft and returns keyboard focus to the New button. Collapsing the form still preserves a draft for later.
- Collection history and Recent folders follow stable identities after heading or bulk renames. Unavailable destinations offer explicit recovery instead of showing an empty library or unrelated results.

- Recent folders now opens inside the screen edge, and long collection paths
  wrap within the Model Overview panel without horizontal overflow.
- Collection and Model headings offer a pen button and double-click shortcut
  for renaming, while respecting editing permissions.
- Backup settings keep titles and translated action labels readable on narrow screens.
- Members no longer see a permanently loading server version in Settings; storage settings explain when administrator access is required.
- URL capture now explains invalid links, and offline printer errors identify the printer connection instead of blaming the PrintStash server. Offline controls explain their connection requirement; transport details remain in Diagnostics.
- Notification channel and Spoolman form fields expose their visible labels to assistive technology and focus correctly when their labels are clicked.
- The collection access picker uses an opaque surface and opens outside its Settings card, keeping options readable and reachable on narrow screens.

- Dropdown menus stay on screen on narrow and short displays, including Statistics customization and Model actions. Statistics options remain above the page header in very short windows.
- Builds is reachable from the account menu and mobile More sheet. Inbox, Builds,
  Search, and the getting-started guide have distinct, translated browser titles.
- Add printer setup scrolls within short screens so every field and action remains reachable. Its dialog is announced by its title to assistive technology.

- Saved-view naming dialogs focus the name field immediately; renaming has a visible accessible label and selects the existing name for keyboard replacement.
- G-code layer controls remain usable across the full slider on phones. Mesh-only zoom, reset and dimensions overlays now appear only in the 3D model view.

- Completed uploads identify whether they created a Model or saved to an existing
  one, with a visible completion notice and Open Model action. The result link
  remains available in Notifications after reloading.

### Performance

- **Similar models analysis scales to large libraries.** Each fingerprint now keeps a compact surface cloud, and pairs whose clouds are clearly apart are rejected in milliseconds instead of being verified for seconds; pairs that pass are verified exactly as before. A single-body Model is compared once per pair instead of four times; parts of two files already proven identical, rescaled or mirrored are not compared again; outcomes are reused from the other side and by later runs; and pair checks start from the pre-loaded mesh worker. A seven-Model test library went from 21 minutes to under 2.5, and an 18-Model one from over an hour to 9 minutes, with the same matches. Existing fingerprints are recomputed once by the next analysis to add their cloud. The clouds also order each shortlist, so look-alike designs no longer crowd out a real copy: in a 200-Model library of near-identical families, every planted copy was found (one was missed before) in the same time. Pairs are now verified several at a time: the similarity lane's concurrency sets how many, and by default it follows *Models processed at once* (derived from the machine's CPUs and memory; it was 1), each verification still admitted against the native memory pool, and a pair shortlisted from both sides is verified once. That 200-Model library went from 78 to 24 minutes with the same matches.

- Task Center batches job-change notices and checks active work every ten seconds while its events connection is open, with one-second polling when disconnected.
- Mesh workers check cancellation before each output publication instead of forcing a database read for every output fragment.
- Storage publication acquires its locator lock once per reservation while preserving the durable reservation and receipt needed for recovery.

- Local AI model warm-up stops re-reading its settings every second while there is nothing to warm, and wakes as soon as a search needs a model.
- Imports read collections less: a file's collection path is resolved once per commit instead of twice, and search finds every collection above a Model in one query.
- Search updates share bounded preparation across overlapping Model and collection changes while retaining independent retry checkpoints.
- G-code metadata and toolpath previews start once an import settles instead of re-checking for work every few seconds while Models are still arriving; mesh thumbnails still start during the import.
- The background job engine on SQLite skips a connection check on every queue look, about a quarter fewer engine database statements during an import and a third fewer when idle.
- Mesh workers spend about 10% less CPU: each starts with its preloaded libraries frozen for garbage collection, reclaims memory without starting a helper process, and is watched for memory with a cheaper read.

- Pull request CI runs the full frontend tests in parallel shards and splits the longest backend partitions, preserving the required checks and separate Deep CI coverage.

## 0.15.0

**Back up before upgrading to 0.15.0. Every model file will be re-derived in
the background; a large library on a 4 GB NAS can keep the CPU busy for hours.
DBOS 3.3.0 and application database migrations require restoring the pre-upgrade
backup to roll back.**

Stop all API and worker processes before upgrading them together. Source
installations require Python 3.14 or newer; Docker images include the runtime.
See [0.15.0 upgrade notes](UPGRADE.md#0150-notes).

- **The Unraid template starts again with the GPU field left blank.** Unraid
  passes an empty Device field to Docker as `--device=''`, which stopped every
  install without a GPU before it started. The Intel or AMD GPU is now an
  optional **GPU: Intel or AMD (optional)** field shown with the main
  settings: enter `/dev/dri` or leave it blank for the CPU. Existing installs
  that entered `/dev/dri` in the old field keep working; to switch to the new
  field, update the template, enter `/dev/dri` there and remove the old
  Device entry.

- A GPU mapped as `/dev/dri` is now usable without naming its group. The
  container used to drop every supplementary group when it switched to
  `PUID`/`PGID`, including the host's render group and any `--group-add`, so
  Intel and AMD GPUs were visible but could not be opened and work stayed on
  the CPU. It now runs in the group that owns each `/dev/dri` node and keeps
  groups granted with `--group-add`.

- Thumbnails drawn without a GPU take less CPU: the renderer now tests only
  the pixels each row of a triangle covers instead of its whole bounding box,
  most of which a long thin triangle leaves empty. The thumbnails are
  byte-for-byte the same, so nothing is regenerated.

- STEP parts in the Docker image get their exact B-rep volume and similarity
  fingerprints again. The image lacked `libgl1`, which OpenCASCADE's binding
  loads even without a display, so every B-rep read reported STEP as
  unavailable. The image build now fails if that binding cannot load.

- Thumbnails, measurements and previews of a ZIP's Models now start while the
  rest of the ZIP is still being imported, instead of after its last file. The
  import still shows every Model almost as soon as before, because the derived
  work looks for new Models every two seconds
  (`VAULT_JOBS_PACED_DISCOVERY_SECONDS`) rather than after each file. Search
  indexing still waits for the import to finish.

- Importing a ZIP no longer wakes the derivative passes after every file. They
  would only wait for the import to end, so they now stay asleep until it does,
  leaving the database to the import, so large ZIPs import and finish
  processing sooner.

- A ZIP prepared while the server's clock stepped back (an NTP or virtual
  machine time resync) no longer stays at *Queued* forever: the Task Center
  now offers *Choose files* as soon as the preparation ends, whatever time the
  server stamped on it.

- Administrators choose how many models are processed at once on Settings →
  Background work → Worker settings. *Automatic* keeps the CPU-and-memory
  default; a chosen count may go up to what the native memory pool fits,
  overrides `VAULT_MAX_RENDER_JOBS`, and applies without a restart (separate
  worker processes apply it when they restart). *Use default* clears it.

- The default number of simultaneous mesh jobs now follows CPUs and memory:
  one per usable CPU plus one, no more than fit the native memory pool, up to
  eight. Two- and three-CPU installs used to process one file at a time and now
  run three or four, so large imports finish in about half the time.
  `VAULT_MAX_RENDER_JOBS` still overrides it; local AI inference keeps its own
  default of one job per two CPUs unless that variable is set.

- STEP measurements and previews no longer reserve the whole native memory
  pool. Each part is first admitted under 1 GiB, so STEP files are derived
  alongside other work instead of one at a time; a part that does not fit runs
  once more with the whole pool, and nothing is published twice. A new
  `mesh_escalation` log and `printstash_mesh_escalations_total` counter report
  those reruns.

- STEP files are tessellated at 0.05 mm instead of 0.01 mm, the precision the
  similarity fingerprints already used: about a quarter of the triangles, so
  STEP measurements, previews and viewer models are made roughly four times
  faster in half the memory. Dimensions change by under 0.1% and previews are
  visually unchanged. A STEP whose mesh exceeds the memory allowance is now
  reported as a resource limit rather than an invalid file. Existing STEP
  outputs are re-derived once; other formats are not.

- 3MF packages are read through lib3mf, the 3MF Consortium's reference
  library, instead of an XML tree: large plates read two to three times faster
  in a fraction of the memory, and packages that ran out of memory before now
  get their dimensions and volume. Coordinates are read in single precision.
  Packages lib3mf cannot read with the same meaning (extensions beyond
  production, mixed units, production parts without a build, geometry far from
  the origin) and arm64 installs keep the XML reader. 3MF memory claims and
  loader ceilings follow the reader that will run, and existing 3MF
  measurements, thumbnails and viewer previews are re-derived once; other mesh
  formats are not.

- 3MF thumbnails and measurements no longer reserve the whole native memory
  pool. The supervisor bounds each package's placed faces and parsed XML
  without parsing it, so small and medium 3MF files are derived side by side
  instead of one at a time. Fingerprint analysis, packages that cannot be
  bounded, and very large packages keep the whole-pool claim. A new
  `mesh_estimate` log and `printstash_mesh_estimate_duration_seconds` histogram
  report each claim.

- Library Back and Forward keep the same visible reading position when a
  revision notice changes the page height.

- Refresh library now recovers an initial read rejected by concurrent changes,
  even before the first page has loaded.

- Ingestion qualification returns idle capacity credits during drain instead of
  depending on the work heartbeat's timing. Active reservations remain protected.

- PrintStash now keeps a manifest for the Cosmos Cloud market
  (`azukaar/cosmos-servapps-official`) next to the other store catalogues, with the
  install dialog creating the first administrator and the same memory budgets the
  other stores pass. Nothing changes for existing installations; the store
  submission is a separate step, described in `catalogues/README.md`.

- SQLite installations temporarily poll interactive derivative work and its
  discovery passes more frequently after accepting a submission. Duplicate,
  delayed and backfill submissions keep the ordinary polling policy; the
  temporary interval expires after activity stops.

- The Model filters panel lists G-code below a divider, after the source formats
  it is sliced from, and writes formats as STL, 3MF, OBJ, STEP, DXF and G-code.
  Active-filter chips use the panel's names and values ("File type: G-code",
  "Revision: Needs test"), and material or printer names show as written.

- An upload into a library folder on a network or automounted share no longer
  fails with `storage_root_changed` when the share briefly reports a different
  identity while it reconnects. PrintStash re-checks the folder and retries the
  write once; a folder that was really replaced, or that disagrees again, is
  still refused (#210).

- Bambu LAN printers reporting zero or missing task IDs reuse their external
  print job across status updates instead of adding a row on every tick.
  Repeated completion reports no longer queue duplicate notifications, while
  an observed new run of the same file still creates a separate history row.

- An idle server uses about half the CPU again: only the ingest lane, where an
  upload or import waits to start, is still polled four times a second
  (`VAULT_JOBS_INTERACTIVE_QUEUE_POLL_INTERVAL_SECONDS`, 0.25). Derive, network,
  printing and reconcile lanes go back to once a second
  (`VAULT_JOBS_QUEUE_POLL_INTERVAL_SECONDS`, now 1.0). On a 4-core test server
  with 300 Models, idle CPU fell from 11.4% to 6.1% of one core (0.14.0: 6.1%),
  and uploads start as soon as before.

- Interactive background work can prepare its next queued job while the
  current job runs, using the existing queue and admission limits.

- Search projection waits for an import to finish while previews can start
  during the import. Its writes competed with the import for SQLite's single writer. A 300-file ZIP
  import on a 4-core test server took 60 s instead of 121 s (0.14.0: 55–67 s).
  Library browsing and filters do not depend on it.

- A valid 3MF too large to read within the preview memory budget is reported
  as too large to preview, not as a damaged file. Its XML parser running out
  of memory was recorded as `invalid_source`. The `invalid_source` message now
  says the file may be damaged or incomplete instead of asking you to check
  its storage.

- A ZIP over the upload limit says so, with its size and the settings that
  raise the limit, and the message stays in Tasks. The image's proxy refused it
  with its own page, which the app reported as a server it could not reach.

- Library titles and controls adapt to the available pane width. Cards use the
  full grid width, collection tags and description actions share a compact row,
  and description editing stays visible and usable on phones.

- Library filters keep their position while facet counts load, so a response
  arriving during a click does not lose the selected filter.

- Uploads wait for newly created tags to be saved, so a quick submission keeps
  every selected tag. Cancelling a draft ignores late tag acknowledgements.

- Restoring large unfiltered collection trees reuses subtree counts instead of
  repeating the same lookup for every descendant.

- Model metadata stays current when derivative updates arrive during an in-flight
  detail read, including revision comparison fields. Confirmed edit receipts
  with a different derivative snapshot trigger a fresh authorized read.

- Preparing-preview activity waits until the Library is ready before reading
  the background queue. Opening Notifications can still request activity early.

- Interrupted uploads remain in Notifications after reloading the page, so you
  can select the same file and resume the existing upload session.

- Mesh previews and geometry processing continue to work when a busy server has
  more than 1,024 files open. Compute connections also wait for replies and detect
  disconnected peers without the same descriptor limit. Warm workers preserve
  high-numbered resource permits and close every unrelated descriptor before
  processing a model.

- Native mesh processing now chooses a bounded concurrency default from the CPUs
  available to PrintStash. Explicit concurrency settings and shared memory
  admission continue to apply.

- An idle server on SQLite no longer uses more CPU the longer it runs. Each
  background-work lane keeps checking for queued work on a short interval, and on
  SQLite every check read the engine's entire workflow history, which the
  default 7-day retention grows into tens of thousands of rows. On a low-power
  mini PC that kept the server near 30% CPU with nothing to do. The checks now
  use an index (DBOS 3.3). PostgreSQL was not affected.

- **Background work no longer gets stuck after a restart.** Stopping or
  restarting PrintStash while a long job ran (a mesh, a backup, an import)
  could leave that job "running" forever. On lanes that run one job at a time,
  such as backups and maintenance, nothing else on the lane ran again until the
  next upgrade. Such jobs are now picked up and rerun after the restart. With
  separate worker processes, a worker that started after the backup being
  restored now registers itself again instead of having its jobs rerun.

- A job whose work had finished is no longer marked **failed** because the
  database was briefly busy (a locked SQLite file, a PostgreSQL restart) while
  its result was being saved. Saving the result is retried.

- Cancelling a running job no longer lets its lane start another job before the
  cancelled one has actually stopped, so lanes sized to the server's memory stay
  within their limit. A cancelled job whose work never stops still frees its
  lane after `VAULT_JOBS_EXECUTOR_STALE_SECONDS` (2 minutes by default).

- The admin **Background work** page and each reconcile pass read lane depth
  and active work without scanning the engine's whole history on SQLite (137 ms
  per read at 200,000 history rows, now under a millisecond).

- With a pinned executor id, a job that crashes the server is retried as many
  times as `VAULT_JOBS_MAX_RESUBMITS` allows (3 by default), instead of up to
  100 restarts.

- Background work does less redundant database work: submitting a job no
  longer reads the engine first, creating one no longer reads it back, the
  periodic check skips the 12 kinds of requested work that have nothing to
  repair (a third of its engine runs, and of the history they leave behind), and
  its two sweeps share one read. Per job that is about 10% fewer database
  statements on each of the engine and application databases.

- A reconcile interval that does not divide evenly into a minute, hour or day
  (for example 90 seconds) now runs at an even cadence rounded down, instead of
  firing twice in quick succession.

- Settings no longer re-measures **Storage insights** or re-checks **Server
  GPU** every time you open them. Both took several seconds to load; each
  answer is now kept for the session. Storage insights are measured again after
  the library changes or when you choose **Refresh measurement**, and the GPU
  status when you choose **Check again**. The last figures stay on screen while
  a new measurement runs.

- Adding a G-code revision to a model you uploaded no longer fails with "This
  model's source is remote and read-only" when a remote library source (S3,
  WebDAV, SFTP) has also indexed the same file. The revision is stored in the
  vault with the rest of the model. A model that only a remote source holds
  still gets that message.

- AI Search can run a second local text model: **all-MiniLM-L6-v2** (English,
  90 MB). It embeds a query in about half the time BGE takes and needs less
  memory, at slightly lower recall. BGE stays the recommended default; the
  model choice in guided setup now shows each model's size, languages and which
  one is recommended.

- AI Search preparation now shows its four steps (check library content, index
  passages, catch up on recent changes, verify the index), which one is running
  and what it does, and how many passages are waiting for a retry. A prepared or
  active index shows an **Index check**: entries indexed out of searchable
  entries, entries waiting for a retry or shortened to fit the model, the model,
  and when verification last passed.

- Local AI models use less memory: each worker now loads a model's weights once
  instead of twice and keeps a single tokenizer. Loading bge-small-en-v1.5
  peaks near 290 MB instead of 375 MB. Graphs still load only after
  their digest and structure checks pass, now through a pinned file
  descriptor, so a file swapped in after the check is never loaded.

- A local AI model worker may now use up to 4 GB (`VAULT_EMBEDDING_WORKER_MEMORY_MB`
  default 4096, was 1024), still capped by the model memory share (a quarter of
  RAM, so 2 GB on an 8 GB host). At 1 GB, indexing eight full-length passages
  with bge-small-en-v1.5 failed with `embedding_inference_failed`.

- Upgrading from 0.13.0 or 0.14.0 no longer requires draining derivation work
  first. Work still waiting under the old ordering is re-ranked on start instead
  of stopping the container in a restart loop with
  `derivation_queue_requires_drain`. Checked on real 0.13.0 and 0.14.0 data
  directories, including one with old-rank work queued.

- AI Search can run **multilingual-e5-small** locally: one model for about 93
  languages, including Spanish, with the best recall on the search regression
  corpus. It needs about 1.15 GB of worker memory (hosts with 6 GB of RAM or
  more). Guided setup shows a language count for multilingual models.

- A background-work engine database that DBOS cannot migrate (workflow rows but
  no migration record, left by an earlier failed first start) is now reported at
  startup with what to do, instead of looping on `table workflow_status already
  exists`.

- Upgrading an existing install no longer stops at startup with
  `derivation_queue_requires_drain` and "no such column: queue_partition_key".
  The check that waits for old derivation work to drain read the previous
  version's engine database with a client that expects the new schema, so it
  failed on every existing install, even with nothing queued. It now reads only
  the columns every version has; waiting work from the old ordering is
  re-ranked on startup.

- Adding a G-code revision to a Model that comes from a remote Library source no
  longer ends in "[500] internal_server_error". PrintStash never writes back to a
  remote source, so it now says so (409) and the dialog shows a readable
  explanation. In the same dialog, "Mark as recommended" is a star you fill
  instead of a checkbox next to one.

- Deleted models can be selected in Settings, Trash: tick several (or all) and
  restore or permanently delete them in one step.

- Large slicer 3MF files get a 3D view. A 20 MB Bambu Studio 3MF holds over
  100 MB of model XML, which hit a fixed 64 MB limit and showed "3D preview
  omitted due to memory limits". The limit is now `VAULT_MESH_3MF_MAX_XML_MB`
  (256 by default). A model with more triangles than the memory budget allows
  still needs `VAULT_MESH_MEMORY_BUDGET_FRACTION` raised; see `docs/compute.md`.

- There is a single PrintStash image, and it can use the GPU. The separate GPU
  image variants are gone: the one image on GHCR uses an NVIDIA, Intel or AMD
  GPU, or the WSL2 GPU, whenever the container is handed one, and runs on the
  CPU otherwise. Docker Compose, Unraid and the other app stores can now pass a
  GPU and set the GPU and system memory budgets
  (`VAULT_COMPUTE_MEMORY_MB`, `VAULT_MESH_MEMORY_BUDGET_FRACTION`,
  `VAULT_EMBEDDING_MEMORY_BUDGET_FRACTION`); see `docs/compute.md`.

- A model's 3D view opens straight away, even for a large mesh; the
  "Load 3D preview" button is gone from the model page.

- The library loads the next page as you scroll, so there is no "Load more"
  button to press. Loading starts a little before you reach the end, shows a
  spinner while it reads, and the button only comes back if a read fails or the
  browser cannot watch scrolling.

- Storage insights now show where your files live: the vault on this computer,
  and each library source with its type and connection, with the total held on
  this computer apart from what sits in remote storage such as R2. Library
  sources stay where they are, so only their previews and catalog count against
  the vault.

- Thumbnail and 3D-view generation now shows in Tasks. After an import or a scan,
  administrators see one "Preparing previews" task counting what is left, which
  completes when the queue empties instead of the work being invisible.

- The library no longer asks you to refresh when it changes. In a view that is a
  single page, a new Model or folder eases in where it belongs and a change in
  another folder only updates the counts; the notice remains only deeper in a
  long list, where reloading every page read so far would move your place.
  Changes are noticed within about ten seconds.

- A 3D preview that cannot be made now says why. A model over the preview size
  limit, a file that is not a valid 3D model, a STEP file that will not convert
  and a source that cannot be read each have their own message, instead of
  "Something went wrong reaching the server".

- A scan of a remote source reports its progress while it lists the bucket: the
  task shows how many files it has found and which folder it is in, instead of
  a bare "running" for minutes.

- **Filters work in a folder that only holds folders.** The filter options and
  their counts now describe the whole folder tree below you, and applying a
  filter searches that tree, so the root of a library no longer offers nothing
  to filter. An unfiltered folder still lists only its own Models. Print
  history and Uploaded now look and behave like the other filter groups.

- A remote scan that finds no model file now says so on the source card, naming
  where it looked (S3 paths are case-sensitive) and linking to the connection,
  instead of ending quietly at "+0 added".

- Library sources can be edited. Each source card has an Edit button to rename
  it and change how it maps to collections. A mounted folder can be pointed at
  another folder, and a remote source at another path inside its connection
  while it has indexed nothing. A remote source now shows its connection and the bucket or
  host it reads (for example `R2Test · test/PrintStash/`) instead of the
  internal `source://1/`.

- Applying a filter no longer rebuilds the collection tree. Its rows stay put,
  the counts dim while they reload, and each count that changes ticks toward
  its new value.

- Picking a filter value no longer hides the other values of its group, so you
  can add a second file type (or any other value) without clearing the first.
  While a filter is on, the view lists the matching Models only, without the
  open folder's subfolders beside them.

- Starring a Model, or regenerating covers, no longer shows "The library has
  changed" on every open library. Only edits that can change a listing do.
  Reloading reopens the path to the open folder and the six folders you opened
  last, not every folder of the session.

- Cards now ease in one after another when you open a folder, even when
  everything is already cached.

- **Settings → GPU shows what the server can reach.** Administrators get a
  Server GPU card saying whether a GPU is accessible from the API, with its
  device, backend, driver, memory budget, capabilities and recent activity, or
  the reason there is none.

- Saving a collection description no longer reloads the collection tree or the
  library, and the Tags, Upload and New multipart set dialogs no longer open on
  an empty frame the first time: their code is fetched once the library is
  usable.

- Opening a folder now has a little motion. Its contents ease in from the right
  when you go deeper and from the left when you go back up, and fade in when
  you jump somewhere unrelated. It is a short, small nudge that keeps scroll
  positions intact, and reduced motion keeps only the fade.

- **Models first, then thumbnails.** While an upload, an import or a library
  scan is still adding Models, thumbnails and other derived previews wait; they
  start as soon as the last one finishes. A large import shows all its Models
  sooner, and the library can be browsed while the previews catch up. Opening
  a Model in 3D is not held back.

- The library no longer starts over while an import runs. Every imported file,
  and every folder an import or a library scan created, told open library
  views that access might have changed, so they discarded what they showed and
  loaded again. A new Model is now created in its Collection instead of being
  moved there afterwards (it was also briefly visible at the root), and only a
  change that can affect access (a role, a disabled account, a moved or deleted
  Collection) advances the access revision. The upgrade replaces two database
  triggers; no rows change.

- Importing costs the database less. Steps that are only waiting share one
  cancellation read instead of making one each, a finished upload no longer
  queues a reconcile pass that has nothing to find, and several reads that ran
  as their own transaction now ride on one that was already open.

- Opening a collection no longer makes the page jump. Its tags and description
  appeared only once the folder and its description had loaded, pushing the
  models down; their place is now held by a skeleton of the same shape.

- A multi-material G-code now shows the filament weight and length of the whole
  plate. A two-filament plate (`; total filament weight [g] : 70.97,16.48`) was
  shown as 70.97 g, its first filament only, and was costed accordingly. Files
  already in the library are re-read in the background (#453).

- Multi-material prints now route to printers with several filaments. A G-code
  using two or more materials was `unknown` on every Bambu AMS printer, because
  all its trays share one tool; it now fits when the printer holds a distinct
  tray for each material, and is a proven mismatch when it does not (two PLA
  colours on one PLA spool). Colour advice is given per material instead of per
  last-seen tray (#453).

- Importing a reviewed archive shows how far along it is. The task used to say
  "Discovering total…" with an empty bar until the last file was done, although
  the selection was known from the start.

- A multi-material G-code now shows the material it actually prints with. A
  plate sliced on AMS slot 3 of a `PETG;PLA;PLA;PETG` setup was shown as PETG,
  the first slot; the slicer's `; filament: 3` header is now read, and only the
  slots the plate uses are required of a printer. Files already in the library
  are re-read in the background (#445, #453).

- G-code exported by BambuStudio 2.x now shows its slicer, estimated print time,
  filament weight and filament length. Its header block writes
  `; BambuStudio 02.08.02.61`, `; total estimated time: 17m 21s` and
  `; total filament weight [g] : 6.15`, none of which the parser recognised.
  Files already in the library are re-read in the background.

- **View a Model from underneath.** The 3D preview now orbits all the way
  around a mesh, so the underside can be inspected; it previously stopped at
  the horizon (#427).

- Start with only the selected language. Each translation catalog is now its
  own asset, loaded when its language is shown, which removes about a fifth of
  the JavaScript downloaded at startup.

- Read a Model's details once when opening it. The page no longer repeats the
  read just to confirm that nothing changed while it was connecting to live
  updates.

- Keep one events connection and one setup admission while moving between
  application pages. Opening a Model and returning no longer hides the app
  behind a setup probe, reopens the events socket or refetches every view.

- Compress 3D preview meshes between the server and the browser. Binary STL
  previews transfer at about half their size and ASCII STL at about an eighth,
  and a slow connection no longer makes the proxy spool a large mesh to disk.

- Keep folder descriptions and model cards together when navigating, clamp long descriptions before the first paint, and avoid fading cached library thumbnails on every visit.

- Open large Models on their thumbnail. A 3D preview whose source file is over
  16 MB is no longer downloaded just by opening the Model; the page shows its
  size and a "Load 3D preview" action instead. Shared links and the similar
  Models comparison follow the same rule.

### Performance

- A 3MF's slicer picture appears as soon as the file is committed. It used to wait until the mesh had been read and measured, although it needs nothing from the mesh.

- Do about 45% less database writing per uploaded file on SQLite (write transactions per file 57 → 32):
  - a Job attempt ends in one write that also carries its staging release and the notices to the work that follows it, instead of five to eight;
  - progress a Job reports in its first second is written with its next write (`VAULT_JOBS_PROGRESS_HOLD_SECONDS`);
  - scratch space for a file is admitted against the same free-space budget without a database write of its own;
  - the search index reads a changed Model before it takes the database's writer, not while holding it.

- An accepted upload starts sooner. The request hands its Job straight to the job engine instead of queuing a pass to find it, and the lane it was handed to is polled faster for a few seconds (`VAULT_JOBS_BOOSTED_QUEUE_POLL_INTERVAL_SECONDS`, `VAULT_JOBS_QUEUE_BOOST_SECONDS`). Median wait before an upload's import starts: 0.37 s → 0.13 s.

- Geometry and thumbnail workers start from a process that has already loaded the application and its geometry libraries (Linux), instead of a fresh interpreter per file: about half a second of CPU less per file. Each worker keeps its own session, memory ceiling and deadline. `VAULT_MESH_WORKER_TEMPLATE_ENABLED=false` restores a fresh interpreter per file.

- A file in a bulk upload now waits when the server is busy instead of failing. Session creation was limited to 30 per minute, which held a 200-file drop to one file every two seconds and failed files that arrived faster; that limit now bounds a runaway client (600 per minute) and staging admission paces real uploads.

- Halve the CPU an idle installation spends polling its job queues: lanes nobody waits on (search, maintenance, notifications, similarity, captions, expansion) are looked at every two seconds (`VAULT_JOBS_RELAXED_QUEUE_POLL_INTERVAL_SECONDS`) instead of four times a second.

- Do less database work per uploaded file on SQLite: keep connections pooled instead of reopening them under load (`VAULT_SQLITE_POOL_SIZE`), open the job engine's own SQLite file in write-ahead mode, stop writing a row-level audit entry for every job, reconciler-cursor and capacity-claim heartbeat, check a step's ownership without taking the write lock, and report commit stages only for files slow enough to watch. Cancellation is noticed within half a second and worker memory is sampled ten times a second.

- Release prepared thumbnail parsers before GPU eligibility/dispatch instead of repeating broker status inside each disposable process. Keep model publication ahead of background DBOS captures, preserve guarded recovery from the same geometry packet, use compact exact OBJ corner keys, and skip STL preflight scans that cannot change the minimum memory claim.

- Simplify source geometry preparation and native supervision: load qualified OBJ directly, bound text admission without parsing coordinates twice, avoid redundant vertex/edge sorting, and reuse a narrow cancellation query with fresh results. Keep native settings minimal and sample each staged worker's RAM once. A fixed 250-source WSL GPU comparison improves from 497.090 to 358.937 seconds (27.79%, using the longer of the two recorded clocks in the final repeat; first candidate: 357.279 seconds), preserving all metadata, 238 byte-identical images and the same 12 invalid-source outcomes; CPU-only geometry uses the same preparation path.

- Decode ASCII STL geometry once for both CPU-only and GPU-enabled ingestion, retaining bounded source blocks instead of reparsing for allocation. Preserve exact source measurements, validation and output images. The fresh 250-source GPU comparison reduces elapsed time by 2.77%; a repeated three-source CPU-only probe improves by 29.02%.

- Share a single bounded source-worker execution between measurements and previews. Basic STL measurements use source-precision arrays without importing Trimesh, preserving topology and signed-volume evidence; OBJ/CAD and optional fingerprints retain their specialized analysis. Eligible small previews now prepare normals on GPU while analytic views keep their canonical policy. Preserve identical metadata and original-file integrity.

- Reduce repeated compute fingerprinting and admission-ticket decoding, give cold GPU ownership its bounded startup allowance, retain canonical STL bounds without gathering another vertex array, and compile worker application bytecode during image builds. Count bounded OBJ sources under separate CPU/wall budgets so scheduling contention does not unnecessarily serialize the RAM pool.

- Render compact indexed triangles with GPU bounds/framing and visual position welding, grouping model uploads and drawing into one bounded submission per batch. Retain multiple geometries in VRAM and repair degenerate normal neighborhoods locally. Release an eligible disposable parser after clean reap, then render prepared geometry and encode final pixels in the owning Job without another encoder process. Retain explicit host/CPU credit through completion; GPU refusal uses a guarded renderer without reparsing. Unready devices, unmatched qualification, insufficient headroom and optional fingerprint work retain the combined worker. Preserve publication fences and reject empty GPU frames through the existing CPU recovery path. Assemble immutable geometry packets without repeated full-buffer copies. Avoid repeated framing/encoding of validated renderer output and use quality-85/method-2 lossy WebP with exact alpha and a codec completion slot independent of parser admission; thumbnail/visual recipes track the changed rendering semantics.

- Prepare large render meshes with portable GPU normal accumulation and indexed packing, using guarded per-model CPU fallback and shared RAM/VRAM accounting. Keep canonical analytic preparation separate, reuse resident GPU state, and encode accelerated WebP through the same canonical preview encoder. Version changed thumbnail and visual recipes while preserving authoritative measurements and source bytes.

- Coalesce independently admitted thumbnail work across Models, preserve per-item cancellation and deadlines, and report actual model/frame batch sizes. Keep disposable worker priorities across process startup, bound OBJ/ASCII STL admission preflight, avoid redundant mesh copies, topology work and unused worker imports, and reduce durable queue dispatch latency without changing concurrency or backfill ownership.

- Drive native OpenDAL source reads through its asynchronous API so slow remote storage does not retain the Python GIL. Preserve bounded streaming and conditional reads, and interrupt waits at the existing cancellation and scan deadlines.

- Keep GPU thumbnail resampling, alpha conversion and vignette on the device after an exact canonical canary. Download only final pixels, avoid timeout-mode socket polling delays, and reuse validated geometry through bounded binary references instead of repeated base64 transfers. Retire completed broker references so evicted geometry can release host RAM while the owner remains idle.

- GPU thumbnail evaluation can use Mesa OpenGL/D3D12 entirely inside Docker/WSL, with hardware verification independent of GPU brand. A persistent render owner reuses geometry and shaders, batches up to eight ready frames per readback, and caches repeated shaded views. Evaluation remains distinct from automatic performance qualification and operator visual acceptance; CPU fallback stays available.

- Correct shared-edge opacity in portable GPU rendering; document physical RTX 5060 probes and the remaining WSL Dozen/ONNX compatibility blocker.

- Optional portable compute broker for qualified WebGPU rendering and ONNX inference, resident geometry/model reuse, bounded tensor batching and administrator diagnostics. CPU-only installations retain normal ingestion. Physical GPU combinations remain unqualified pending quality, end-to-end performance and recovery gates.

- Enable mesh preview readiness after its first rendered frame; verify overlay alignment, display-mode pixels, and repeated resource cleanup on WebGL/WebGPU.

- Extend native mesh preview checks for camera movement, screenshot scales, capture failures, and disposal; retain WebGPU as experimental after baseline comparison.

- Open Models faster from the Library: resting the pointer or keyboard focus on
  a Model card reads its details ahead of the click.

- Release the mesh preview GPU device when renderer construction or initialization cleanup fails.

- Parse mesh previews in a cancellable worker and add an experimental WebGPU
  preference with camera-preserving WebGL recovery and asynchronous screenshots.
  WebGL remains the default; GPU performance qualification is still pending.

- Request the platform-preferred GPU before enumerating other graphics backends in the optional research adapter. Preserve capability fallback, software exclusion and explicit adapter selection.

- Retain expanded NVIDIA quality rejection, real-model browser comparisons and fresh-worker failure evidence; document an isolated experimental WSL/Docker diagnostic without changing production eligibility.

- Automate fresh-worker GPU benchmark campaigns with retained failures and immutable output directories; add ASCII/binary STL and overlapping geometry controls.

- Report native GPU readback separately from CPU face resolution and canonical shading in qualification measurements.

- Record revised RTX 5060 control evidence: exact CPU/GPU images across 60 observations after precision and native cleanup fixes; production qualification remains gated.

- PRI-16: preserve canonical interpolation precision in the optional WebGPU
  adapter, bound retained geometry, and reject invalid face readback before publication.

- Add an optional Python 3.14 WebGPU raster qualification adapter, adapter diagnostics,
  frozen benchmark manifests and statistical reports. Production rendering remains CPU.

- Avoid deep-cloning lexical search queries for each page; keep rank materialization
  local to each query and reuse immutable current-recipe predicates. Measure tab
  indicators after native layout instead of forcing layout during React commit.

- Reuse bounded subtree count query structure with current roots and permissions.
  Decode admitted thumbnails without a second native visibility wait.

- Start selected collection reads before rendering their destination, cancel abandoned
  reads, and keep pointer prefetch scheduling outside the grid's rendering path.

- Optimize the restored tree's rendering with explicit locale dependencies, preserving
  live language changes, drag-and-drop and pagination. Reuse immutable card projection
  statements with fresh page/user parameters; avoid constructing unused tree ancestry.

- Reuse immutable ancestry and similarity query structure while reading current
  permissions on every request. Avoid rerendering an unselected departing grid
  before starting a collection navigation.

- Reuse HTTP-cached content-hashed assets during reload without weakening HTML
  or bootstrap revalidation, offline fallback, or private-response isolation.

- Keep scheduled upload recovery outside an active verification or Job handoff,
  avoiding spurious upload conflicts while retaining recovery after interruption.

- Reuse the current locale's card-date formatters without caching timestamps.

- Preserve visible nesting at every collection-tree depth and align Model leaves
  beneath their parent, keeping deep rows selectable on narrow screens.

- Ignore system-only maintenance notices in Task Center instead of repeatedly
  downloading an unchanged Jobs list.

- Serialize search-preference writes before reading SQLite state, avoiding failures
  when background processing commits concurrently.

- Reduce thumbnail transfer size with quality-85 WebP color and lossless transparency,
  preserving resolution and regenerating existing mesh/G-code previews through Jobs.

- Restore remembered Library branches in bounded batches, prioritize visible thumbnails,
  and keep deeply nested folders selectable on narrow screens. Load the multipart
  editor separately from Library cards, reuse restoration counts and permission scopes,
  and avoid repeated thumbnail access lookups and image decoding. Reuse immutable
  similarity SQL construction while checking current permissions on every read.
  Reuse authorized empty child levels and defer the initial event connection until
  critical content is ready, retaining immediate permission checks. Opening the mobile
  tree no longer competes with filter catalogs below the visible area.

- Keep the first visit intact when the service worker installs, while still refreshing
  an existing installation after a worker update.

- Measure each Library destination through restored tree rows and decoded viewport
  images, with a reproducible reference-host acceptance command and explicit failures.
  Tie timings to committed history entries and actual input events.

- Keep the collection tree visible when selecting folders, preserving open branches
  and downloaded sibling pages without reloading them on every click.

- Finish Settings cache and audit ownership: preserve pending edits during refresh,
  reject obsolete cache-policy changes, share audit reads, and retire commands
  when leaving a view or changing session.

- Keep manual printer-material drafts after rejected saves and offer explicit review
  before adoption; cancel obsolete reads when switching printers.

- Preserve first-run storage drafts across locale changes, retire setup requests
  on navigation, and recover one initial Library read conflict without mixing snapshots.

- Keep Library view metadata out of AI Search filter requests, so filtered and saved searches remain usable.

- Offer Everything and Multipart Sets as the two Library views. Filter and order
  mixed results on the server before pagination so later matching results remain
  reachable. Reject stale continuation pages instead of mixing catalog revisions.

- Preserve each Library history entry's filters and reading position through
  detail navigation. Bound restoration after cache eviction, explain missing
  anchors, keep rapid folder transitions coherent and retire private snapshots
  when the session or access changes.

- Detect competing edits to Models, Multipart Sets, Documents, printer settings,
  Profiles, Search, Vault settings, browser names, notifications, storage connections,
  Library sources and Spoolman. Preserve drafts for explicit review after conflicts
  or uncertain responses. Bind edits to database history so restored backups cannot
  authorize obsolete drafts. Legacy clients retain unversioned compatibility.

- Keep confirmed changes authoritative during refetch and pagination races. Remove
  the duplicate transport GET cache and transport-owned invalidation. Feature owners
  coordinate reads, receipts and recovery; session changes retire private requests,
  cached results, local secrets and pending confirmations.

- Retain protected thumbnail URLs while displayed, admit nearby images under a
  four-download limit and cancel abandoned work. Bound idle encoded image data
  without evicting mounted consumers. Preserve Shift selection after page append
  and the reading position after removing a confirmed favorite.

- Share Inbox and durable Job state across consumers. Preserve accepted uploads
  and scans after their forms close, recover missed events and prevent disposed
  printer subscriptions from reconnecting. Retire bulk transfers with their session.

- Give settings, storage migration, backup, source management, manufacturing and
  ZIP review explicit loading, error and recovery states. Preserve unsaved input,
  require the reviewed destination for destructive actions and avoid replaying
  commands after an uncertain acknowledgement. Save compound Vault configuration
  in one transaction; retain omitted credentials and independent edit counters.

- Bind browser-extension captures to the selected connection throughout download
  and upload. Retire revoked credentials, cancelled pairing and obsolete callbacks;
  clean up malformed upload receipts and unnecessary host permissions.

- Keep route-chunk recovery bounded and localized, restrict the offline cache to
  public static resources and recover online navigation when Cache Storage fails.
  Retain React Router and the static Vite deployment; enforce app/package dependency
  directions and remove obsolete navigation and invalidation compatibility APIs.

- Load the Library route immediately and defer upload, tag, multipart creation
  and ZIP review forms until opened. Prioritize cards and the bounded tree,
  release auxiliary reads after paint or explicit interaction, and share the
  initial Jobs snapshot with the event handshake and a one-second fallback.
  Deliver bootstrap and hashed assets without waiting for Cache Storage, keep
  an offline shell fallback, and bound Model pages to 24 cards. Add production
  startup measurements against a disposable real SQLite library in Deep CI.
  Discard reads from previous sessions, prevent late GET/blob results from
  refilling invalidated caches, and recognize session changes across tabs.

- Add storage publication authority boundary tests for incompatible receipts and stale reconciliation.

- Add import download contracts for staging names, redirect and window ceilings, stream cleanup and ZIP CRC refusal.

- Add thumbnail engine contracts for unavailable allocation, source files and RSS telemetry, preserving publication errors.

- Add real database contracts for mesh continuation recovery, cache lease deferral and current Job withdrawal authority.

- Add authenticated HTTP contracts for outliner printer-filter authority and contradictory query scopes.

- Add real ZIP preview contracts for embedded 3MF budgets, unsafe member names, CRC recovery and strict PNG validation.

- Add real database contracts for similarity ingestion continuation authority, durable analysis eligibility and caller write rollback.

- Verify fingerprint publication preserves active caller transactions and leases,
  rejecting detached authority, changed recipes and invalid descriptor metadata.

- Verify STL publication readers preserve buffered byte semantics and cancellation,
  refusing nonregular output and unavailable or mismatched source storage.

- Verify local inference rejects missing capabilities, model assets and oversized
  input while preserving admission recovery and read-only cached model support.

- Verify viewer STL conversion refuses nonfinite facets, excess streamed output
  and changed or missing source identities before reporting success.

- Verify prepared mesh resource identity and immutable detached buffers refuse
  incoherent evidence before native analysis.

- Verify import resolver selection identities reject malformed provider responses
  while preserving stable errors and redacting private transport data.

- Verify durable ingestion receipt writer authority, result pagination and canonical
  File confirmation through real SQLite contracts.

- Verify batch session lifecycle, frozen snapshots and result context against
  real durable receipts, including refusal of incomplete artifact commit results.

- Verify retained scene measurements preserve finite dimensions when closed
  resources collapse or numeric volume aggregation exceeds its representable range.

- Verify mesh output frame boundaries reject malformed flags, incoherent evidence,
  oversized payloads and invalid fingerprint records before publication.

- Verify preparation resource lifecycle rejects malformed recovery identities,
  preserves failed cleanup ownership and enforces source-before-native ordering.

- Verify durable volume evidence reads preserve closed variants and refuse
  incompatible scalar, method, cause or state combinations.

- Verify search generation proposal provider, visual profile and aggregation
  rejection contracts directly at the public schema boundary.

- Measure whole-host native fairness in the mandatory serial resource phase,
  retaining real workers, branch coverage and the existing timing budgets.

- Isolate provider HTTP pools and host capacity between tests so a previous
  test's ended event loop cannot affect transport shutdown.

- Keep fairness qualification reads bounded to pending foreground uploads while
  preserving exact progress totals, native budgets and its existing deadline.

- Qualify backup recovery and exact deletion against versioned S3 generations;
  verify that missing receipts on unversioned targets are refused without
  changing the published archive.

- Reset PostgreSQL work-engine state by removing only its DBOS schema, preserving
  application tables in the shared database and rebuilding the reconciler schedule.

- Run Python compatibility tests and external service contracts in independent
  Deep CI jobs, preserving both required results and their execution limits.

- Distinguish repeated uploads from same-Job retries in sustained ingestion
  qualification, verify versioned Artifact identities, and stop after the first
  failed mandatory control while preserving failure evidence. Configure E2E
  SQLite connections before concurrent work starts, matching production WAL
  initialization and native-extension startup; prepare backup recovery through
  permanent purge with foreign-key enforcement intact.

- Keep Model card tag and similarity badge reads bounded as the SQLite catalog grows, including
  installations with stale query-planner statistics.

- Defer parent-only metrics and database URL parsing in disposable mesh workers,
  reducing measured small-model startup costs while preserving CPU outputs,
  parent telemetry and guarded process cleanup.

- Add isolated GLB/LOD qualification tools with supervised native exports, real
  browser memory/draw/quality measurements and protected-feature checks. Retain
  STL after measured candidate correctness, resource and performance limits.

- Publish batch Artifacts before materializing later entries. Bound disposable
  staging by files and bytes, record each entry with its Artifact transaction,
  and resume confirmed entries without reopening their sources. Keep partial
  failures retryable and report unknown totals until discovery finishes.

- Stop withdrawn batch imports between entries and source blocks, preserving
  committed Artifacts and durable upload sources while cleaning owned staging.
  Copy and hash browser upload bytes in one pass, and preserve cancellation when
  receipt cleanup fails.

- Add an isolated prepared-geometry cache benchmark with bounded, checksummed
  arrays, current-loader STL equivalence checks and supervised worker timings.
  Keep production preparation unchanged pending demonstrated reuse and recovery
  guarantees.

- Publish viewer STL conversions from verified staged streams without buffering
  whole outputs in the API/worker parent. Reserve expanded output space before
  conversion, reject changed or incomplete publications, and release request
  database connections before work hints so concurrent viewer misses share one
  durable conversion without pool timeouts. Release native compute credits before
  storage publication; viewer recipe 3 rejects malformed STL and float32 overflow
  or collapsed faces, rebuilding older viewer outputs on demand.

- Bound file acceptance commands independently of ordinary API workers. Keep SQL
  sessions on their creating thread, release them while streamed bodies wait,
  revalidate credentials before publication, and finish admitted writes before
  returning cancellation. Slow storage or engine hints leave lightweight API
  requests responsive; accepted imports remain durable background Jobs.

- Reserve interactive discovery slots beside one active backfill Job per
  derivation lane. Keep bounded indexed scans and durable backfill progress
  during uploads, dispatch admitted derivatives in FIFO order, and carry Job
  priority through shared native and source-preparation admission with aging.
  Preserve backfill reservations across public retries and engine-acceptance
  crashes without spending another attempt while waiting. Verify legacy queue state before starting consumers; upgrades drain and
  restart API and workers together.

- Local ONNX models reserve a shared, bounded memory partition across API and worker processes, retain warm reuse, retire idle residents under pressure, and release their credits after guarded process-tree termination.

**Source installs require Python 3.14 or newer.** See [the upgrade guide](UPGRADE.md#0150-python-314).

- Coordinate mesh CPU/RAM credits across local API and worker processes. Bound
  source preparation separately by bytes and I/O slots, retain native credits
  through descendant cleanup, and recover abandoned source copies before reuse.
  Reserve memory for the requested geometry, raster dimensions and optional
  analysis, preserving WebP output and complete fingerprints for admitted work.
  Reduce temporary raster buffers while keeping complete frames and output pixels.
  Report queue time independently of native execution.

- Remove the sidebar tree’s global 500-model limit with folder-scoped pages, complete branch counts, and global paginated name search with “Open location”. Keep permissions and library views in the server query; retry failed pages without losing loaded rows (#335).

- Keep backup and vault audit clock inputs within valid minutes on Python 3.14; reject `24:00` rather than treating it as midnight.

- Preserve traceable printer display names for extension-only and genuinely named inputs on Python 3.14.

- Require Python 3.14 for the application and shared core, pin development and container runtimes to 3.14.8, and update the mesh stack to NumPy 2.5.3, SciPy 1.18.1 and Trimesh 5.1.1.

- Publish mesh metadata and thumbnails before optional fingerprints finish, with durable bounded recovery that preserves completed outputs after native failures.

- Reuse immutable mesh positions and smooth normals across each visual pass.
  Embedding views and similarity view hashes consume pixels directly without
  repeated PNG encoding and decoding, while preserving existing preview bytes
  and descriptor identities.

- Retain unique 3MF resources and explicit placements through measurement and
  preview rendering. Measure repeated instances without first allocating a whole
  placed mesh, materialize only for admitted fingerprints or global topology,
  and release that mesh before rendering. Keep exact dimensions and counts when
  optional volume or fingerprint analysis fails, with explicit volume evidence.
  Preserve finite volume when source and placement scales compensate, and clear
  measurement topology caches before rendering even without fingerprints.
  Refresh mesh outputs under the new eligibility and budget policy.

- Share bounded STL source validation across measurements, full loading, fallback
  samples and streamed previews. Validate complete source facets and stable EOF
  before reporting coverage, retain exact full-source bounds and counts for
  partial samples, and refuse malformed or changed sources consistently.

- Interpret reachable Core 3MF geometry and Production external model references
  through an explicit bounded scene reader. Refuse unsupported required
  capabilities with typed metadata, similarity and viewer reasons while retaining
  original downloads and independently usable embedded previews. Refresh mesh
  derivative recipes without introducing a Lib3MF dependency.

- Keep mesh measurements and previews available when optional fingerprint analysis
  exceeds its triangle budget, and release analysis buffers before STL rendering fallbacks.
  Re-derive earlier terminal refusals at updated mesh recipes.

- Independent mesh, G-code metadata/thumbnail and binary toolpath processing controls, with deployment defaults and live administrator settings. Disabling retains published previews and lets admitted processing finish; re-enabling resumes eligible missing work (#263).

- Harden mesh workers with pre-import address-space limits, one admission controller
  across concurrency changes, process-tree memory accounting, and shared budgets
  for nested CAD/streaming work (#259).

- Report refused mesh geometry separately from usable thumbnails, retain terminal
  failures for unchanged input, and backfill accurate metadata with recipe 3 (#259).


**Upgrade note:** The background engine now uses DBOS 3.3.0. Stop all API and
worker processes before upgrading together. Restore the pre-upgrade application
database and managed files to roll back; discarding the DBOS engine state alone
is insufficient. Every model file is re-derived in the background after upgrading.
See [the upgrade guide](UPGRADE.md#0150-dbos-30).

### Added

- Measure mesh rendering, supervised native workers and upload-to-visible
  production DBOS ingestion through separate reproducible benchmark paths.
  Preserve phase costs, resource observations and failed samples, with an expanded
  versioned corpus and opt-in large inputs and hash-pinned real slicer projects.

- Publish explicit mesh volume state, method and cause independently of similarity
  fingerprints. Preserve historical scalar provenance, keep small measurements
  unrounded and evaluate signed volume accurately across large translations.
  Reject nonphysical dimensions before publication and repair unusable historical
  measurements during the additive upgrade.

- Add a frozen synthetic mesh contract corpus and record benchmark environment, limits, versions and target expectations separately from observed render results.

- Mesh workers retain bounded phase costs and parent-observed resource usage in structured process logs and local Prometheus counters, including metadata-only work and failed or cancelled native processes.

- Deep CI exercises the production mesh pipeline under 1 GiB and 4 GiB
  limits on amd64 and arm64, publishing memory, failure and cleanup evidence.

- Job details show retained ingest capacity and provide a confirmed, identity-checked
  discard action serialized against retry. Completed staging is reconciled at
  startup; failed input retains its existing expiry (#259).

- API responses include `Server-Timing` for total request time, SQL time and
  statement count. Requests exceeding `VAULT_SLOW_REQUEST_MS` (1,000 ms by
  default) emit a warning with those timings and the request ID to help diagnose
  slow library pages without logging query values.

- The API serves the collection tree a page at a time:
  `GET /api/v1/collections/children` lists one level (or a user's top level),
  `GET /api/v1/collections/lookup` resolves a path with its ancestors, and
  `GET /api/v1/collections/search` finds collections by name at a minimum role.
  Each result carries its subtree Model count, child count and display path.
  `GET /api/v1/collections`, which returns the whole tree, is deprecated and
  will be removed in 0.16.

### Fixed

- Expired printers now appear in garbage-collection previews and can be purged
  after backup verification, approval and quarantine. Printer configuration is
  removed without foreign-key failures; print and notification history survives.


- Refused storage writes no longer strand thumbnail reservations. Hourly cleanup
  recovers stale failed publications even when trash expiry is disabled or a GC
  preview awaits approval, so thumbnails can be generated again after enrollment.

- Preserve remote scan deadlines when native metadata or streaming reads time out, so bounded imports continue instead of entering provider-error backoff.

- Continue manual remote-library scans across bounded pages and time slices using durable requests committed with the saved cursor. Cancellation and provider backoff remain distinct from normal continuation.

- Normalize S3 library listing timestamps to HTTP HEAD precision so unchanged Cloudflare R2 models can be indexed; retain size, ETag, version and post-download change checks.

- Keep admitted editor state while setup navigation is checked, retire it on rejection, and show legacy local/S3 storage details.

- Preserve confirmed Model batch results when a later request loses its response, with explicit review and conditional undo of acknowledged changes.

- Bounded STL previews report whether all source triangles are represented independently from a complete source scan. Mesh processing now uses separate admission, loading, measurement and preview owners with validated geometry and fingerprint contracts.

- Mesh workers reject unknown or malformed fingerprint result states before publication.

- Capture and similarity commands keep the API event loop responsive through database writes, background-engine notification and response projection.

- Preserve existing paired Point model manifests and native encoder alignment when mesh rendering recipes change. Visual vector caches still track their rendering recipe.

- Mesh metadata preserves measurement precision, including submillimeter dimensions and small positive volumes; existing rounded measurements are recalculated.

- Small meshes placed far from the coordinate origin retain their thumbnail
  geometry and shading. Visual recipes now refresh previews, view fingerprints,
  and derived image vectors while preserving original files and encoder assets.

- Geometric verification reuses an exact point index and preserves nearest-point
  distances for models placed far from the origin. Previous pair proofs are
  rechecked under the new verifier recipe while retaining review decisions.

- Ingest acceptance keeps the API event loop responsive while staging files,
  recording work and notifying the background engine.

- Keep mesh-worker memory limits and cancellation active after the child closes its reply stream.

- Active mesh workers can release their render admission while a queued worker checks durable cancellation state.

- The thumbnail benchmark now runs the real engine, measures persisted local thumbnail reads, and preserves failed attempts with their costs instead of reporting misleading cache timings.

- Large STL files now retain complete bounding dimensions and facet counts when only metadata is requested; measurements no longer depend on producing a thumbnail.

- Mesh previews and image embeddings ignore vertices unused by any face when
  framing the surface. Existing visual derivatives are regenerated.

- Meshes with repeated identical faces no longer expand the same thumbnail pixels
  repeatedly, avoiding unnecessary rasterization work during ingestion.

- Meshes with inconsistent triangle winding now report unknown volume while
  retaining dimensions and triangle counts. Existing metadata is recalculated
  automatically.

- Browser-local upload queues recover as interrupted after a reload, so stale
  tasks can be cleared. Resumable uploads retain their recovery controls, and
  queued browser work now asks users to keep the tab open (#336).

- 3D viewer conversions run as durable, on-demand Jobs. Requests share preparation
  and retain failure reasons; memory refusals show a clear message while original
  downloads and slicer handoff stay available. Hovering a model card no longer
  starts a mesh conversion (#259).

- Containers start with read-only Library source mounts beneath `/data`. Startup
  ownership repair is limited to app-owned directories and preserves external
  sources, including bind mounts on the same filesystem (#330).

- Cancelling active mesh work now stops its native worker tree, releases capacity,
  and preserves the original. Immediate retry cannot resume the cancelled attempt (#259).

- Keep native STEP/STP conversion within small worker memory budgets by using serial tessellation, and classify B-rep allocation failures as resource refusals.

- Background work starts on DBOS 3.3.0, with a persistent reconciler schedule
  that survives process restarts and is recreated after restore.

- Late derivative results can no longer overwrite cancellation, retries, regeneration, trashed Artifacts or replaced source bytes. Stale Job executions also cannot settle a newer attempt or reclaim its staging files.

- Removed the duplicate Wiki entry from the profile dropdown.

- Rendering model views for learned similarity embeddings no longer happens in
  the API process ([#259](https://github.com/xiao-villamor/PrintStash/issues/259)).
  With embeddings enabled, the similarity run rendered six views of every model
  in the library inside the API; it now uses the same disposable worker as the
  other mesh work. A model that exhausts memory or never finishes fails that one
  embedding and the run continues with the rest.

- Collection search, breadcrumbs and subtree counts now follow indexed parent
  links, keeping these reads responsive in libraries with tens of thousands of
  collections ([#295](https://github.com/xiao-villamor/PrintStash/issues/295)).

- Opening the 3D viewer on a 3MF or OBJ no longer converts it inside the API
  process ([#259](https://github.com/xiao-villamor/PrintStash/issues/259)).
  The conversion runs in the same disposable worker as mesh derivatives, so a
  model that exhausts memory or never finishes fails that one request with
  `stl_conversion_failed` instead of taking the API down. A model that cannot
  be converted still answers the same error; the viewer's behaviour is
  otherwise unchanged.

- Comparing two models during a similarity run no longer happens in the API
  process ([#259](https://github.com/xiao-villamor/PrintStash/issues/259)).
  Verification now runs in the same disposable worker as mesh derivatives, so a
  pair whose comparison exhausts memory or never finishes is counted as a failed
  verification and the run moves on to the next pair.

- Analysing the whole library for similar models no longer runs in the API
  process ([#259](https://github.com/xiao-villamor/PrintStash/issues/259)).
  The fingerprint pass now uses the same disposable worker as mesh derivatives,
  so a file that exhausts memory or never finishes is recorded as a failed
  fingerprint for that file alone. The run carries on with the rest of the
  library instead of taking the API down or stopping.

- The Settings Maintenance heading now uses the same framed section treatment as neighboring tabs.

- Opening the 3D viewer, converting to STL, and geometry comparison no longer
  expand a 3MF's repeated parts before checking their size. These paths still
  used a loader that composed every placed instance first, so a small project
  file that places one part many times could exhaust the API's memory
  ([#259](https://github.com/xiao-villamor/PrintStash/issues/259)). They now
  share the bounded 3MF resource loader and the same face budget as thumbnail
  generation; an over-budget project is refused instead.

- Manual and scheduled backup tasks now show database snapshot, file archiving,
  archive verification, destination publication and finalization progress in
  Tasks and Background work, including the number of files archived. Scheduled
  backups now appear in administrators' Tasks while they run, and the latest
  completed scheduled backup remains visible if it finished before reconnect.

- A model file that needs more memory than expected can no longer take the API
  down or crash-loop the container
  ([#259](https://github.com/xiao-villamor/PrintStash/issues/259)). Mesh
  geometry, thumbnails and similarity fingerprints now run in a disposable
  worker process. When a file passes its memory budget or the worker deadline,
  the worker is killed and that one file is recorded as failed: a file over the
  memory budget is not retried, while a timeout keeps its bounded retries. Every
  other request keeps working. The deadline is `VAULT_MESH_WORKER_TIMEOUT_SECONDS`
  (default 300 s).

- Backup history disables replica retries when a run has no completed archive
  record. Its guidance now refers to that run instead of implying that existing
  backup archives have been lost.

- Storage migration no longer clears destination fields when an obsolete
  startup request finishes after the form becomes editable.

- Storage migration deadlines now include their UTC timezone, so a fresh plan
  remains usable and source-retention deadlines display correctly outside UTC.

- Restoring a backup no longer fails because a completed ZIP inspection is
  waiting for file selection. Its staged archive remains available; unfinished
  uploads and imports still block restore until they are settled.

- Large STL previews frame every source component and preserve ASCII geometry after large translations.

- Streamed STL previews preserve valid oblique facets that the degeneracy filter could discard.

- Serialize storage adoption and retirement by immutable reservation generation;
  retain exact cleanup revocations and preserve newer objects at reused keys.
  S3 backup deletion now requires an immutable object version. Failed commit
  acknowledgements preserve already adopted covers, documents and embedded images.

- Import completion prepares private source-cover candidates and switches their
  visible pointer only under the current Job and Inbox authority.

- Interrupted downloads, archive extraction and local copies retain exact cleanup
  receipts and disk reservations; restart or retry reclaims their private workspaces
  before the next input is admitted.

- Recover maintenance capacity when a process dies after committing a Job result
  but before its engine execution finishes, preserving the completed outcome.

### Performance

- Convex hull descriptors use normalized SciPy/Qhull geometry, preserving dense convex surfaces and finite extreme scales while rejecting invalid coordinates. Existing fingerprints are recalculated.

- Tag counts now follow collection links when inheriting tags, so listing tags
  stays responsive in libraries with tens of thousands of collections and
  100,000 Models, including for users with collection-specific access.

- **3MF geometry loads about 1.6 times faster.** The bounded 3MF loader read
  every vertex and triangle attribute with a Python call per value; it now
  hands each column to NumPy in one pass. A 320,000-face project went from
  3.1 s to 1.9 s. Memory use is unchanged, and malformed attributes are still
  refused as an invalid package.

- **Splitting a mesh into its separate parts is about three times faster.**
  Similarity fingerprints of STL, OBJ and other non-3MF meshes joined connected
  faces one edge at a time in Python; a 500,000-face surface spent 4.3 s there
  and now spends 1.4 s. The parts found are unchanged.

- **Large libraries load their collection tree in about a second.** A library
  with 9,000 collections and 40,000 Models took over a minute to show its
  sidebar, because each collection's model count was checked against every
  other collection. Non-administrators' library, tag, collection, document,
  Multipart Model, build, search and similar-model reads no longer send their
  whole list of visible collections with every query. The library sidebar now
  loads one folder level at a time and starts collapsed on a first visit,
  except along the path to the current folder. Move, upload, ZIP review and
  new Multipart Model destinations use search instead of loading every folder.
  Model cards and detail pages receive their folder names from the server.
  Multipart Model browsing loads one folder page at a time; Pending Import and
  Similar Models collection scopes use search. Settings loads grants only for
  the collection an administrator selects, avoiding a permissions request for
  every collection when the page opens.

## 0.14.0

**Running from a git checkout? The old `docker-compose.yml` is now
`docker-compose.advanced.yml`; `docker-compose.yml` now runs the single-container
image. See UPGRADE.md before pulling.**

**Compose installs: both Compose files now mount one `printstash` volume at
`/data` instead of five. Copy your data into it before starting the new file
(one command, in UPGRADE.md), or the app starts empty at first-run setup.**

### Added

- ZIP uploads now prepare and validate their contents as a visible background
  Job. When ready, a notification and Tasks open a folder-based file picker;
  only selected 3D files are imported, through a second Job. The upload itself
  appears in Tasks immediately, leaves the form free, and can be cancelled;
  transfer failures remain visible there. During transfer, Tasks shows bytes,
  percentage, upload speed and estimated time remaining. Large ZIPs stream
  through the web proxy without an extra buffered copy; Tasks distinguishes
  browser transfer, server receipt and ZIP preparation. The ZIP picker has
  consistent folder and file cards, and can select whole folders or every
  importable file in one action.

- OrcaSlicer uploads now carry one versioned native metadata context. Exact
  single-object source matches become idempotent `needs_test` G-code Revisions;
  named-but-unknown or ambiguous sources fail without orphan rows,
  multi-object plates never attach to their first object, and `.gcode.3mf`
  context is supported.
  The standard-library hook also has a non-secret diagnostic mode and keeps
  exiting successfully when PrintStash is unavailable.

- Settings → **Background work** shows every lane with a runtime concurrency
  override, each kind of Job with its queue and schedule, the processes running
  work, and recent failures to retry; administrators can derive missing or
  regenerate every thumbnail or metadata output. Each source Artifact shows what
  is still being prepared and offers a retry for a failure.
- Optional workers: `docker-compose.advanced.yml --profile workers` adds
  `python -m app.worker` containers beside the API, on PostgreSQL with the
  API's volumes, declared with `VAULT_SHARED_STORAGE=true`; with
  `VAULT_API_RUNS_JOBS=false` the API leaves every Job to them. Realtime notices
  cross processes over PostgreSQL `NOTIFY`. Both Compose files keep running
  everything in one process by default. `.env.example` documents the
  background-work settings, and the advanced file forwards
  `VAULT_MAX_RENDER_JOBS` and `VAULT_JOBS_INGEST_CONCURRENCY`;
  `VAULT_INGEST_WORKER_COUNT`, which nothing read, is gone.
- Similar candidates are available from the Model detail Similar tab. The
  library-wide Similar Models page is linked from Library tools on desktop and
  remains in mobile navigation.
- The search bar now uses an icon-only AI control to switch between AI and
  keyword results. Search results use the full browsing surface with visible
  filters and simpler result cards instead of a nested results panel. Print
  duration filters show readable time in the results toolbar.
- **First administrator from the deployment.** `VAULT_SETUP_MODE=environment`
  with `VAULT_SETUP_ADMIN_USERNAME` and `VAULT_SETUP_ADMIN_PASSWORD` (plus
  optional `VAULT_SETUP_ADMIN_EMAIL`) creates the first administrator at
  startup, for app-store install forms and unattended deployments that cannot
  use browser registration. The administrator signs in and chooses storage in
  the browser. The variables are used once and never change an existing
  account. The mode and variables are checked together: a contradicting
  combination keeps setup closed instead of silently falling back to browser
  registration.
- App-store manifests for Runtipi, Umbrel and CasaOS/ZimaOS live in
  `catalogues/` and are published with each release. The Unraid template now
  shows optional administrator username, password and email fields, and the
  `PUID`/`PGID` fields, without opening Advanced.
- When the browser cannot create the first administrator, the setup page now
  says why and lists what to change: the address PrintStash saw, or the
  first-run variables that don't fit together. It previously showed a single
  "registration is disabled" message.
- DXF files can be imported as source Artifacts, downloaded with their original
  bytes, and included in backups. Drawing previews are not yet available.
- Managed source Artifacts can be moved to trash and restored individually from
  Model detail. The Model, sibling Artifacts, Revisions and print history remain.
  Linked Library-source originals stay protected.
- A PNG version of the PrintStash icon for Unraid and other container dashboards
  that cannot use SVG icons.

- AI Search adds transactional text indexing for Models, Collections, Multipart
  Models and Documents, authorized lexical suggestions, hybrid results with match
  evidence, and local image/geometry search. Image queries support file selection,
  drag-and-drop and device camera capture. Pinned BGE, CLIP and OpenShape models
  use one bounded CPU runtime; acquisition and activation require explicit action.
  AI inference is optional and off by default; library features and ordinary
  keyword search require no model, inference server or OpenAI account.
- AI Search settings manage encrypted compatible endpoints, model provenance,
  capacity estimates and resumable index rebuilds. Serving generations remain
  available during replacement; float, int8/binary and approved MRL transforms
  preserve native vectors. SQLite/PostgreSQL derivatives can fall back to portable
  retrieval and rebuild after restore. Local models warm after restart while
  lexical search remains available.
- Separate captions preserve human descriptions and require explicit render
  consent. Editable print-history filters use actual duration and timezone-aware
  calendar bounds; optional personal natural-language consent enables parsing and
  Saved Views. Optional local SPLADE expansion stores bounded weighted terms
  separately from original text. The AI master disables these inference consumers;
  query text and images stay out of durable search data and request/error logs.
- PostgreSQL supports the existing backup API through verified portable snapshots.
  A dry-run-first SQLite-to-PostgreSQL command preserves encrypted fields, IDs,
  cyclic library references and native vector bytes without re-embedding.
- **Similar Models** offers opt-in local geometry analysis, resumable library scans,
  a filtered review queue and synchronized comparisons at shared physical scale.
  Evidence confirmation keeps each Model, Artifact and Revision separate; verified
  part/plate matches can create or extend an existing Multipart Model.
- Full installations can analyze STEP assemblies and use operator-supplied CPU
  ONNX models for local text-to-shape or Model queries. Learned neighbors remain
  separate from verified geometry, and analysis never downloads model weights.

- Verified, resumable Vault migration with create-only destination copies,
  online ingestion deltas, journal-backed cutover recovery, generation-pinned
  reads, and explicit receipt-scoped source retention and cleanup (#104).

- Multipart model selection now browses thumbnail cards and nested collections,
  pages through large libraries, and keeps multiple selections across searches
  and pages. Add selected Models as separate parts or as variants of one part.

- Optional scheduled Quick and Full Vault audits with maintenance windows, safe regression and recovery alerts, history, and verified opt-in derived-data repair.

- **Storage presets:** Synology, TrueNAS, QNAP and Unraid mounted-folder guidance; explicit Synology/QNAP WebDAV, MinIO, Garage, SeaweedFS, Hetzner Object Storage, Storage Box SFTP/WebDAV, and Koofr connections. Presets reuse existing transports and encrypted credentials, with endpoint validation and separate delivery/safety facts.

- Capacity admission supports percentage headroom and retains durable upload, migration and restore budgets across process failure.

- Storage insights with logical and unique-object inventory, shared-volume capacity reservations, dated growth evidence, and explicit audited cleanup for expired staging and receipt-verified derived STL cache. Heavy operations now preserve configurable disk headroom before allocation.

- Download strategy and proxied-byte diagnostics use bounded labels; signed query credentials are redacted from application and access logs.

- Authorized Artifact downloads can offload managed S3 bodies through short-lived
  HTTPS redirects when browser CORS is supported. Local files retain range
  delivery; originals, previews and thumbnails now revalidate privately, and
  shares/slicer downloads remain noncacheable.

- The unified Docker image runs the full API and web UI in one container,
  with the default single-service Compose file and tested AMD64/ARM64 publishing
  to GHCR.

- Optional verified remote Artifact cache with bounded disk usage, active-reader leases, administrator controls, and authoritative audit bypass.

- Successful browser-extension CI jobs provide the validated Chrome Web Store
  ZIP as a direct download, retained for 30 days.

- The browser importer includes offline help and privacy information, with a
  validated Chrome Web Store ZIP command and a publishing guide.

- Vault, Library and backup connection forms use one typed provider catalogue.
  S3 and Nextcloud presets resolve consistently across uses. Connection editing
  preserves omitted credentials, supports explicit replacement and prevents
  changing a target while linked sources or owned backups depend on it.

- BGCODE v1 toolpath previews use the pinned official libbgcode converter in full
  and lite API images on amd64/arm64. Conversion and browser parsing have explicit
  resource limits; G92 coordinate resets and G2/G3 arcs are rendered. Travel lifts
  no longer create empty layers. Originals
  remain unchanged for downloads and PrusaLink.

- Backup run history records every selected destination, including invalid
  connections and partial failures. Administrators can retry an exact failed
  replica from a verified surviving archive; successful copies remain available.
  Publication, verification and retry history are reported separately in Settings
  and operational health.

- Multipart builds snapshot part quantities and selected Revisions for a concrete
  manufacturing run. Linked print jobs reserve units; explicit usable-output
  confirmations track missing pieces and retain previous physical attempts.
  Builds can be duplicated with fresh results or archived with their history.

- Remote Library discovery streams large directories into a durable inventory.
  Completed pages resume without rereading the directory, interrupted discovery
  cannot remove linked Artifacts, and transport deadlines bound stalled requests.
  Setup probes inspect only their own prefix. S3, WebDAV and SFTP directory
  benchmarks cover 1,000, 10,000 and 100,000 entries.

- Browser-based first-owner registration on explicitly enabled trusted networks,
  with a guided account, storage-check and first-model flow. Local Compose no
  longer requires a setup credential from API logs. Database serialization
  prevents competing API processes from creating multiple initial administrators;
  authenticated recovery preserves an account when storage preparation is pending.

- A minimal, standalone Compose file for local deployment, with optional settings
  and customization examples in a separate deployment guide.

### Changed

- The library filter panel names its file-format group **File type**, matching the
  active-filter chip ("file type: STL") and the Spanish panel ("Tipo de archivo"),
  instead of "Artifact".

- Background work settings now lead with running, waiting, and failed work and
  show each active Job's state, progress and cancel action. They also show where
  to check a model's preview status. Queue tools and worker controls sit in
  separate views, and mobile Settings links bring the selected tab into view.

- Collection tree badges now count Models in child folders, use the complete
  total when only part of a large library is loaded, and stay visible in the
  default sidebar width.

- Storage settings now show one clear current safety state and the location,
  while remote file cache is visible without nested dropdowns. Cache limits
  and activity have separate views; sizes use MB or GB. Storage cards reserve
  their layout while loading, and remote connection setup uses the same visible
  category and provider choices as Move Vault storage.
- **One data volume.** Every path PrintStash writes (database, files,
  thumbnails, staging, backups, caches) lives under `VAULT_DATA_ROOT`, `/data`
  in the container, so a deployment mounts one volume. Each directory can still
  be moved on its own with its existing variable. The artifact cache and
  downloaded AI search models, previously left in the container's own layer,
  now persist across updates. The Unraid template's Appdata field now says to
  keep that folder on one pool with no second mapping inside it, so imports
  keep hard-linking.

- Model Families have been removed. Existing Models, files, G-code revisions and
  print history remain independent; existing Family relationships and covers
  are retired when the database migration runs. Multipart Models continue to
  support named parts and alternative Models.

- Nine Compose files became two in the repository root: `docker-compose.yml`
  starts PrintStash as one container (web UI and full API) with no
  configuration, and `docker-compose.advanced.yml` wires every setting with its
  default, plus optional PostgreSQL, S3 and background workers. The light,
  production and build-from-source variants are folded into the advanced file;
  maintainer stacks moved under `deploy/`.

- CI no longer runs the eight per-image Docker build and Grype jobs or the
  legacy MinIO-to-SeaweedFS migration job. Container publishing no longer runs
  Grype scans; release builds and the legacy migration helper remain available.

- **Background work runs on a durable engine.** Imports, previews, metadata,
  backups, scans, notifications, fleet dispatch, audits, migrations and AI
  Search projection, indexing, captions, expansion and model downloads are Jobs
  on DBOS, found by a reconciler from what the database says is owed, so a
  crash, restart or upgrade resumes them instead of losing them. Uploads now
  commit the Artifact and return; its metadata, thumbnail and binary G-code
  toolpath are derived afterwards and appear on an open page without a reload.
  A new kind or a renderer change re-derives the library in the background
  while current previews stay visible. Native work is bounded by its lane, not
  a database permit: indexing runs as similarity and search Jobs, and a search
  query embeds inside the request, ahead of background inference, in a worker
  with its own memory and time limits. An index build and a model download are
  each a Job, followed and cancelled through the Jobs API.
- Follow any Job at `GET /api/v1/jobs/{id}` (cancel and retry beside it) and
  live changes on the `/api/v1/events/ws` socket. **Breaking:**
  `/api/v1/ingest/jobs`, `POST /api/v1/files/thumbnails/rebuild`, plain
  `POST /api/v1/ingest/archive` and `POST /api/v1/storage/migrations/{id}/advance`
  are removed; `POST /api/v1/backups` and
  `POST /api/v1/backups/runs/destinations/{id}/retry` now answer 202 with a
  `job_id`, and the backup (or the retried destination) is the Job's result; a
  binary toolpath still being derived answers 202; Pending Imports expose
  `job_id` instead of `background_job_id`; similarity runs no longer report
  `last_activity_at`.
- Similarity runs, backup runs and destination retries each follow their Job:
  the engine, not a lease the run held, decides what is running, and the next
  attempt of an interrupted Job settles what the previous one left open.
  Upgrading settles backups an interrupted process left running.
- Restoring a backup rebuilds the engine's state from the restored database:
  work the snapshot shows as owed is found again even though the engine that
  was running it is gone, and a backup the snapshot shows in progress no longer
  blocks the next one.
- AI Search settings now separate guided setup, search types, AI servers and
  technical options. Search types and compatible models appear as visible choices;
  the active search is clearly separate from a new index build. Specialist index
  tuning has its own view; server editing and custom model choices no longer
  depend on nested dropdown sections.

- Storage and Maintenance settings now lead with plain-language tasks, usage, and
  library checks. Technical cache, migration, and audit controls open on demand;
  Maintenance actions and backup verification align across narrow screens;
  Similar Models has its own analysis and paired candidate review flow. An empty
  audit history no longer generates a failed latest-audit request, and schedules
  remain available if history fails to load. Collection usage now compares sizes
  in a compact view with readable B, KB, MB, or GB units and direct Model drilldown.
  Storage insights now highlights stored files and free space, groups usage by
  purpose, and shows a dated history chart. File types and provider evidence remain
  available in Measurement details with readable file-type labels. Collection
  storage now shows recorded sizes with model counts instead of bars scaled to
  the largest item on each page. Opening a collection now shows its models in
  the same fixed-size Collection storage area, preserving the two-column
  collection layout and links to Model details. Model pages fit fully above the
  pager even for large collections. Pagination
  shows the visible range, and recent storage activity appears directly when
  there is something to report. Cleanup actions appear only for measured
  candidates and lead with the reclaimable size.

- The getting-started reminder can be dismissed with Don't show again. The choice
  is remembered per user in the current browser across Settings and the empty library.

- First-run setup uses a centered, responsive form with inline password visibility
  controls. Storage choices and server folders are visible immediately, with a
  clear access-check step before account creation and guidance in English and Spanish.
  A compact branded frame, slim progress steps, and a prominent server-storage
  choice bring the guide closer to the app's forms and reduce mobile scrolling.
  The first-model guide now offers a focused file upload or a two-field folder
  connection that starts scanning immediately. Upload progress, recoverable scan
  errors, and verified Model links stay visible in the guide; backup and printer
  shortcuts follow the first Model.

- Artifact downloads use the canonical `/files/{id}/download` endpoint. The
  separate `download-url` and `download-direct` endpoints have been removed.

- Interface text, accessible labels, errors, plural counts and offline screens
  use shared language catalogs. Dates and numbers follow the selected language;
  the language menu supports adding further locales without a two-language toggle.
  Catalogs are static, typo-friendly sources with guarded imperative feedback and
  a safe scaffold command for adding complete language drafts.

- Backend code is organized by capability, with separate startup, storage,
  backup recovery and library query modules. G-code Revision deletion uses a
  shared business operation with product-specific authorization and persistence.

- The simple Docker Compose deployment now uses the light API image.

- The browser extension is now named PrintStash in the browser, help and store
  listing. Its connection settings and extension identity are unchanged.

### Performance

- Direct browser uploads to S3-compatible storage are published by copying the
  finished upload inside the bucket instead of uploading it again from
  PrintStash. The copy is create-only and pinned to the verified object, and is
  used only when the startup probe proves the endpoint refuses a changed source
  and an overwrite (`server_side_copy` in the storage diagnostics); other
  endpoints keep uploading the verified copy.
- S3 uploads of staged files send their parts in parallel straight from the
  file, without first copying it into a temporary spool. Adopting an existing
  S3 object hashes it as a stream with bounded memory.

### Fixed

- Similar model analysis now appears in Tasks with live run status and a link back
  to the analysis page. Starting a second scan for the same scope shows a clear
  explanation instead of a connection error.

- ZIP imports now show how many selected Models have been imported while work is running. The task progress bar advances for each file attempted, including files that fail or are skipped.

- Completing first-run setup now clears task history left in the browser by a
  previous installation, so old Jobs no longer appear as failed in a new vault.

- **3MF imports no longer exhaust container memory on repeated project parts.** Mesh metadata and previews now use a bounded 3MF resource loader that checks placed instances before composing geometry. Over-budget projects keep their original Artifact and embedded preview without crashing the API; existing mesh derivatives are refreshed at the new recipe version. ([#259](https://github.com/xiao-villamor/PrintStash/issues/259))

- Search action buttons now sit inside the search field border, and model names
  in the field no longer receive browser spellcheck underlines.

- AI Search index builds now finish library reconciliation even when its source
  and orphan scans finish on different passes. Smaller reconciliation pages
  release SQLite writer locks sooner. Deferred embedding failures wait for their
  scheduled retry; failed builds and manually activated builds release their
  background jobs, while a retry or later content change starts a tracked job.
  Automatic activation reports permanent errors and rechecks changed content.
  Active indexes sleep until a deferred embedding retry is due and wake when an
  administrator retries a failed input. Local embedding contention yields the
  search lane for interactive inference. Index ETAs now use recent completed
  vectors, so time spent reconciling or stuck before backfill is excluded.
  Guided setup names the current phase, shows vector counts only during indexing,
  offers failed builds a retry, and discloses that local AI uses the CPU.

- Portable ZIP imports now update processed file counts while they run. The completed import task links administrators to Background work, where preview generation has its own queue status.
- Library source setup now distinguishes a mounted folder that needs temporary
  write permission for enrollment from one that cannot be read. Testing a
  shared remote connection also checks Library source listing, and failed
  listings show a useful message instead of a server-reachability error. New
  remote connections default to Library-only use, so a read-only SFTP account
  is not tested for backup access unless selected (#262).

- Trash GC preview now loads the active plan when another request claims it
  first, so operators can review and abort the existing plan instead of seeing
  an error.

- Unify local create-only publication on filesystems without hard links (#249):
  uploads, URL imports, native completion, cache fills and root markers use the
  same safe copy fallback. Probe staging for every Vault provider and report
  its limitations once at startup and in Settings, without changing the Vault's
  safety tier. Preserve pinned-directory and identity checks during recovery.

- File uploads now stage successfully on Unraid SHFS and other filesystems
  that refuse hard links, including resumable uploads and native multipart
  completion. Staging and storage downloads use an exclusive copy without
  overwriting existing files. The Unraid guide explains the fallback and how
  to rotate and preserve diagnostic container logs.

- A process that started while an interrupted restore or Vault migration still
  needed recovery now starts its background work once recovery resolves it,
  instead of queueing work nothing ran until the next restart.
- Opening a folder in the library no longer swaps the grid for a loading
  skeleton; the current folder stays on screen until the next one is ready.
  Folders are also prefetched when the pointer rests on them or they receive
  keyboard focus, and a folder's readme is requested only when it has one and
  is cached for later visits (`CollectionRead` gains `has_readme`).

- Mounted Library source folders keep their exact capitalization and spaces in
  collection labels and write-back destinations. Case- or punctuation-distinct
  folders remain separate, including on rescan of previously indexed sources.
- Double-clicking a collection in the library sidebar keeps that collection open
  instead of returning to All Models.
- Long nested collection paths stay within the upload dialog's collection selector.

- "Or select a folder" in the Bulk upload tab opens the folder picker again. The
  hidden inputs sat inside the clickable drop zone, so the folder input's click
  bubbled to the zone and the file picker opened on top of it; only drag-and-drop
  could queue a folder.

- Browser Back now returns through the Vault's collection navigation before leaving for an earlier page.
- Model cards show the collection name in their badge instead of its full hierarchy path.
- Long collection paths no longer push the Create Family model picker beyond the dialog edge.
- A fault inside the browser tab is no longer reported as "Couldn't reach the
  server". Only real `fetch` rejections map to that message; any other `TypeError`
  now says to reload the page, and keeps its original text for diagnostics.

- The Unraid Community Applications catalog has one current PrintStash listing;
  the old API and frontend templates are marked deprecated for existing users.

- The Unraid template uses the unified image with one persistent appdata mount,
  a working first-run setup default, and Unraid file-owner defaults.

- Printables captures request each selected file host's browser permission once
  before downloading, avoiding repeated permission dialogs for multi-file imports.
- Browser captures accept multi-file selections within the review limit, release
  unfinished upload slots after transfer failures, and explain capacity errors.

- Uploads work again when PrintStash is opened over plain HTTP on a LAN address
  (for example `http://192.168.1.10:3000`). Browsers hide `crypto.subtle` outside
  secure contexts, so the new resumable upload failed while hashing the file and
  reported "Couldn't reach the server" before sending anything. The browser now
  falls back to a JavaScript SHA-256 there.

- Provider connection errors now distinguish missing MyMiniFactory OAuth setup,
  rejected Cults credentials, provider outages, and invalid provider responses.
- Routine HTTP client requests no longer fill INFO logs during PrusaLink polling;
  printer errors and transport warnings remain visible.

- AI Search mutations enforce token write scope, including caption edits, settings,
  generation management, local model operations and personal preferences.

- Library search keeps typing and Enter in the current library view. A labeled
  “Search with AI” action opens AI results; result cards no longer show retrieval
  explanations.
- Model detail tabs stay in one row, scrolling within the tab bar when needed.
  Similar Models keep readable names and reachable comparison actions in narrow panels.
- The library exposes multipart creation as a separate action on desktop and mobile.

- AI search recovers bounded name misspellings, finds functional holder metadata,
  and rejects weak short-query matches before combining retrieval signals.
- Caption edits and dismissal reserve the SQLite writer before reading, avoiding
  failed updates when background indexing commits concurrently.
- Sparse search avoids temporary SQL query-name collisions on Python 3.13 while
  preserving keyword scores and candidate filtering.
- The legacy MinIO migration helper pulls its unchanged, digest-pinned release
  from the official Quay registry.

- AI Search guides setup and preserves keyboard focus between basic and advanced controls. Clearing a query cancels stale navigation; result views support a grid, list and on-demand match details.
- Deferred search projection commits bounded source notifications with content edits and hides stale evidence until refreshed. Sparse ranking preserves independent SQL identities without excessive nesting.

- Search backfill yields to complete user write requests, including upload staging
  and cleanup, without holding a database transaction while waiting.
- AI Search bounds permission checks and Model-card loading to result identities,
  avoids repeated full top-k sorting during portable vector scans, and keeps
  periodic SQLite projection-repair transactions short during browsing.
- Search backfill drains bounded batches between periodic pauses, removing the
  one-second delay per embedding batch while preserving maintenance and shutdown
  coordination. Settled active generations stop a burst without inference.
- Restoring AI Search backups no longer requires optional vector extensions to
  inspect unversioned databases. Durable vectors remain searchable through the
  portable backend while native acceleration is disabled.

- AI Search activation acquires the SQLite writer lock before verification, so
  concurrent worker commits cannot invalidate the cutover snapshot. Search and
  ordinary Model results start without optional search annotations.

- Caption text and unsaved edits now clear when the signed-in account changes,
  including account changes received from another browser tab.

- Browser Pending Imports accept signed-in session cookies while preserving bearer-token precedence and browser-device scope restrictions.

- Printables capture and selected-file downloads use supported GraphQL fields, retaining creator and license metadata.

- Preserve the original HTTPS scheme when the frontend proxy sits behind a TLS-terminating reverse proxy.

- Mounted Library sources retain preview and download access when their indexed
  Artifacts have a source key, without treating them as remote storage connections.

- Idle similarity polling no longer transiently blocks backup restoration with a storage-retention conflict.

- Ordinary dense meshes such as the repository Benchy now receive complete
  similarity analysis at the default budget. Geometry ordering, convex hulls,
  nearest-surface queries and thumbnail allocation use less work and memory;
  repeated exact comparisons reuse compatible proofs after checking source bytes.
  Capture and ingestion share these improvements, including bounded STEP output
  and Linux service memory-limit detection.

- Active print jobs no longer remain paused indefinitely after an out-of-band
  emergency stop. Authoritative idle printer updates now close interrupted jobs,
  with an operator recovery action for stale history when no update arrives.

- The Model detail back arrow returns to its containing collection instead of
  always returning to the library root, including nested collection paths.

- Mounted Library source enrollment now rolls back known marker failures instead
  of leaving a conflicted source behind, reports read-only marker failures
  explicitly, and documents the one-time writable mount required for enrollment.

- Removing a library source no longer fails with a server error when one of its
  files was already in the trash. The failed attempt had also moved the source's
  models to the trash while leaving the source itself in place.

- PrusaLink now discovers the printer's advertised storage root, using `/usb`
  on Buddy/Core One firmware while retaining `/local` compatibility, so file
  inventory, upload, start and deletion no longer surface a false authentication
  failure.

- Pending Imports remain readable when an older or damaged capture manifest is incomplete, without overwriting the stored capture data.

- Browser pairing accepts local addresses without a scheme and explains invalid
  setup input. First-run setup keeps pairing controls visible in the popup;
  transfers remind users to keep it open until completion. Chrome and Edge
  packages omit Firefox-only manifest settings.

- Documented pinned Nextcloud and WsgiDAV cleanup evidence, including ETag
  collisions, conditional quarantine and lock expiry. WebDAV physical deletion
  and automatic retention remain disabled; replacement bytes stay protected by
  the production adapter's guarded cleanup policy.

- Remote Library sources and backup replicas use explicit streaming transport
  contracts. Reader and directory handles close on early exit, and replica
  publication no longer implies managed atomic creation. SFTP recovery is
  exercised through the shipped image; native Local and S3 Vault paths remain.

- Backup deletion refuses destinations without an exact owned-object deletion operation, including manually confirmed requests. Unsupported retention keeps replicas and ownership evidence intact without repeated provider-error warnings. Mutable S3 null versions use conditional ETags.
- Verified OpenDAL S3 backup replicas can now witness GC when current target and failure-domain evidence proves independence. Approval and finalization remain bound to the exact owned archive and quarantine deadline.

- SFTP backup profiles can probe, list, verify and restore remote-only archives.
  Manifest reads stream through bounded buffers and close their remote handles
  on early exit; failed downloads remove their temporary bytes.

- Remote Library scans preserve ETags, versions and unknown modification times.
  Equal-size changes trigger the next scan; sources without change markers are
  hashed on every scan. Reads use supported version or conditional constraints
  and reject metadata drift before indexing.
- Storage settings and backup lists distinguish catalog removal, exact physical
  deletion, automatic retention and GC evidence. Unavailable image services and
  retained bytes have explicit explanations; a connection probe does not imply
  safe deletion. Guarded catalog removal keeps its confirmation and now states
  that stored bytes remain.
- The full container image includes the S3 transport used by remote Library
  sources and backup connections. Image checks now exercise remote-only S3
  recovery on both supported architectures.
- SFTP streaming releases its connection, reader, and event loop when opening
  fails, a read is cancelled, or cleanup itself encounters an error.
- Garbage collection requires current evidence of independent storage failure
  domains. Different profiles, credentials, or prefixes cannot authorize
  deletion using a backup on the same storage. Custom targets require an
  administrator declaration; changes invalidate an approved plan.
- Remote Library sources reject incomplete or oversized downloads before
  indexing, so a truncated first read cannot create an Artifact from partial bytes.

### Performance

- Bound each geometric similarity comparison to three minutes so a pathological
  mesh pair cannot occupy the scan worker for hours; exhausted pairs are counted
  as failed verifications and the scan continues.
- Similar Model analysis now reuses triangle measurements during surface
  comparisons and avoids Trimesh array tracking inside geometry calculations,
  reducing CPU time without changing comparison evidence.

- **Imports no longer copy files into local storage.** A staged upload, URL
  import, library-transfer archive entry or Bambu print capture
  becomes its library file by hard link when staging shares the library's
  mount, which the single `/data` volume guarantees: instant, whatever the file
  size, with no second copy on disk. Local backups publish their archive the
  same way when no remote replica needs it. Where a link is impossible (another
  mount, or a filesystem without hard links) the file is copied as before, and
  Settings warns "Imports are copied, not hard-linked" with a link to the
  storage layout guide, which lists the layouts that keep hard links.

## 0.13.0

[Published September 4, 2026](https://github.com/xiao-villamor/PrintStash/releases/tag/v0.13.0).

**Back up before upgrading. This release includes additive database migrations
and storage configuration/safety changes. Existing S3-compatible buckets must
be provisioned before startup; review [UPGRADE.md](./UPGRADE.md).**

### Added

- **Multipart Models.** The Vault can group existing Models into named pieces
  and alternatives, with independent tags and PDF, Markdown or image guides.
  Adding or deleting a grouping never moves or deletes a Model, its files, or
  its revisions; Models remain directly accessible and reusable in multiple
  groupings.

- **Quick restart from Settings.** Administrators on supervised deployments
  can now gracefully restart the PrintStash API without opening container
  details. Official Compose stacks enable the action through their existing
  `unless-stopped` restart policy; unsupervised source launches keep it hidden.

- **Read-only remote libraries and guarded garbage collection.** Reusable,
  encrypted S3-compatible, WebDAV, and SFTP connections can discover external
  files through bounded, resumable scans without writing back to the source.
  Destructive cleanup now requires an immutable preview digest, a recent fully
  verified independent backup, explicit approval, quarantine, and final
  revalidation; scheduled maintenance can never approve a deletion plan.

- **OpenDAL Library sources and remote backup replicas.** S3 Library sources
  now use the shared OpenDAL adapter, Google Drive joins S3 and WebDAV as a beta
  read-only source, and reusable remote connections can serve Library sources,
  replicate locally committed archives, or do both. Settings keeps these S3,
  WebDAV, SFTP and Google Drive profiles together under Remote storage. Remote
  restore verifies provider identity and SHA-256. Backup management now has its
  own Settings section, accepts validated archive uploads, and can discover and
  adopt existing archives from configured OpenDAL backup connections. Providers
  without immutable delete identity are excluded from automatic retention and
  Vault-GC evidence.

- **Scheduled backups with per-mode destinations.** Administrators can opt in
  to one daily backup at a selected UTC time and independently choose which
  enabled local or remote destinations receive manual or automatic copies.
  Existing installations keep local storage selected after upgrade, but may
  switch either mode to remote-only storage. Backup copies can be deleted from
  Settings after exact-source verification.

- **Reliable Google Drive backup uploads.** Google Drive archives are now sent
  through OpenDAL's one-shot writer, so backups larger than one transfer chunk
  no longer fail after their first chunk.

- **Guarded remote storage hardening.** WebDAV publishes through atomic
  `MOVE`/`Overwrite: F`; SFTP uses exclusive create with pinned host keys.
  Both are Guarded: permanent deletion requires confirmation and scheduled
  purge remains disabled. NAS-linked files stay user-owned and are never
  deleted by vault ownership maintenance; restores require the same provider
  and namespace. Azure and GCS remain deferred.

- **Runtime-probed storage capability tiers and remote providers.** Local and
  S3 storage now report Verified, Guarded, or Unguarded guarantees from runtime
  probes; durable publication intents and one-shot destructive confirmations
  protect weaker backends. Setup and Settings add typed presets for S3, R2,
  B2, Wasabi, self-hosted S3, Nextcloud, WebDAV, and SFTP. The full image pins
  Apache OpenDAL core 0.58.2 and supports SFTP password or mounted-key
  authentication ([#90](https://github.com/xiao-villamor/PrintStash/issues/90)).
- **GitHub-flavoured Markdown tables.** Collection READMEs and Markdown
  documents now render pipe-table syntax as semantic tables while retaining
  the existing sanitisation boundary
  ([#88](https://github.com/xiao-villamor/PrintStash/issues/88)).
- **Rich URL capture and Model Source records.** Pending Imports can now accept
  browser-transferred files, show complete/partial outcomes, retry only failed
  or partial captures, and preserve per-Artifact source snapshots, confirmed or
  inferred fields, and explicit user overrides. Portable library archives carry
  optional provenance sidecars while remaining compatible with earlier exports.
- **Authenticated marketplace capture in the browser extension.** Printables
  file selection and MakerWorld package selection now use the browser's own
  authenticated session, with guided pairing, revocable named devices,
  localhost permission setup, build identification, and clear partial/failure
  states. PrintStash does not receive the marketplace session cookies.
- **Capture provider connections and browser pairing.** Per-user MyMiniFactory
  OAuth and Cults metadata connections, plus named and revocable paired browser
  devices, support source-aware capture without sharing source-site sessions.
- **Bambu LAN reproducibility evidence.** Externally started Bambu jobs now
  preserve the task, subtask, project, profile, plate, layer, nozzle, and G-code
  identities the printer actually reports. PrintStash makes a bounded,
  best-effort capture of exact G-code or project 3MF files while they remain in
  the printer's FTPS cache, labels exact/metadata/basic evidence honestly, and
  can preview archived G-code contained in a captured 3MF
  ([#69](https://github.com/xiao-villamor/PrintStash/issues/69),
  [#70](https://github.com/xiao-villamor/PrintStash/issues/70),
  [#82](https://github.com/xiao-villamor/PrintStash/issues/82)).

### Security

- Delegated printer administrators can no longer redirect provider endpoints or
  forward stored credentials, view-only shares no longer expose original G-code,
  blank JWT secrets are replaced automatically, and optional Postgres, SeaweedFS,
  and migration MinIO services stay off host interfaces by default.
- Capture rejects URL credentials and strips secret-shaped URL parameters. It
  does not retain raw HTML, source-site cookies, OAuth codes, signed download
  URLs, resolved credentials, or staging paths; active provider credentials are
  encrypted at rest and never returned. Provider traffic is restricted to
  bounded, validated endpoints.

### Changed

- **External storage is now presented as Library sources.** Settings uses one
  ownership-aware flow for mounted folders and read-only S3, WebDAV, and SFTP
  connections, with explicit no-copy and no-delete guarantees throughout the UI.
- **Legacy S3 backup fields leave Settings.** Storage now contains only managed
  Vault storage and local backup retention. Existing legacy configuration remains
  readable for upgrades, while new remote profiles live under Remote storage.
- **Multipart sets now live in the main Models library.** The default Organized
  view shows a set once without duplicating its member cards; Everything,
  Multipart sets only and Parts only make every reusable Model accessible without a
  second navigation mode. Search always reveals matching member Models, and
  multipart cards use the same square visual language, tag actions and per-user
  favorites as ordinary Models. Set-owned covers may be uploaded privately from
  the user's computer or use an external HTTP(S) image without depending on a
  member preview. Set details retain their read-only overview, an empty-state Add
  part action and an explicit editor for metadata, tags, cover, ordered pieces,
  variants and guides.
- **Model tags are now discoverable from the library.** Editable model cards
  and detail headers expose a direct Add/Edit tags action, where users can find
  existing tags or create and assign a new one without entering full model edit.
- **Thumbnail generation now shares one versioned visual recipe.** Full,
  streaming, fallback, embedded 3MF, and browser preview paths use deterministic
  framing and an upper-hemisphere camera. Durable recipe/hash caching coalesces
  concurrent work across instances, enforces database-backed render slots, and
  prevents repeated CPU/GPU cost for ready or deterministically failed results.
  Screenshots render on demand from the visible scene without retaining the
  drawing buffer, reject empty captures, and obey texture and 16-megapixel caps.
- **The browser extension now shows its normal SemVer release.** The popup header
  displays the packaged `0.x.y` version, and every browser manifest derives that
  version from the extension package so release identifiers cannot drift.
- **Storage ownership is data-plane only.** PrintStash no longer creates S3
  buckets or changes lifecycle policies. It inspects versioning/lifecycle state
  to report safety, keeps backup S3 configuration independent, and requires an
  explicit acknowledgement before starting on Unguarded storage. Legacy
  `VAULT_STORAGE_BACKEND`/S3 settings remain accepted; new deployments use typed
  provider configuration.
- **Dense STL previews preserve surface coverage.** Oversized binary and ASCII
  meshes now use an isolated, bounded two-pass streaming renderer before the
  deterministic sampled fallback, keeping previews coherent without loading the
  full mesh into API memory ([#67](https://github.com/xiao-villamor/PrintStash/issues/67)).
- **Embedded 3MF previews take precedence.** Valid slicer-provided PNG previews
  bypass mesh regeneration, while invalid or oversized candidates are skipped
  safely in favour of the next bounded candidate.
- **Authenticated package downloads moved out of the API.** Server-side
  marketplace authentication has been retired in favour of paired-browser
  transfer, keeping source-site credentials in the user's browser.
- **Shared domain and UI packages now own reusable behaviour.** Archive, G-code,
  mesh, networking, notification, import, and printer logic is consolidated in
  `printstash-core`; frontend domain helpers and UI primitives live in internal
  workspace packages. Application startup now composes storage, queues,
  realtime, sessions, and printer providers explicitly while retaining the
  local-first defaults and existing API contracts.
- **Frontend toolchain moved to oxc.** ESLint and `typescript-eslint` are
  replaced by [oxlint](https://oxc.rs), formatting is now enforced by
  [oxfmt](https://oxc.rs) (the frontend was previously unformatted), and
  typechecking runs on the TypeScript 7 native compiler — about 6x faster
  (`3.97s` to `0.66s` on this tree). Dropping `typescript-eslint` is what makes
  TypeScript 7 usable at all: it has no stable programmatic API until 7.1.
  `pnpm lint` and `pnpm typecheck` keep their names; `pnpm format` and
  `pnpm format:check` are new and `format:check` gates CI.
- **Lint rules now reject low-evidence typing.** The
  [anti-slop](https://github.com/dmmulroy/anti-slop) rule set is vendored at
  `frontend/tools/oxlint/anti-slop/` and enabled as errors, alongside oxlint's
  React and Vitest rules. `react/set-state-in-effect`, previously disabled, is
  now enforced.
- The i18n coverage test parses JSX with `oxc-parser` instead of the TypeScript
  compiler API, which TypeScript 7 no longer exposes.
- **Tests now mirror production ownership.** Backend tests are separated into
  unit, integration, live-contract, and end-to-end lanes; frontend app, shared
  packages, browser extension, mock-API Playwright, real-backend Playwright,
  storage-provider E2E, migration convergence, and branch-coverage floors are
  independent gates. A Docker pre-release harness covers PostgreSQL, S3,
  Spoolman, Authentik, and printer emulators, and arm64 images build on native
  runners.

### Fixed

- Vault Audit now explains why unlinked files are retained, shows their type,
  size, and modification time when available, totals the space they may reclaim
  after review, and makes clear that marking a finding reviewed never deletes
  its file.
- Restoring a backup now safely reuses storage objects whose size and SHA-256
  already match the archive, so an in-place recovery no longer fails merely
  because its immutable files are still present. A genuine destination
  conflict still fails before any write, but now removes its preflight journal
  and releases maintenance mode instead of leaving the vault read-only. If an
  interrupted restore outlives the browser session, administrators can sign in
  through an access-only recovery session and resume it without admitting a
  concurrent database write. Container restarts preserve valid local ownership
  receipts, and backups affected by an earlier metadata-only ownership repair
  can restore after exact SHA-256 and inode verification.
- Interrupted OpenDAL backup publications can now reconcile their persisted
  ownership receipt instead of failing while constructing the verification
  copy.
- Library view now remembers the user's selection, and new browsers default to
  Everything instead of Organized.
- Exploratory-QA fixes now keep live locale changes consistent, translate the
  library result count, validate Model names, backup retention, and filament
  costs visibly, identify remote backup destinations accurately, keep delete
  and restore warnings distinct, and confirm preset deletion before removing
  it.
- Remote-only backups now restore archives containing both Artifact data and
  generated thumbnails, and missing rebuildable remote derivatives no longer
  abort backup creation with a provider-specific `NotFound` error.
- Full container images now register OpenDAL's advertised Google Drive
  transport. Remote-connection tests align their controls at intermediate
  widths and report unavailable provider support explicitly instead of an
  internal server error.
- Multipart Model editing now keeps part actions, variants, metadata, and the
  Save action in the mobile flow. Model-detail previews reserve a larger touch
  surface, keep their file label clear of viewer controls, and use 44px mobile
  targets without handing drag gestures to the page.
- Selecting **None** while editing a Model now removes its Collection
  assignment instead of leaving the Model in its previous Collection
  ([#110](https://github.com/xiao-villamor/PrintStash/issues/110)).
- PDF guides recover from browsers that cached the pdf.js worker before its
  production MIME type was corrected and use PDF.js's compatibility worker for
  mobile browsers that cannot start its modern build. Protected PDFs are passed
  to the worker as downloaded bytes instead of Android-inaccessible `blob:`
  URLs; module-worker responses revalidate, and renderer failures report their
  underlying error.
- Backup restore confirmations now keep long source identities, namespaces,
  and checksums contained within the dialog at desktop and mobile widths.
- Saved light and dark theme preferences now survive a page refresh under the
  production Content Security Policy.
- MakerWorld package resolution accepts both current root-level and compatible
  nested link responses, and Thingiverse model pages list and transfer selected
  individual files instead of manufacturing a model ZIP candidate.
- Browser-extension failures now lead with a short recovery step and keep safe
  diagnostic codes in a collapsed technical-details section.
- Cached 3D previews no longer leave their loading spinner over an already
  rendered model when the same Model is reopened.
- Manual backups no longer fail when a superseded thumbnail or another
  rebuildable preview projection is absent from storage; original Artifact
  bytes remain mandatory.
- Completed uploads no longer leave a duplicate generic Import task polling
  forever; clients also reconcile the stuck duplicate rows persisted by the
  affected build.
- Task Center reconnects now request every locally active job explicitly, so a
  thumbnail rebuild or upload that finished while the browser was disconnected
  reaches its terminal state instead of spinning forever after normal history
  expires. Jobs the server genuinely no longer knows become retryable failures.
- Completed ingestion now bypasses the legacy response cache when refreshing
  the vault grid, outliner, and facets, so a newly uploaded Model appears
  without a page reload.
- Full, streaming, and sampled thumbnail renderers now take their material
  albedo from the same versioned preview recipe, preventing large-STL previews
  from looking like a different colour or material.
- **BGCODE uploads now work from every browser upload surface.** Main uploads,
  vault drag-and-drop, and revision uploads now accept PrusaSlicer `.bgcode`
  files and route them through the existing binary G-code metadata and thumbnail
  pipeline.
- Uploads at exactly the configured per-file limit now reach the route's precise
  `upload_too_large` response instead of being rejected as an oversized request.
  The API and reverse proxy retain a separate bounded multipart headroom above
  that per-file cap
  ([#94](https://github.com/xiao-villamor/PrintStash/pull/94)).
- API containers now honour positive numeric `PUID` and `PGID` values for
  bind-mounted data, repair ownership when that identity changes, and reject
  invalid or root IDs before migrations start
  ([#83](https://github.com/xiao-villamor/PrintStash/issues/83)).
- 3MF previews now preserve component and build transforms used by 3D Builder
  projects when producing the browser's STL representation
  ([#84](https://github.com/xiao-villamor/PrintStash/issues/84)).
- Pending Imports now preserve completed/partial outcomes across polling,
  refreshes, retries, and cleanup; can be dismissed after capture without
  affecting imported Models or Artifacts; block deletion while resolution is
  active; recover legacy staging indexes; and no longer let expired terminal
  jobs break a later upload.
- Bambu LAN now uses persistent report-topic subscriptions without losing
  request-topic commands, merges partial reports, reconciles evolving job
  identities without conflating printers or print cycles, retains project-file
  hints, and retries FTPS capture only for explicit transport faults.
- Legacy local Artifacts can be adopted safely into the storage-ownership
  ledger, while garbage collection and permanent deletion continue to preserve
  bytes that PrintStash cannot prove it owns.
- Legacy local and S3 backup archives can be discovered and explicitly adopted
  after full validation without copying their bytes. Exact-source identity keeps
  same-id replicas collision-safe across listing, restore, deletion, and
  retention, while restore journals and interrupted S3 publication recovery now
  fail closed on ambiguous archive or provider identity.
- Fleet scheduling and printer queues now exclude deleted jobs, and fleet editor
  selections are validated instead of being accepted through stale UI state.
- Frontend hardening uncovered and fixed a missing-`starred` Model-card crash,
  an upload dialog that could overwrite the user's Collection choice after a
  query resolved, and error-message lookups that could traverse object
  prototypes.
- **`greenlet` is now declared directly, so the async database capability works
  on Apple Silicon.** SQLAlchemy requires `greenlet` for every asyncio code path
  but declares it only for `platform_machine` in `AMD64`, `WIN32`, `aarch64`,
  `amd64`, `ppc64le`, `win32`, `x86_64`. macOS on Apple Silicon reports `arm64`,
  so that marker was false and `uv sync` left `greenlet` out — an async engine
  then failed at runtime on a developer Mac while passing in CI. `aiosqlite` also
  joins the `dev` group, so the SQLite async contracts run everywhere instead of
  skipping (4 skipped tests became 4 passing ones).

## 0.12.1

### Fixed

- **Container startup reliability.** API images now give legacy or
  operator-supplied `uv run` commands a fresh user-writable runtime cache and
  disable runtime environment synchronization. This prevents the unprivileged
  API process from crash-looping on the root-owned build cache
  ([#77](https://github.com/xiao-villamor/PrintStash/issues/77)).

## 0.12.0

**Back up before upgrading. This release includes additive database migrations and deployment/dependency changes; PostgreSQL, MinIO, and lite-image users should review [UPGRADE.md](./UPGRADE.md).**

### Added

- **Material-aware fleet dispatch.** Printer tools and material feeds now track
  their source, Bambu AMS and Moonraker active-Spoolman state can synchronize
  automatically, and G-code preflight compares material and nozzle metadata
  before a direct send. Fleet batches add copy counts, group constraints,
  priority lanes, audited mismatch overrides, optional operator release gates,
  and an at-a-glance printer board
  ([#73](https://github.com/xiao-villamor/PrintStash/issues/73)).
- Preview settings now control interactive 3D/G-code render sharpness, downloaded screenshot resolution, and generated Model image resolution, with a background action to recreate existing Model previews.
- Import jobs now publish durable completion metadata, explicit complete/partial outcomes, thumbnail status and stable reasons, restart recovery, monotonic progress, structured metrics/logs, and no-store polling.
- A memory-bounded streaming STL fallback generates 640×480 WebP thumbnails for oversized or otherwise unrasterizable meshes, including Vault Maintenance repair and Bulk upload flows ([#67](https://github.com/xiao-villamor/PrintStash/issues/67)).
- Bambu LAN beta now records externally started prints using the identity fields reported by the printer and makes a best-effort capture of exact G-code or project files while they remain in the printer's FTPS cache, clearly labelling metadata-only history when no Artifact can be recovered.
- Separate `printstash-api` full and `printstash-api-lite` images expose browser, STEP, and thumbnail capabilities through authenticated health details; lite retains NumPy/Pillow/Trimesh thumbnailing without Chromium or OpenCASCADE.
- A transitional, idempotent MinIO-to-SeaweedFS helper copies objects without deletion and verifies their downloaded content with a digest-pinned rclone image.

### Changed

- New password hashes use Argon2; successful login transparently upgrades legacy bcrypt hashes while preserving bcrypt's historical 72-byte behavior only for legacy verification.
- Mesh processing now uses NumPy 2, Trimesh 5's `load_mesh()`, and Cascadio 0.1.1, including STEP support in full amd64 and arm64 images.
- PostgreSQL now uses Psycopg 3 for sync and optional async engines. `aiosqlite` moved to the opt-in `async-db` extra, and unused `asyncpg`/Psycopg 2 dependencies were removed.
- FastAPI, Starlette, SQLModel, SQLAlchemy, Alembic, Uvicorn, WebSockets, and compatible patch/minor dependencies were refreshed; direct runtime dependencies and deptry checks now make dependency ownership explicit.
- Patchright and Cascadio moved to `browser`, `step`, and `full` extras. The lite API image is more than 700 MiB smaller than full without losing mesh thumbnail generation.
- The normal Compose stack no longer contains MinIO; SeaweedFS remains the bundled S3-compatible service, while external MinIO endpoints remain supported.

### Fixed

- Vault Maintenance now derives severity totals from the findings it actually
  returns, shows the complete finding count, and skips missing-file checks for
  trashed Models, Artifacts, Documents, Collection images, and external links.
- Printer-card image visibility now reloads and synchronizes from its saved
  browser preference, while browsers without a saved language start in English
  instead of inheriting the browser locale.
- Confirmation dialogs now translate their title, description, Cancel,
  destructive action, and Close label consistently, expose an accessible
  dialog name, remove empty header spacing, and stack long actions on narrow
  screens.
- Startup and hourly maintenance no longer infer file ownership by recursively deleting unindexed objects from configured storage. First-run local vault paths must now be writable, dedicated empty directories; failed uploads clean up only their exact destinations, and occupied paths are never overwritten. Existing NAS and Nextcloud folders belong under External Libraries.
- Task Center is now the single import-job transition owner, emits one terminal event per job, rejects stale/out-of-order polling responses, resumes active work after reload/connectivity changes, and coordinates one post-Bulk refresh.
- Import jobs cannot report completion before Model, Artifact, Metadata, primary storage, and expected thumbnail outputs are visible from a fresh session.
- Oversized valid STL uploads no longer silently finish without thumbnails, and partial thumbnail outcomes remain visible and repairable instead of masquerading as complete success ([#67](https://github.com/xiao-villamor/PrintStash/issues/67)).
- STEP tessellation now runs in a disposable child process with a cgroup-aware memory budget and timeout, so an overly complex file degrades without taking down the API process.
- OIDC login now accepts issuer URLs that differ only by a trailing slash, fixing Authentik `PER_PROVIDER` configurations while continuing to reject genuinely mismatched issuers ([#71](https://github.com/xiao-villamor/PrintStash/issues/71)).

### Security

- Long, Unicode, and malformed password inputs and damaged legacy hashes now fail in controlled paths, and dependency CI adds weekly uv lock updates plus explicit vulnerability/dependency hygiene gates.

## 0.11.4

**This patch-version release is an explicit exception to normal 0.x patch policy: it adds cursor pagination endpoints and an append-only index migration. Back up before upgrading.**

### Added

- Model browsing now has globally sorted cursor pagination for date, name, print success, last print, duration, filament, and cost, plus a lightweight desktop-outliner endpoint.

### Fixed

- Portable library exports now enforce the same entry and uncompressed-size ceilings as imports, and verify every source Artifact while streaming, so PrintStash does not produce an archive it would reject on round-trip.
- Remote thumbnails now expose storage ETags and honor `If-None-Match` with a bodyless `304`, matching local thumbnail cache revalidation.
- Task Center synchronization now releases timers on cleanup, pauses while the tab is hidden, stops when idle, and backs off after transient errors.
- Permanent deletion now preserves user-owned external/NAS bytes while consistently removing vault-owned Artifact blobs, thumbnails, dependent rows, Document files, and embedded Document images.
- Password resets, account activation changes, role changes, and logout now invalidate all access and refresh sessions durably; refresh-token rotation is atomic under concurrent requests and expired rows are pruned in bounded batches.
- First-run setup now commits its configuration, initial superuser, and completion marker in one transaction, so an interrupted request cannot leave a half-configured vault.
- Concurrent administrator changes can no longer deactivate or demote the final active superuser.
- OIDC callback provisioning now participates in backup-restore write quiescing, and cookie-authenticated mutations retain their actor in audit logs.
- Manual print-history entries now reject trashed Artifacts and invalid states instead of silently treating bad state input as completed.
- Document trash now supports listing, restore, permanent purge, and retention GC without leaking its binary or embedded-image blobs.
- Rate-limit state now evicts expired or least-recently-used IP buckets at a fixed cardinality ceiling.
- Shutdown now cancels and awaits every managed background loop before closing shared clients.
- Fleet queue pagination now applies printer permissions in SQL before page limits, and one live default printer is enforced by the database with deterministic migration repair.
- Orphan-database adoption now compares column types, nullability, defaults, keys, constraints, indexes, and partial predicates before stamping a schema as current.
- Vault garbage collection now removes unreferenced STL caches and Collection images while preserving shared derivatives until their final owner is deleted.
- Backup APIs now publish database capabilities and return a stable unsupported response for PostgreSQL instead of failing late in SQLite-specific code.
- Numeric environment limits are validated at startup, including archive and S3 lifecycle relationships, while documented zero-value sentinels remain supported.
- OpenAPI now describes the actual HTTP Bearer JWT contract used by programmatic clients.

### Changed

- The supported deployment topology is explicitly one API process per vault. Startup claims a vault lock and fails fast when another API process is active; detailed health reports this topology.
- PostgreSQL 16 now has a real CI contract gate covering fresh migrations, CRUD/RBAC enums, partial indexes, and concurrent refresh-token consumption; critical backend modules and architecture seams also have an incremental Pyright gate.
- The bundled local S3 service and real-storage CI gate now use pinned SeaweedFS 4.41 instead of archived MinIO. Existing MinIO volumes remain available through an explicit legacy profile for deliberate migration.

### Security

- The container build now pins the `uv` toolchain image to version `0.12.1` and an immutable multi-architecture digest.

### Performance

- Portable archive export now scopes accessible Models directly in SQL instead of first materializing the full metadata export, keeps large ID sets inside SQL subqueries, and hashes Artifact data in bounded chunks.
- Portable archive import validates Artifact members in bounded chunks and runs blocking upload, ZIP, filesystem, and database work outside the async event loop.
- Model metric sorts now run in SQL across the complete filtered library instead of draining every frontend page; mobile skips outliner leaves and desktop receives only its minimal tree fields.
- Background-job reconnect reads filter and bound persisted history in SQL before deserialization, while active polling runs only while work exists.
- External-library scans coalesce progress persistence to 250 ms or one-percent steps instead of committing once per unchanged Artifact.
- Model facets and vault counters now each use one aggregate database round-trip, backed by composite indexes for live Artifact, Model cursor, and background-job lookup paths.
- Fleet dispatch now processes bounded candidate batches, preloads routing and permission data in fixed-query snapshots, and moves synchronous database/import work out of async event loops.
- Initial font CSS is limited to the Latin subset, and Vite's native TypeScript path resolver replaces the redundant plugin.

## 0.11.3

**This patch-version release is an explicit exception to normal 0.x patch policy: it adds two user-facing features and an append-only database migration. Back up before upgrading.**

### Added

- **Elegoo Centauri Carbon upload.** Both Centauri Carbon models can now receive Vault G-code directly (chunked HTTP upload, independent of the SDCP/MQTT control channel), via an upgraded `pycentauri` dependency ([#57](https://github.com/xiao-villamor/PrintStash/issues/57)).
- **Spool coverage warning.** Selecting a spool on send now warns if it can't cover the revision's filament weight, or if that can't be verified (parsed weight missing, or the spool has no tracked remaining weight) — never assumed to be fine. The warning doesn't block sending ([#64](https://github.com/xiao-villamor/PrintStash/issues/64)).

### Fixed

- The Spoolman integration no longer enables consumption write-back by default; it stays off until an operator explicitly turns it on, since most providers (only Moonraker reports measured consumption today) could never act on it anyway ([#58](https://github.com/xiao-villamor/PrintStash/issues/58)).
- The Spoolman spool inventory (`GET /api/v1/spoolman/spools`) and picker now surface Spoolman's `location` field, so spools that are otherwise identical (same vendor, material, color) can be told apart across multi-slot changers (AMS, CANVAS, MMU) ([#58](https://github.com/xiao-villamor/PrintStash/issues/58)).
- Importing a zip archive with deeply nested folders no longer fails with "too many files" — the archive entry-count cap now counts real files, not the directory records a nested tree accumulates ([#61](https://github.com/xiao-villamor/PrintStash/issues/61)).
- Centauri Carbon setup and settings now explain that the Mainboard ID is needed for reliable printer commands while idle, paused, or errored, instead of describing it as a reconnection-only aid ([#65](https://github.com/xiao-villamor/PrintStash/issues/65)).
- Concurrent Artifact imports now reserve Revision numbers atomically. The upgrade repairs any duplicate Revision numbers or recommended markers already present, then adds database constraints that keep both invariants intact.
- SQLite backups now capture a transactionally consistent database snapshot, including committed WAL data, and archive the blob set owned by that same snapshot. Restore validates and stages the database and blobs, rolls storage changes back on failure, and pauses concurrent writers before applying anything.
- The migration runner no longer marks an incomplete, unversioned database as current. Orphan databases are adopted only when their schema matches the complete application schema; ambiguous states fail with recovery guidance instead of silently skipping migrations.

### Performance

- OctoPrint uploads now stream G-code into the multipart request instead of loading the entire file into memory first.

### Security

- Updated the Python `cryptography` dependency to its patched 50.0.0 release.

## 0.11.2

### Fixed

- The theme toggle now reads the theme already applied to the page instead of re-resolving it from storage, so it switches on the first click ([#55](https://github.com/xiao-villamor/PrintStash/issues/55)).

## 0.11.1

**This patch-version release is an explicit exception to normal 0.x patch policy: it adds features and append-only database migrations. Back up before upgrading.**

### Added

- **Vault Maintenance.** Superusers can run persisted Quick or Full audits, inspect severity-grouped findings, cancel hashing between objects, repair eligible thumbnail/Metadata/Revision findings, and verify backup archive structure and manifest membership.
- **Pending Imports and Quick Capture.** URL captures persist across restarts with owner-scoped review, retry, Collection/tag assignment, archive/file selection, and a minimal Manifest V3 browser helper that sends only current page URL/title.
- **Structured Model filters.** Artifact type, material, slicer, printer model, Revision status, print history/outcome, storage location, and upload date extend canonical URLs, facet counts, and Saved Views.
- **Per-printer access control.** Superusers can grant view, print, control, or admin roles independently for each printer. Printer, fleet, live WebSocket, remote-file, queue, routing, and maintenance APIs enforce the effective role; connection details and unavailable actions stay hidden in the UI.

### Changed

- Backup creation now fails if a database-owned blob is unreadable, missing, changes size, or vanishes while streaming instead of silently producing a smaller archive.
- Completed Spanish translations across the Model detail print-settings panel, card-metric and metadata-field pickers, and remaining Settings surfaces left over from 0.11.0's localization foundation.

### Fixed

- Clearing all Structured Model filters at once now removes every active filter and date range from the URL instead of leaving the last-applied one in place.
- The mobile bottom navigation no longer pushes "Profiles" into the overflow "More" sheet for administrators; it stays one tap away alongside Vault, Pending, and Printers.

### Security

- Pending Import URLs strip secret-shaped query parameters and reject embedded URL credentials; persisted manifests and API responses omit staging paths, cookies, and resolved download credentials.
- Vault-audit and repair endpoints are superuser-only, Pending Imports are owner-scoped, and facet counts use the same Collection RBAC scope as Model browsing.
- Printer grants are checked server-side on every REST and WebSocket boundary. Printing also requires existing Collection edit access to the source Model, and API keys inherit their owning user's printer grants.

## 0.11.0

### Added

- **Fleet queue and routing.** Administrators can queue Vault G-code across configured printers using manual, default-printer, or deterministic least-busy routing, then reorder, reroute, cancel, and retry eligible failed dispatches.
- **Maintenance-aware scheduling.** Printers can be placed in soft-drain mode, assigned one-off maintenance windows, and given a simple maintenance log without interrupting active prints.
- **Persistent background progress.** Import and scan job status now survives application restarts; interrupted non-replayable work is marked failed and retryable instead of disappearing or hanging indefinitely.
- **Fleet operations UI.** Printer management now includes Fleet, Queue, and Maintenance views, and Model send dialogs can add G-code to the fleet queue.
- **OIDC / SSO login.** Optional generic OpenID Connect supports Authentik, Authelia, and similar providers with discovery, authorization-code PKCE, validated ID tokens, collision-safe just-in-time users, configurable admin-group mapping, fallback local login, and encrypted setup under Settings → SSO.
- **Installable offline shell.** PrintStash now includes a web-app manifest and service worker so it can be installed as a PWA and reopen its cached shell when the server is temporarily unreachable.
- **Localization foundation.** A typed, persisted locale system ships with English and Spanish catalogs, a global language switch, and translated login, desktop, mobile, profile, and Settings navigation surfaces.

### Changed

- Immediate sends and scheduled dispatches share one storage-to-provider transfer seam while preserving provider capability checks and local-first storage behavior.
- Printer jobs expose additive routing, queue, provider identity, dispatch-attempt, and blocked-reason fields without removing existing history fields.
- The previously planned 0.12 Auth and Platform scope is included in 0.11.0.
- Fleet queue reads keep active work visible while limiting terminal history to 20 rows by default, with bounded pagination up to 100 rows in the UI and API.
- The local `TaskQueue` now wakes database-backed fleet dispatch immediately while timeout polling preserves queued work across restarts without Redis or another external service.

### Fixed

- Moonraker WebSocket connections now send the required `server.connection.identify` handshake before subscribing when an API key is configured, instead of silently subscribing unauthenticated.
- Bambu LAN MQTT commands wait for the printer's own report before treating a print/pause/cancel/resume as successful, and status queries read the pushed MQTT report instead of a nonexistent local HTTPS status endpoint.
- PrusaLink file listing, job state, and start-print now match the real v1 API: recursive folder listings, telemetry read from `printer` fields, and starting a file via `POST /api/v1/files/local/{path}` instead of the OctoPrint-style select/print body.
- Cancelling a printer job now also marks its active PrintStash job row as cancelled, instead of leaving it stuck in a started/printing/paused state after the provider cancel succeeds.

### Security

- Dispatches interrupted between provider upload/start and the final database write are marked as an unknown outcome and cannot be retried automatically, preventing accidental duplicate prints after restart.
- OIDC ID tokens accept only asymmetric RS/ES signing algorithms, and HTTPS callback configurations force Secure state, nonce, verifier, and session cookies.

### Operations

- Prometheus now reports fleet jobs, blocked work, dispatcher outcomes, scheduler liveness, and last-tick time; authenticated health details expose the same scheduler state.
- PWA registration bypasses HTTP caching for service-worker updates, replaces old cache generations, activates waiting workers, and revalidates cached static assets while preserving offline navigation fallback.

## 0.10.0

### Added

- **Bulk library editing.** Select up to 500 Models to move collections, add or remove tags, move to trash, or update labels across selected G-code revisions with atomic permission preflight.
- **Saved views and favorites.** Star Models per user and save common collection, tag, search, printer-presence, and favorites filters. Applying a saved view restores canonical URL filters.
- **Richer Artifact comparison.** Compare any two live Artifacts within one Model, including file, mesh, slicer, material, revision, and measured print-outcome differences.
- **Portable library migration.** Export a versioned ZIP containing accessible Models, original Artifact blobs, metadata, taxonomy, print history, favorites, and saved views; admins can safely import it into another installation with hash validation and deduplication.
- **Configured-root folder import.** Admins can trigger a targeted external-library scan below an already configured root without granting access to arbitrary server paths.

### Security

- **First-run setup is gated by a setup token.** The endpoint that creates the initial superuser cannot require a login, so it now requires `VAULT_SETUP_TOKEN` and returns `403 invalid_setup_token` without it. When the variable is unset the API generates a token per process and logs it while the vault is unconfigured, so a fresh install reads it with `docker compose logs api | grep "setup token"` and pastes it into the wizard. Restarting the API before finishing setup invalidates the logged token; set the variable for a stable one.
- Portable imports reject path traversal, missing blobs, unsupported manifests, oversized archives, and SHA-256 mismatches before database or storage writes.

### Changed

- Model detail now includes actual print counts, success rate, duration, filament, and cost when comparing Artifacts.
- **Daily library workflow polish.** Saved views now support search, recent ordering, update, rename, duplicate, and delete; mixed Model/folder selection adapts available bulk actions; destination search prevents invalid folder moves; sorting, compact density, keyboard shortcuts, recent folders, and undo reduce repetitive library work.
- Collection and tag management now lives in Vault, model editing, upload, and Settings; the redundant Catalog page and navigation entry have been removed.

### Fixed

- Artifact comparison rounds percentages and filament totals to readable precision instead of exposing floating-point artifacts, and the vault sort picker now uses the shared styled menu.
- Header and recent-folder menus now stay above adjacent vault surfaces instead of being obscured by sticky controls or the collection sidebar.

## 0.9.0

### Added

- **PrusaLink local FDM support (beta).** Connect modern PrusaLink with Digest
  username/password authentication or legacy installations with an API key.
  PrintStash supports live status, G-code upload, explicit start, remote file
  inventory/deletion, and pause/resume/cancel without using Prusa Connect cloud.
- **Elegoo Neptune 4-family setup.** Neptune 4, Pro, Plus, and Max can be added
  through a dedicated preset backed by the existing Moonraker/Klipper provider,
  keeping one tested transport and an identifiable printer variant.
- **Elegoo Centauri Carbon support (beta).** Original Carbon printers connect
  locally over SDCP/WebSocket, while Carbon 2 uses its access-code-protected
  local MQTT API. Both provide status and start/pause/resume/cancel controls.
  Upload and file inventory stay disabled because current firmware exposes no
  safe confirmed file API.
- **OctoPrint support (beta).** Connect a local OctoPrint/OctoPi instance with
  an API key for live status, G-code upload, explicit start, remote file
  inventory/deletion, and pause/resume/cancel.
- **Provider-aware printer setup.** The add-printer flow now offers Moonraker,
  Elegoo Neptune 4, PrusaLink, OctoPrint, and Bambu LAN with only the
  credentials required by each integration.
- **Printer model detection on the printer card.** Bambu (from its serial
  prefix) and Elegoo Neptune 4/Centauri (from the setup preset) show a
  best-effort hardware model automatically. Any printer's model can be set or
  corrected from a curated picklist to avoid typos, with an "Other" option
  for custom builds.
- **Bambu LAN Vault send support (beta).** PrintStash can upload plain-text
  G-code to a Bambu printer's local cache over implicit FTPS, then start the
  uploaded file through the local MQTT connection. Upload-only remains the
  default; starting requires the explicit **Start print immediately** option.
- **Provider-safe Bambu send guard.** Bambu sends now verify that the printer
  reports an idle/ready state before creating a transfer job, so an active or
  unreachable printer is rejected without leaving a job stuck uploading.
- **Provider capability matrix.** Printer integrations declare supported
  actions from one shared capability set (status, upload, start, controls,
  file inventory, raw G-code, and measured consumption). API diagnostics and
  frontend actions are derived from that data instead of provider-specific UI
  checks.
- **Provider conformance suite.** Every printer integration is exercised by one
  shared test pack: it must register, reject incomplete credentials, refuse the
  actions it does not declare without touching the network, and keep transport
  failures behind the common provider error surface. Adding a printer backend is
  now a single small class, so future providers arrive faster and behave
  consistently from the first release.
- **Printer management refresh.** Printer cards can optionally show model
  artwork, detected models can be corrected inline, and provider badges now use
  the shared visual language. Printer detail has a clearer idle/offline Status
  view, compact temperature telemetry, and a new Settings tab for editing names,
  groups, notes, model overrides, connection addresses, and provider credentials.
- **Dashboard-wide UI polish.** Document pages now share one responsive width
  and heading pattern; Settings, Statistics, Profiles, Organize, navigation,
  empty states, errors, and destructive confirmations use the same semantic
  surfaces and controls. Browser tabs also identify the current PrintStash page.
- **Consistent motion and feedback.** Model grids settle in with a short capped
  stagger, the batch toolbar rises and fades with selection, tabs move on the
  compositor, and modals, drawers, menus, and toasts use the same fast motion
  scale with symmetric close animations and reduced-motion support.

### Fixed

- **Predictable reconnect behavior.** Initial connection and subscription
  failures now use bounded exponential backoff, while a recovered provider
  clears its stale offline/error state on the first successful status update.
- **Bambu status failures reach the printer hub.** Polling errors no longer stay
  hidden inside the provider loop, preventing stale online state during a LAN
  outage and allowing the shared reconnect policy to take over.
- **Mixed-provider send controls are capability-aware.** The send dialog keeps
  upload-only printers selectable but disables **Send & Print** when any
  selected printer cannot start the uploaded file.

- **Consistent page width.** Printers, Statistics, Profiles, Settings, Organize
  and printer detail each defined their own scroll container and content width,
  so navigating between them shifted the layout sideways. They now share one
  `PageContainer` primitive with a single content width.
- **The batch selection toolbar animates.** Selecting models popped the toolbar
  into existence with no transition; it now rises and fades, and reverses
  cleanly when a selection is toggled rapidly.
- **Printer creation ignores duplicate submits.** Rapidly pressing **Add
  printer** can no longer create multiple database rows and unexpectedly advance
  the printer URL ID.
- **Navigation and overlays are more accessible.** Active navigation links now
  expose their current-page state, focus behavior is consistent, and shared
  confirmation dialogs replace browser-native destructive prompts.

### Performance

- **Live job database writes are bounded.** Unchanged progress updates are
  coalesced to a five-second interval. Three consecutive job-sync database
  failures open a per-printer circuit breaker with increasing retry delays,
  preventing a database outage from becoming a write storm.
- **Theme switching no longer restyles the whole document.** The theme swap
  applied a transition to every element and pseudo-element including
  `box-shadow`; it is now limited to color properties on the standard timing
  scale. Toasts and the tab indicator were also moved onto GPU-composited
  properties and the shared motion tokens.

### Ops

- Node.js 24 is pinned for frontend development and release builds, matching
  CI and the production frontend image.
- Provider documentation, limitations, diagnostics, manual hardware checks,
  and the public roadmap now describe the 0.9.0 capability surface.

## 0.8.5

### Security

- **Login and refresh are now rate-limited** (10 requests/minute per IP,
  separately for each endpoint), reusing the same limiter the public share
  API already had.
- **Backup and restore are now audit-logged** (`backup.create`,
  `restore.start`, `restore.complete`, `restore.failed`), closing the one gap
  in audit coverage — everything else already flowed through the ORM's
  change-tracking hook.
- **Reverse-proxy IP handling documented.** If `api` sits behind a reverse
  proxy, set the new `FORWARDED_ALLOW_IPS` compose variable to the proxy's
  address so rate limiting and audit logs see the real client IP instead of
  the proxy's. See `docs/known-limitations.md`.
- **Audit-log diffs no longer leak secrets.** The change-tracking hook wrote
  unredacted before/after values for every changed column, so printer API
  keys, S3/Spoolman/MakerWorld credentials, the auto-generated JWT secret, and
  password/token hashes were readable via `GET /admin/audit`. Redacted by
  field name going forward; a migration scrubs previously-captured rows.

### Fixed

- **S3/R2 backends could fail to boot on first run.** `_ensure_bucket`'s
  missing-bucket check compared against a response field
  (`Error.StatusCode`) that a `ClientError` never sets, so the auto-create
  path never ran on a real S3-compatible store — startup
  failed instead of creating the bucket. Found by adding integration tests
  against a real SeaweedFS instance.
- **A rejected send-to-printer could leave a job stuck "uploading" forever.**
  The print job was marked `UPLOADING` before checking the printer's provider
  supported the upload; a 409 on an unsupported provider left it orphaned in
  that state. The check now runs before the job is created.
- **"Send to printer" could keep a deleted revision selected** in the picker
  after it was trashed elsewhere; it now falls back to the current
  recommended revision. Failed sends now show which printer failed and why,
  instead of only a success count.
- **The trash/notification cleanup loop skipped its first run for up to an
  hour** on every boot (it slept before its first tick), so short-lived
  containers could go a whole redeploy cycle without expiring trash or
  pruning old notification deliveries.

### Performance

- **New model versioning is a single `SELECT MAX()`** instead of loading
  every file row for the model.
- **The live-print DB sync skips its lookup query on repeat ticks** — the
  active job is now cached per printer and re-queried only when the tracked
  file changes or the print finishes, instead of running a filtered query on
  every status update (several per second per printer).
- **Collection and model-detail permission checks are batched**, replacing
  a per-row lookup with one query for the whole page — most noticeable in
  the sidebar on installs with many collections.
- **Filament/printer profile usage counts scan thinner rows**, selecting only
  the matched columns instead of hydrating full metadata records for every
  live file.

### Ops

- CI now runs `bandit` and `pip-audit` on every PR, and a migration-upgrade
  job that seeds a database from the oldest supported release and replays
  every migration to head. Release tags are validated as strict semver before
  publishing.

## 0.8.4

**Behavior changes on upgrade — read before installing.**

### Security

- **JWT secret can no longer boot with the shipped default.** The app now
  generates and persists a real secret on first boot; if a `VAULT_JWT_SECRET`
  was left at the placeholder value, existing sessions are invalidated once on
  the upgrade boot. Set your own with `openssl rand -hex 32` if you manage it
  explicitly.
- **SQLite foreign keys are now enforced.** The upgrade repairs any orphaned
  rows first (clears a dangling attribution, or drops a row whose required
  parent no longer exists) so enforcement doesn't turn a later delete into a
  crash.
- **Outbound fetches are pinned to the address the SSRF guard validated**,
  closing a DNS-rebind gap between validation and connection.

### Fixed

- **Printer history re-import could duplicate every past job.** Comparing
  imported filenames case-sensitively (and, in one path, against only the
  first character of the stored name) meant a printer that changed filename
  casing between polls — or any poll at all — could re-import its whole
  history. Comparison is now a real case-insensitive match on both sides.
- **Backup restore could race the background jobs.** Restoring while GC, an
  external library scan, or a live print sync were in flight could leave the
  database mid-swap under them. Restore now waits briefly for in-flight
  ingestion to finish and refuses with a 409 if it doesn't; GC and printer sync
  skip their tick while a restore is in progress.

### Performance

- **Collection permission checks and model-list role resolution** now run as
  a single SQL query instead of a per-row Python scan.
- **Print-job ingestion is atomic** — a failed thumbnail no longer leaves a
  half-built model behind.
- **The printer WebSocket fan-out no longer blocks on a slow client.** One
  stalled browser tab used to stall the update for every other subscriber to
  that printer; sends now run concurrently with a timeout, and a slow or dead
  socket is dropped instead of blocking the rest.
- **The dashboard's storage-usage figure is cached for 60 seconds** instead of
  walking the filesystem on every load.
- **Print statistics no longer re-hydrate every completed job on every
  dashboard load.** Cost and effective filament grams are now resolved once,
  when a print completes, and summed directly.
  **Behavior change:** a print's cost is frozen at completion time — editing a
  filament profile's price afterwards no longer revises the cost of prints
  that already finished.

## 0.8.3

**Upgrade immediately if you use Documents.**

### Fixed

- **Hourly cleanup could delete document files.** The background job that
  removes unreferenced files only recognised model files as "in use", so
  uploaded documents (PDFs and other binaries) were treated as leftovers and
  deleted. Only local storage was affected; S3/R2 installs were not. Documents
  deleted by an earlier version cannot be recovered by upgrading — restore them
  from a backup taken before the loss, if you have one.
- **Backups omitted document files.** For the same reason, document blobs were
  never written into the backup archive, so restoring a backup silently lost
  them. New backups include them.
- **S3/R2 existence checks hid errors.** A credentials or permissions failure
  was reported as "this file does not exist" instead of raising. Combined with
  the cleanup job, a transient auth error could have been read as "every file
  is unreferenced".

## 0.8.2

### Added

- **Grid drag-to-move.** Drag a model card onto a folder in the grid view to
  move it there.
- **Trademark policy.** Added `TRADEMARKS.md` to protect the PrintStash name
  and branding; the project stays licensed under AGPLv3.

### Fixed

- **Remember-me login.** Fixed the remember-me checkbox not persisting the
  session correctly, and shortened the token lifetime for accounts that don't
  opt in.
- **Query client.** Dropped a duplicate collections invalidation that could
  cause extra refetches.
- **Docker Compose (light).** Repaired `docker-compose.light.yml`.

## 0.8.1

### Added

- **Live printer controls (Moonraker).** The printer Status tab now lets you set
  the hotend and bed target temperature, apply one-tap PLA/PETG/ABS preheat
  presets or Cooldown, Home all axes, and trigger an Emergency stop. Controls are
  gated behind a new `can_send_gcode` capability, so they're shown only for
  providers that accept G-code (hidden for Bambu LAN).

### Fixed

- **Mobile scrolling.** Pages use the dynamic viewport height (`dvh`) so they
  scroll fully under the mobile browser chrome; the model detail page scrolls
  when its right-hand panel overflows; and the vault, model, and document pages
  keep their last content clear of the fixed bottom navigation bar instead of
  hiding it behind the nav.
- **Thumbnails.** Brighter, higher-contrast mesh lighting on the dark theme.

## 0.8.0b1

### Fix

- Minor fix after the merge of 0.8.0 with 0.7.1b1 (@JrVolt)

## 0.8.0

### Added

- **Spoolman integration (optional, OFF by default).** Connect a self-hosted
  [Spoolman](https://github.com/Donkie/Spoolman) instance under
  Settings → Spoolman with a base URL and optional API key, behind a master
  switch. A Test connection action and a live status badge confirm reachability,
  and the connection is reported in `/health` (informational — a Spoolman outage
  never marks the service degraded or blocks a print).
- **Spool inventory display.** The Spoolman card lists spools with their
  remaining weight, pulled live from Spoolman (the source of truth).
- **Filament preset sync (Spoolman → PrintStash, one-way).** A "Sync from
  Spoolman" action on the Profiles page imports Spoolman filaments as
  `FilamentProfile` presets keyed by `spoolman_filament_id` (deriving `$/kg` from
  `price / weight`, plus material, brand, density, and diameter). Synced presets
  are **read-only** in PrintStash (edit them in Spoolman); the first sync adopts
  matching local presets by name+material instead of duplicating, and filaments
  removed in Spoolman are unlinked (reverted to editable local), never deleted.
  Sync also runs automatically when the integration is enabled. This keeps
  filament data in one source of truth instead of drifting across two apps.
- **Exact per-print cost & weight from the selected spool.** When a print used a
  synced spool, its cost comes from that filament's real Spoolman price and its
  grams use the spool's real density/diameter (`mm_to_grams` override) instead of
  the static per-material table — replacing fuzzy metadata matching for those
  prints.
- **Per-print spool selection.** Choose which spool a print consumes when
  sending a job to a printer (`send-to-printer`) or logging a print manually.
  The spool is persisted on the print record (`PrintJob.spool_id`/`spool_name`)
  and shown in the model's print history.
- **Consumption write-back.** On a Moonraker-measured print completion,
  PrintStash decrements the selected Spoolman spool by the measured
  `filament_used_g` (server-side via Spoolman's `/spool/{id}/use`), reusing the
  existing `print_results` + `mm_to_grams` pipeline. Once per job, after the job
  is committed, so it never blocks the print path. Bambu reports no live
  consumption, so its prints are skipped.
- **Double-count safety.** Before writing consumption back, PrintStash checks
  Spoolman's active spool at completion time; if Moonraker's own Spoolman
  integration is already decrementing it, PrintStash skips its own write so a
  print is never counted twice — even if you never opened the settings card.
  The UI also warns when this is detected. An operator who has disabled
  Moonraker's hook can set a "write back anyway" override to make PrintStash
  own the consumption.
- **Collection documents & READMEs.** Attach documentation to any collection:
  write Markdown in an in-app editor (live preview, paste-or-drop image embeds)
  or upload PDFs and other files. New Markdown docs open straight in the editor
  and aren't created until you save. PDFs render inline in a themed pdf.js viewer
  (page navigation, zoom, fit-to-width) that matches the app instead of the
  browser's default chrome. Each collection can also carry a README shown at the
  top of its page. Access follows the collection's role (view / edit / admin).

### Changed

- **Mobile UI refresh.** Rebuilt the bottom navigation as a five-slot
  Material-style bar (four destination tabs plus an always-present "More"
  sheet) instead of cramming up to seven items across the width — readable
  labels, a clear active indicator, and the account actions (username +
  Log out) moved into the More sheet.
- **Search on mobile.** The top-bar search is now available on small screens;
  the redundant user-avatar menu is hidden there since navigation and account
  actions live in the bottom nav.
- **Library header on mobile.** The "All Models" header stacks its title and
  actions on narrow screens (so the heading no longer wraps), with tighter
  padding and smaller folder cards.

### Fixed

- Dark-mode Catalog stat cards no longer show bright/stray dividers — the
  Collections/Tags summary now uses theme-aware hairline separators.
- The internal `__external__` sentinel model (placeholder for external print
  jobs) no longer leaks into the "All Models" grid — the library browse now
  excludes it, matching the header count that already did.
- Batch tag/move no longer creates a tag or destination collection as a side
  effect when every selected model fails the permission check; taxonomy is only
  created once at least one model qualifies. Batch permission checks were also
  collapsed from a per-model grants query into a single pass.
- Upload drag-and-drop is steadier: the drop highlight no longer flickers when
  the cursor crosses items inside the dropzone, the copy cursor shows while
  dragging, and a folder that fails to read now surfaces an error instead of
  silently doing nothing.
- Spoolman **Test connection** now probes the values typed into the form, so you
  can verify a connection before saving — it no longer tests only the last-saved
  config. **Save** and **Test** now show clear success/error feedback (a "Saved."
  / "Connected — Spoolman vX" line and an immediate status-badge update) instead
  of appearing to do nothing, and a failed connection names the error instead of
  showing a bare "transport error:".
- The PrintStash logo and the document **Back** link now return to the Documents
  tab when that's where you were, rather than always resetting to Models.

### Internal

- New `app.modules.printing.spoolman` (`SpoolmanClient` over the shared httpx pool, plus
  a blocking `use_spool_weight_sync` for the worker-thread finish tick),
  `app.api.v1.spoolman` router (superuser, secret-masked config), a
  `record_spool_usage` helper in `print_results`, a `_spoolman_probe` health
  component, and the `spoolman_*` switches on `SystemConfig` with an Alembic
  migration. Covered by client/helper/API unit tests and a frontend API-contract
  test; e2e mock routes added for the Spoolman endpoints.
- Consumption write-back gained a write-time double-count guard: a blocking
  `active_spool_sync` probe in `app.modules.printing.spoolman` and a
  `spoolman_write_force` override on `SystemConfig` (third Alembic migration).
  `record_spool_usage` skips the decrement when Spoolman reports an active spool
  unless the override is set. Covered by unit tests.
- `app.modules.printing.filament_sync` (Spoolman→preset reconcile), `spoolman_filament_id`
  /`density_g_cm3`/`diameter_mm` on `FilamentProfile` and `spool_filament_id` on
  `PrintJob` (second Alembic migration), a `density` override on `mm_to_grams`,
  and `model_views.filament_cost_for_job` for spool-exact cost. Read-only
  enforcement on linked presets in the filaments API.
- Collection documents: `app.api.v1.documents` (CRUD, file upload, Markdown image
  embeds) with a `Document` model and a collection `readme` field across two
  Alembic migrations. Frontend adds `react-pdf`/`pdfjs-dist` (lazy-loaded, code
  split) for the inline PDF viewer; the nginx config now serves `.mjs` as
  `application/javascript` so the pdf.js module worker loads (browsers reject a
  module worker served as `application/octet-stream`). `POST /spoolman/test`
  gained optional `base_url`/`api_key` overrides so the UI can probe unsaved
  values. Covered by document/README and Spoolman API tests.

## 0.7.3

### Added

- **PrusaSlicer binary G-code (`.bgcode`) is now a first-class file type.** It
  was previously skipped on upload, URL/zip import, and shared-volume scans
  ("returns empty metadata gracefully", tracked as a 0.7.0 follow-up). The
  parser now reads bgcode's container blocks directly: slicer/printer/print
  metadata (slicer + version, printer model, nozzle/bed temps, layer height,
  infill, filament length/weight/cost, estimated time, material, …) and the
  largest embedded PNG/JPG thumbnail are extracted just like a text `.gcode`.
  Only the metadata and thumbnail blocks are read — they're stored uncompressed
  or zlib-deflated, so this needs **no new dependency**; the heatshrink-
  compressed G-code body is skipped, keeping the read cheap on large files.

### Changed

- **Binary G-code is metadata-only where it can't be more.** A `.bgcode` file's
  toolpath is heatshrink-compressed, and Moonraker/Klipper and Bambu LAN print
  plain-text G-code only — so for `.bgcode` files the in-browser toolpath
  preview shows a notice instead of an empty plot, "Open in slicer" is hidden,
  and send-to-printer is excluded (and rejected by the API with
  `binary_gcode_not_printable` as a backstop). Metadata and thumbnail still
  display, and the file downloads normally.

### Internal

- New stdlib-only `app.modules.media.bgcode` reader (container walk, deflate, INI
  metadata, thumbnail blocks) with safety caps for truncated/hostile files.
  Covered by synthetic-container unit tests plus a guarded real-fixture test,
  and the `.bgcode`-skipped assertions in the import and shared-volume suites
  were updated to expect ingestion.

## 0.7.2

### Changed

- **Database migrations now run automatically on startup.** The API image's
  entrypoint runs `alembic upgrade head` before the server launches, so migrations
  happen however the container is started (Compose, Portainer, Unraid, bare
  `docker run`) — editing or removing the Compose `command:` can no longer skip
  them (issue #29). A failed migration aborts startup _before_ the app serves a
  request. The previous explicit `docker compose run … alembic upgrade head` step
  is now optional.

### Fixed

- **Fresh installs and upgrades come up cleanly on SQLite _and_ PostgreSQL.** The
  migration runner now bootstraps a brand-new database directly from the models
  (then stamps it at head) instead of replaying the historical migration chain,
  whose SQLite-authored baseline failed outright on a fresh Postgres. Existing
  databases still upgrade normally. (#29)
- **A database started once without migrations is adopted safely.** If the schema
  was built by the app's own `create_all()` and never recorded a migration version
  (e.g. after the Compose migration step was removed), the runner now detects it,
  stamps it at head, and continues — no "table already exists" crash on the next
  upgrade, and no data is touched. A one-time manual repair is also documented. (#29)
- **Deleting a model keeps you in its folder.** It previously returned to the root
  "All Models" view; it now returns to the collection the model lived in. (#30)
- **The PrintStash logo returns you to the collection you were browsing** instead
  of always resetting to "All Models" — the last-viewed folder is remembered. (#30)

## 0.7.1b1 - Upload methods improvement & Docker Compose light

### Added

- **Drag file(s) or folder directly** in the viewport (or over a specific folder) to open a prefilled upload wizard (@JrVolt)
- **Added docker-compose.light.yml** since env only JWT secret and all the other service aren't used in basic config.
  so i made a light compose that requires no env with JWT in compose and removed optional services. (@JrVolt)

### Changed

- **Drag is now available in every tab** of the upload wizard (@JrVolt)

## 0.7.1

### Fixed

- **Further hardening against OOM during library scans.** The mesh-density caps
  added in 0.7.0 (#24) are the primary fix for scan OOMs; this adds a second,
  format-blind backstop for the cases the triangle estimate can't size up — e.g.
  a 3MF with no parseable mesh parts, where the estimate came up empty and the
  file was loaded anyway. A byte-size ceiling (`VAULT_MESH_MAX_LOAD_MB`, default
  200 MB) is now checked before any load, and the 3MF estimator falls back to the
  total uncompressed payload when it finds no mesh parts. Such files are indexed
  and skipped (3MF keeps its embedded preview) instead of risking a crash. If you
  hit a scan OOM on an older image, upgrading to 0.7.0+ is the actual fix. (#29)
- **RAM-aware mesh cap.** The thumbnail/geometry cap now scales with the memory
  the process actually has. PrintStash reads the cgroup limit (or host RAM) and
  derives a per-format triangle ceiling from `VAULT_MESH_MEMORY_BUDGET_FRACTION`
  (default 0.5), combined with the static cap — so a 4 GB container automatically
  skips meshes a 32 GB host renders, without per-host tuning. Measured cost is
  format-specific (3MF's XML loader is ~4.5× heavier per triangle than STL), and
  the cap accounts for that. (#29)
- **~50 % less thumbnail-render memory + no leak.** The software renderer now
  works in float32 instead of float64, roughly halving the peak RSS of the arrays
  that scale with triangle count (a 2.2 M-triangle model's render dropped from
  ~3.0 GB to ~1.6 GB) with no visible change to thumbnails. And every mesh's
  buffers are explicitly freed with the heap returned to the OS (`malloc_trim`)
  after each file, so a long scan's memory recedes between files instead of only
  climbing. (#29)
- **Face-chunked thumbnail rendering — peak memory is now O(chunk), not O(mesh).**
  The software rasteriser built every per-face array (screen-space triangles,
  smoothed corner normals, per-vertex colours, …) for the _whole_ mesh at once,
  so peak RAM scaled with total triangle count. It now processes faces in chunks
  of `VAULT_MESH_RENDER_FACE_CHUNK_SIZE` (default 200k), building and freeing each
  chunk's arrays before the next, so a million-triangle mesh no longer materialises
  several large arrays simultaneously. Thumbnails are visually identical. (#29)
- **Concurrency-aware render budget.** Bulk/folder uploads (#26) run in a
  background-task threadpool and could fire many simultaneous renders that
  collectively OOM the box. A new `VAULT_MAX_RENDER_JOBS` (default 1) caps how
  many mesh load+render jobs run at once via a semaphore, and the RAM-aware
  triangle cap now divides its budget by the same value so each concurrent job
  stays within its share. `VAULT_MESH_MEMORY_BUDGET_FRACTION` stays 0.5 by
  default, with 0.30–0.35 now documented as safer for production hosts. (#29)
- **Large 3MF files skip the costly XML parse.** A 3MF whose estimate exceeds the
  adaptive cap now uses its embedded slicer preview directly instead of handing
  the archive to the loader, whose XML parse is the dominant memory cost.
  Controlled by `VAULT_USE_EMBEDDED_3MF_PREVIEW_FOR_LARGE_FILES` (default on). (#29)
- **"All Models" now shows the real library total.** The count on the root
  "All Models" view only reflected models sitting loose at the root, so a library
  whose models all live in (folder-mirrored) collections showed `0`. It now shows
  the access-scoped library total. (#30)

## 0.7.0 - Notifications & event hooks

### Added

- **Outbound notifications on print and printer events.** PrintStash can now
  alert you when a print completes, fails, or is cancelled, and when a printer
  goes offline — no need to watch the dashboard. Cancellations are a separate
  event from failures, so you can mute self-cancellations without silencing real
  failures.
- **Four delivery targets.** Generic JSON webhooks, Discord, Telegram, and ntfy.
  Configure channels under **Settings → Notifications** (administrators only).
- **Per-event and per-printer toggles.** Each channel subscribes to the events
  you choose and, optionally, only specific printers.
- **Richer, linked notifications.** Messages now lead with an event glyph and
  carry a "View model" link straight to the model's source page (Printables,
  MakerWorld, …) where one is known: Discord makes the embed title clickable
  (with a footer), Telegram adds an inline link, and ntfy gets a tap target plus
  a "View model" action button. Only safe `http(s)` links are ever rendered.
- **Reliable delivery.** Events are enqueued atomically with the state change
  that produced them (so none are lost) and delivered by a background dispatcher
  with automatic retry and exponential backoff. Each channel shows its last
  delivery status, and a recent-deliveries log records outcomes. A **Test**
  button sends a sample notification to verify a channel end to end. The whole
  feature is off until you enable it with a master switch.
- **Much better mesh thumbnails.** The STL/3MF/OBJ thumbnail renderer now uses
  crease-aware smooth (Gouraud) shading instead of flat per-facet shading, with
  retuned lighting and a subtle specular highlight. Organic models render as
  smooth surfaces like the interactive 3D viewer instead of a faceted, washed-out
  blob, while mechanical parts keep their crisp flat faces and sharp edges. The
  camera is also fixed: models are framed in a Z-up 3/4 "hero" view (the way the
  viewer shows them) instead of staring straight down the Z axis, which showed
  the top of upright models rather than their front.

### Fixed

- **Filament length no longer corrupted on OrcaSlicer files.** Real OrcaSlicer
  output embeds a `;Filament used:4.20m` comment in its start G-code, which was
  mistaken for Cura's metres figure and multiplied the true millimetre length by
  1000 (e.g. a benchy reported ~4,200,000 mm of filament). The metres conversion
  now only applies when no explicit `[mm]` length is present.
- **Bed temperature now detected on OrcaSlicer / BambuStudio.** These slicers
  name the heated bed `hot_plate_temp`, which the parser previously ignored.
- **Infill percentage now detected on PrusaSlicer.** It writes `fill_density`
  (underscore), which the older space-separated pattern missed.
- **Telegram notifications no longer fail on ordinary filenames.** The Telegram
  renderer now uses `parse_mode=HTML` with every interpolated value escaped,
  instead of legacy Markdown. A common name like `benchy_v2.gcode` (a single
  `_`) previously made the message unparseable and Telegram rejected it with
  HTTP 400; arbitrary printer/model/file names are now always safe.
- **ntfy notifications no longer fail on Unicode titles.** Notification titles
  carry an em-dash (`—`) and printer names can contain any Unicode, which broke
  _every_ ntfy send because HTTP headers must be latin-1. Non-latin-1 header
  values are now RFC 2047-encoded (and decoded by ntfy for display).
- **Library scans no longer get OOM-killed by a dense mesh ([#24]).** A
  high-polygon model (a gyroid/lattice "infill core" 3MF or STL — tens of
  millions of triangles from a small file) made `trimesh.load` + the thumbnail
  rasteriser allocate **~700 MB of RAM per million triangles**, peaking at
  multiple GB _inside the load itself_. On a NAS scan that quietly drove the
  process to ~7 GB RSS and the kernel OOM-killed it; Docker misreported the death
  as a clean exit and restarted it, so it looped. The mesh's triangle count is
  now estimated **before** loading (exact for binary STL, from the uncompressed
  mesh XML for 3MF); anything over `mesh_max_render_triangles` (2,000,000 by
  default, env `VAULT_MESH_MAX_RENDER_TRIANGLES`) skips the load entirely. The
  file is still indexed, and a 3MF still shows its embedded slicer preview.
  Measured effect on a 5.2 M-triangle mesh: peak RSS drops from ~5.9 GB to
  ~45 MB. Mesh loading also now runs with `process=False` to trim memory further.
- **Dense-mesh OOM guard closed in three more spots ([#24]).** Hardening the
  pre-load triangle estimate after the initial fix:
  - **Binary STL with trailing bytes** (some exporters append metadata) failed
    the exact `84 + 50·N` size check and fell back to the _ASCII_ density of
    ~250 B/triangle — a 5x underestimate for a binary file that could let an
    over-cap mesh slip through to the very OOM load the cap exists to stop. The
    estimator now distinguishes ASCII from binary STL and uses the binary
    body size (50 B/facet) as a safe upper bound.
  - **PLY meshes** (scans, point-cloud exports) were not estimated at all and so
    relied on the post-load backstop, i.e. they still loaded fully first. The
    face count is now read straight from the PLY header (which is ASCII even for
    binary bodies), so over-cap PLY files are skipped before loading too.
  - **"Download as STL"** ran an unbounded `trimesh.load` to convert a 3MF/OBJ,
    so a single click on a monster mesh could OOM the process and take every
    request down with it. The same cap now applies; an over-cap conversion
    returns a clean error instead of crashing the server. (Raw STL downloads are
    streamed byte-for-byte and never affected.)
- **An interrupted library scan no longer crash-loops the container ([#24]).**
  A scan stranded RUNNING by a process restart was reset to ERROR but kept its
  old `last_scanned_at`, so the scheduler found it immediately due again and
  re-ran it on the very next tick — a tight restart loop whenever the scan was
  what killed the process. The reset now stamps `last_scanned_at`, so an
  interrupted scan waits for its next scheduled slot (a manual scan is always
  still available).
- **Dense OBJ meshes are now guarded before loading too ([#24]).** OBJ is a
  first-class mesh type but was the one format the pre-load estimator didn't
  size, so a dense OBJ bypassed `mesh_max_render_triangles` and hit the exact
  full-`trimesh.load` OOM the cap exists to prevent. The estimator now counts
  OBJ face directives (triangulating n-gons for a conservative upper bound)
  without building the mesh, so over-cap OBJ files are skipped like STL/PLY/3MF.
- **Serving an STL no longer reads the whole file into RAM ([#24]).** The
  raw-STL preview/download path slurped the entire blob into memory before
  responding, so a multi-GB STL ballooned RSS per request. It now streams off
  disk (`FileResponse`/chunked) like the regular download route; the cached
  3MF/OBJ→STL conversion is streamed too.
- **A scan that hits an unexpected error can no longer strand a library
  `RUNNING` ([#24]).** Only the per-file loop was guarded, so a failure in the
  folder walk (a NAS mount dropping mid-scan), the deletion pass, or the final
  commit escaped with the row still committed `RUNNING` — and the scheduler
  permanently skips `RUNNING` libraries, so every future scheduled scan was
  silently dead until a restart. The whole scan now lands in a terminal state
  (`ERROR`, with `last_scanned_at` stamped) on any unexpected failure.
- **Scans with per-file failures now report `partial`, not `ok` ([#24]).** A
  scan where some files failed to index still showed a green `ok` status,
  hiding a persistent error behind the `errors` array. Such scans now finish
  with a new `partial` status (terminal, like `ok`); a clean run stays `ok`.
- **Unchanged NAS files no longer re-hash on mtime jitter ([#24]).** The
  "unchanged" skip tolerance was `1e-6` s — effectively exact-match — so any
  sub-second/FAT-granularity mtime drift forced a full sha256 re-hash of the
  file over the network on every scan. The tolerance is now 2 s (the FAT
  worst case); a genuine edit is still caught by the content-hash compare.
- **"Open in slicer" now works on self-hosted instances ([#27]).** The download
  URL handed to the slicer required a logged-in bearer token, but a slicer is a
  separate process with no login session — so it fetched the URL unauthenticated,
  got a 401, and showed a "load cancelled" error (or silently no-op'd if already
  running). The button now mints a short-lived, file-scoped download token and
  embeds it in a URL that _ends_ in the original filename
  (`…/slicer/<token>/part.3mf`), so OrcaSlicer/Bambu Studio can fetch the file
  _and_ detect its format. (Slicers take the URL tail as the download name, so a
  trailing `?token=…` query made them save e.g. `part.3mf?token=…` and never
  open it — the token has to come before the filename.)
  Each slicer is also gated by file type: Bambu Studio only opens 3MF via URL
  (other formats error with "unknown format"), matching what Manyfold ships,
  while OrcaSlicer handles STL/3MF/OBJ/STEP/G-code. The macOS `bambustudioopen://`
  scheme handling from the previous release is retained.
- **Zip imports now preserve the archive's folder structure.** Importing a zip
  with sub-folders flattened every entry onto a single auto-collection named
  after the archive, losing the layout the author organised the pack with. Each
  entry now keeps its archive-relative path: a file inside `Terrain/` becomes a
  model in a `Terrain` sub-collection nested under the archive's collection,
  while files at the archive root stay on the collection itself. Path entries
  are still validated against traversal (`..`, absolute, drive-letter) before
  extraction.
- **3D viewer no longer lays models on their side.** STL and other print meshes
  are authored Z-up, but the interactive viewer dropped them into its Y-up scene
  unrotated — so a model rested on its back and the floor grid sliced through its
  middle. Meshes are now stood upright before measuring (object `+Z` → screen-up,
  matching the thumbnail renderer), so they sit on the grid the right way up.

[#24]: https://github.com/xiao-villamor/PrintStash/issues/24
[#27]: https://github.com/xiao-villamor/PrintStash/issues/27

### Internal

- Parser hardening is now driven by self-sourced fixtures trimmed from real
  public slicer output (OrcaSlicer 2.3.2, PrusaSlicer 2.6.1), with regression
  tests for each bug above. Binary `.bgcode` remains unparsed (returns empty
  metadata gracefully) and is tracked as a follow-up.
- New end-to-end test suite (`backend/tests/e2e/`) boots the real app against
  contract-enforcing fakes and covers auth, ingest, notification delivery, and
  sharing. Marked `e2e` and runnable in isolation with `pytest tests/e2e`.

## 0.6.7 - Collection & file-level import

### Added

- **Import a whole collection from a URL.** Pasting a Printables or MakerWorld
  _collection_ URL into Upload → From URL now fans the collection out into a new
  PrintStash collection (named after the source), importing every member model.
  Each model records its own member page as `source_url`, and a member that
  itself ships multiple files expands into multiple models. Multi-file members
  and per-member failures are handled independently, so one bad member never
  aborts the batch.
- **Auto or review.** A "Review collection items before importing" toggle lets
  you either import everything automatically or first pick which member models
  to keep (mirroring the existing ZIP entry-selection flow).
- **Per-file selection for multi-file model pages.** A Printables model page with
  several files (e.g. a model with 11 STLs) now lists those files from the source
  _without downloading_, so you can choose exactly which ones to import; only the
  selected files are fetched. Single-file pages still import directly.

### Notes

- Printables works fully anonymously. MakerWorld sits behind a Cloudflare
  challenge, so collection import there is best-effort and may require a browser
  cookie, matching the existing single-model MakerWorld behaviour. Tinkercad is
  intentionally out of scope (no clean download API).

## 0.6.6 - Operations hardening (R2)

### Added

- **Prometheus metrics at `/metrics`.** Request latency (by route template),
  terminal ingestion-job counts, and live printer status by provider are now
  exported in Prometheus text format for Grafana/Prometheus scraping. The
  endpoint is open by default on the trusted internal network; set
  `VAULT_METRICS_TOKEN` to require a static bearer token.
- **Richer `/api/v1/health` output.** The health probe now reports background
  ingestion-job counts and external-library scan status alongside the existing
  database, storage, backup, and printer-provider sections.
- **Unraid Community Applications support.** Added CA-ready repository metadata
  (`ca_profile.xml`, root `icon.svg`) and Docker templates under `templates/`
  (`printstash-api.xml`, `printstash-frontend.xml`) plus a step-by-step
  `unraid/README.md` for installing PrintStash on Unraid (create the
  `printstash` network, install the API then the frontend, finish in the setup
  wizard).

### Fixed

- **External library scans no longer get stranded by a restart.** If the backend
  was restarted mid-scan, the library stayed marked `running` forever and the
  scheduler skipped it indefinitely. Orphaned scans are now reset to `error` at
  startup so they are picked up again on the next scheduled tick.

## 0.6.5 - First-run polish

### Fixed

- **The UI is interactive immediately after first-run setup.** Completing the
  setup wizard logged you in by writing the token to local storage and firing an
  in-tab auth event, but the auth provider only subscribed to that event when a
  token already existed _at mount_ — which is never the case on a brand-new
  install. So the freshly created admin session wasn't observed: the app showed
  the vault but treated you as signed out, leaving Upload, New collection, and
  the admin/settings menu unresponsive until the JWT was picked up on the next
  full page load (a reload, or the ~2 minute window before the next probe). The
  provider now subscribes to auth changes unconditionally, so the setup login is
  reflected right away. Covered by a regression test.

### Changed

- **Faster first paint.** Route components are now code-split with lazy imports,
  so the initial load only ships the shell plus the landing route instead of
  every page up front.
- **React Query Devtools no longer ship in production.** They're lazily loaded
  and gated to dev builds, trimming the production bundle.

## 0.6.4 - Backup restore and download

### Added

- **Restore from the UI.** Settings -> Storage now lists available backups and
  lets an admin restore one with a destructive confirmation step.
- **Download backups to your computer.** Each listed backup has a Download
  action, and admins can also fetch an archive from
  `/api/v1/backups/{id}/download`.

## 0.6.3 - Reliability & correctness hardening

A maintenance release focused on edge-case correctness across importing,
printing, library browsing, and backups, plus a large expansion of the
automated test suite (backend 351 → 547 tests; frontend 85 → 93).

### Fixed

- **Bambu printers now report paused/finished state.** A Bambu printer that
  paused or finished a print showed as "Unknown" and its job never advanced to
  Paused/Completed, because Bambu's state words (`RUNNING`/`PAUSE`/`FINISH`)
  weren't translated into the vocabulary the rest of the app uses. Bambu status
  and job tracking now follow the full print lifecycle.
- **Reprinting the same file keeps your history.** Starting a second print of a
  file that was already printed once revived the first (completed) job instead
  of recording a new one, erasing the earlier print's outcome. Each run is now
  its own history entry.
- **Library and trash lists page reliably.** They could repeat or skip a model
  between pages when many shared the same timestamp (e.g. right after a bulk ZIP
  import). Ordering now has a stable tiebreaker.
- **Search is case-insensitive on PostgreSQL.** Model-name search matched case
  only on SQLite; it now behaves identically on PostgreSQL.
- **G-code metadata edge cases.** Fractional time estimates (`1.5h`) parse
  correctly (previously read as 5h); Cura filament length converts from metres
  even when the comment spacing differs; and a genuine `0` (0% infill, an
  unheated 0 °C bed) is shown and exported instead of being dropped as blank.
- **Imports.** Page URLs from look-alike domains (e.g. `evilmakerworld.com`) are
  no longer treated as MakerWorld; downloaded filenames containing a semicolon
  are preserved in full; and archive entries using Windows-style `..\..\`
  traversal are rejected.
- **Printer file timestamps** from Moonraker are stored as UTC rather than the
  server's local time.

### Hardening

- A malformed G-code with an unterminated embedded-thumbnail block no longer
  buffers the entire file into memory during import.
- A printer-side filename that resembles a Vault revision marker can no longer
  be matched ahead of the genuine trailing marker.

### Performance

- Listing cloud (S3/R2) backups no longer streams each full archive just to read
  its manifest — the manifest is now the first entry, so only a small header is
  read per backup.

### Internal

- Substantially expanded unit coverage: G-code parsing, import resolvers and the
  SSRF/zip-slip guards, cost & filament maths, collection-RBAC boundaries, the
  backup round-trip and archive layout, external-library scanner helpers,
  printer-file correlation, embedded-3MF thumbnails, and the frontend formatters.

## 0.6.2 - Shared volumes: scheduling + real-time watching

External Libraries grow up: the feature is now **Shared volumes** (a folder on
the server _or_ a NAS), with proper scheduling and optional real-time syncing.

### Highlights

- **Statistics dashboard.** A new admin-only Statistics page turns completed
  prints into trends — total cost, prints, filament used, average filament per
  print, and total print time — with a cost/filament/prints time series
  (area/line/bar), top collections, and most-used filaments, filtered by period
  (7/30/90 days, 1 year, all time). A configurable display **currency**
  (Settings → Design) is applied across all cost figures.
- **Cron-based scheduling.** Each volume's scan runs on a schedule you pick from
  a preset (hourly, every 6 hours, daily, weekly) or a custom cron expression —
  or set it to **Manual only**. This replaces the fixed "every N minutes" field;
  existing libraries are migrated to an equivalent cron schedule automatically.
- **Real-time watching.** Local folders are watched (via `watchfiles`) and
  reconcile within seconds of a change, so you no longer have to wait for the
  next scheduled scan. A burst of changes is debounced and then runs the same
  safe reconcile as a normal scan.
- **Network-aware fallback.** Filesystem events aren't delivered for network
  mounts (NFS/SMB/CIFS), so watching auto-detects the filesystem and falls back
  to scheduled scans on network folders. A per-volume control (Auto / On / Off)
  lets you override the detection. Each volume shows its detected filesystem and
  whether watching is active.

### Renamed

- The **Settings → NAS folders** tab is now **Shared volumes**, reflecting that
  it works for local server folders as well as NAS shares.

### Reliability

- **Fixed:** opening the Shared volumes settings tab returned a 500. The
  `watch_mode` column's migration default stored the lowercase enum value while
  SQLAlchemy reads enums by member name, so existing rows failed to load. The
  default is corrected and a follow-up migration repairs affected rows.

## 0.6.1 - About tab freshness

A small patch release.

### Highlights

- **Paste a model page to import.** Import from URL previously accepted only
  direct file/`.zip` links — pasting the Printables/MakerWorld/Thingiverse page
  you were looking at failed. The server now resolves the page to its
  downloadable asset (Printables, MakerWorld, and Thingiverse), keeping the
  original page as the model's source URL. MakerWorld/Thingiverse downloads that
  require a login accept an optional session cookie.

### Reliability

- **Fixed:** the Settings → About "Latest changes" card stayed on the previous
  release because its entry list was hand-maintained and easy to forget. A
  drift-guard test now fails whenever `changelog.ts` falls behind
  `package.json`, so the About tab can't ship stale.

### Performance

- **Fixed:** 3D model (STL) previews took ~20-30s to load on the first open.
  The `/files/{id}/stl` endpoint wrapped the rendered bytes in a
  `StreamingResponse(BytesIO(...))`, which Starlette iterates line-by-line —
  catastrophic for binary mesh data, where stray `0x0A` bytes split the body
  into tens of thousands of tiny ASGI chunks (~1s per MB). It now returns the
  body in a single `Response`, dropping an 11 MB preview from ~26s to ~0.02s.
  Affects both the model detail viewer and public share links.

## 0.6.0 - NAS External Libraries

Mirror a folder you already have — typically on a NAS — into PrintStash without
copying it. The folder stays the source of truth; PrintStash indexes files
where they live and stores only thumbnails and metadata.

### Highlights

- **External libraries (NAS folder mirroring).** Point PrintStash at a folder
  and it indexes every supported file in place (`File.is_external`), storing
  only the generated thumbnail + metadata. Opt-in and OFF by default
  (`SystemConfig.external_libraries_enabled`). Manage libraries in Settings
  (superuser only).
- **Two-way sync.** A scan reconciles the index with the folder — new files
  indexed, removed files trashed, edited files re-hashed and refreshed — while
  web uploads/revisions _write back_ into the folder so it stays complete.
  Revisions follow their model's library automatically; new uploads pick a
  destination in the upload modal.
- **Folder hierarchy → collections.** In MIRROR mode a file's subfolder chain
  becomes its collection path; SINGLE mode routes everything into one chosen
  collection.
- **Your bytes are never touched.** PrintStash only ever _adds_ files to the
  folder (collision-safe naming), never overwrites. Trash hard-delete and the
  orphan-blob GC skip external files entirely — removing a model or a library
  drops the index rows but leaves the originals on the NAS.
- **Unmount safety.** A scan aborts without deleting anything when the root is
  missing/unreadable, or empty while indexed files still exist — an unmounted
  share can never trigger mass deletion.
- **Periodic background scans.** Enabled libraries are rescanned on their
  configured interval; manual scan available via the API and UI.

### Reliability

- **Fixed:** the periodic scan scheduler crashed on a naive/aware datetime
  comparison (`last_scanned_at` reads back from the DB without tzinfo), which
  the scan loop swallowed — silently stopping scheduled scans after each
  library's first run. Normalised via `core.time.ensure_utc`.
- **Fixed:** the frontend e2e suite broke once the upload modal began probing
  `/api/v1/config` for the NAS feature flag — the mock API now serves the vault
  config (and `/libraries`), and a new e2e case covers the upload modal's NAS
  write-back destination selector.
- Real-use-case test suites for NAS mirroring (safety invariants, write-back,
  reconcile, scheduler, full API round trip) and for ingestion/revisions driven
  by real STL/3MF/g-code fixtures. Frontend unit tests pin the External
  Libraries API client and the `external_libraries_enabled` config flag.

## 0.5.0 - Import, CAD, Sharing & Measured Prints

A big release closing the ingest/discovery gap and deepening the
print-tracking loop that sets PrintStash apart.

### Highlights

- **Import from URL or ZIP.** Paste a direct file/`.zip` URL or upload a `.zip`
  and pick which files to import. Each 3D file becomes its own model, grouped
  under an auto-created collection named after the archive. Server-side fetches
  are SSRF-guarded (no private/loopback/metadata hosts) and archives are
  zip-slip / zip-bomb protected.
- **STEP / STP CAD files.** Ingested, tessellated (via `cascadio`/OpenCASCADE),
  previewed in the browser, and thumbnailed like any mesh.
- **Public share links.** Create expiring, read-only links to a single model.
  View-only by default (the viewer renders a tessellated mesh; original-file
  download is opt-in per link). Strictly isolated: an unauthenticated, GET-only
  router; tokens stored hashed; uniform 404 on bad/expired/revoked tokens; file
  access re-scoped to the shared model; per-IP rate limiting.
- **Measured filament + duration.** When a print finishes, real filament used
  and actual duration are captured from Moonraker and shown in print history,
  with real per-print cost (Bambu leaves filament null — no live data).
- **Auto known-good revisions.** A revision is promoted to _known-good_ after its
  first successful print (never overriding a manual failed/archived verdict).
  Toggle in Settings → Design.
- **Delete G-code revisions.** The Revisions tab gains a delete action per
  revision. Deletes are soft — the file follows the trash lifecycle and its blob
  is reclaimed by the GC — consistent with model deletion.
- **Print history without a registered printer.** Manual print records can now be
  logged against a free-text printer name ("Other (not listed)…") instead of
  requiring a preconfigured Moonraker/Bambu printer. `print_jobs.printer_id` is
  now nullable, backed by a new `printer_name` column.

## 0.4.0 - Vite + React Router Frontend

The frontend is rebuilt as a Vite single-page app on React Router, migrated off
Next.js. The app was already ~95% client-rendered behind auth, so server
rendering added complexity without benefit — and under multi-user RBAC it broke
outright, because server-side renders had no access to the browser-held token.

### Highlights

- Frontend migrated from Next.js to Vite + React Router (client SPA). All reads
  now fetch client-side with the stored token.
- Fixes the model detail page server error and the broken 3D preview / file
  downloads that appeared once assets required authentication.
- TanStack Query is the cache layer: shared `collections`/`tags` cache across the
  grid, detail, and upload views; revalidation on window focus (so another
  user's edits surface); and automatic refetch after any mutation.
- Production image now serves the static build via nginx, which proxies
  `/api/v1` and WebSockets to the API same-origin (replacing the Next rewrites).
- Tooling moved to Vite build, `tsc` typecheck, and a standard ESLint flat
  config.

## 0.3.0 - Multi-User & RBAC

PrintStash gains real multi-user support with per-collection access control.

### Highlights

- Collection-level role-based access control: each user can be granted `view`,
  `edit`, or `admin` on a collection, and the UI gates actions accordingly.
- Admin user management and access controls.
- Authenticated asset delivery: thumbnails, mesh/STL previews, and file
  downloads now require a signed-in user and carry the access token.
- Lossless WebP thumbnails.
- Settings UI refinements and collections sidebar (outliner) fixes.

### Upgrade Notes

Read [UPGRADE.md](./UPGRADE.md) before upgrading an existing install.

## 0.1.0 - Initial Self-Hosted Release

PrintStash 0.1 is the first tagged self-hosted release. It is focused on the
local-first library workflow: ingest STL/3MF/G-code, extract slicer metadata,
keep model revisions searchable, and integrate with Moonraker/Klipper printers.

### Highlights

- Docker Compose is the primary install path, with SQLite and local disk as the
  default storage stack.
- Alembic migrations provide a repeatable schema upgrade path.
- OrcaSlicer post-processing ingestion remains dependency-free and exits `0` on
  vault outages.
- G-code revisions support labels, outcome status, notes, recommended versions,
  and metadata comparison.
- Model detail includes split overview/files/revisions/history/settings views,
  mesh preview, and a client-side G-code toolpath viewer.
- Settings includes vault stats, storage usage, metadata/card display
  preferences, API-key management, backup creation, and trash restore/purge.
- Model print history supports manual entries and Moonraker history import for
  matching G-code filenames.
- Moonraker/Klipper is the primary supported printer provider.
- Bambu LAN is available as beta status/control support only. Upload, send, start,
  and file inventory parity are intentionally not part of 0.1.
- Postgres, S3/R2 storage, cloud backups, and audit logs are optional adapters for
  larger self-hosted installs.

### Validation

- Backend unit/API suite covers ingestion, auth, migrations, parser fixtures,
  thumbnails, storage/file serving, printer providers, print jobs, and API
  hardening.
- Frontend CI runs typecheck, lint, and production build.
- Additional parser fixtures cover OrcaSlicer, PrusaSlicer, Bambu Studio, Cura,
  and a common Klipper/Orca profile.

### Upgrade Notes

Read [UPGRADE.md](./UPGRADE.md) before upgrading an existing install.
