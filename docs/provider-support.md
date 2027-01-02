# Provider Support

Printer compatibility and storage compatibility use the same evidence rule:
automated protocol tests do not silently become a hardware or appliance
certification claim.

PrintStash is Moonraker/Klipper-first. Other printer providers can exist, but
they must make unsupported actions explicit in the API and UI.

## Which printers contribute to Statistics?

All ten integrations can record live readings and count prints they observe.
PrintStash can also recover results from some printers after a disconnection.
Choose the **Integration** in **Printers → Add printer** to match the API
available on your printer. Choosing a model image alone leaves the integration
unchanged.

| Integration | History available after a gap | Filament evidence |
| --- | --- | --- |
| Moonraker / Klipper and its presets | Job history when enabled | Reported extrusion in mm, including a reported zero |
| Bambu LAN | Live observation only | Slicer estimate for the selected plate of a sliced project |
| PrusaLink | Live observation only | Local file metadata or the printer's slicer estimate when available |
| OctoPrint | Last print of each local file | Local slicer data when available |
| Elegoo Centauri Carbon and Carbon 2 | Task history while idle | No measured grams from the task list |
| Flashforge | Live observation only | A positive single-nozzle job weight is an estimate on the 5M family and AD5X |
| Creality LAN | Print history while idle | Firmware-reported length in mm, with no assumed material or density |
| Duet 3 SBC | Live observation only | Requested extrusion and planned length cannot establish consumption |
| UltiMaker | Local print history with an explicit result | Lifetime print-core counters do not identify per-job usage |
| Raise3D | Live observation only | No measured filament in the monitored responses |

The [Statistics guide](statistics.md#printer-telemetry-history) explains the
charts. A print can count toward outcomes and time even if its filament or
cost is unknown. A slicer estimate pays for a
spool only on [Bambu Lab printers](#bambu-lab-printers), which measure nothing.

## Read-only LAN integrations

By default these connections monitor prints started at the printer or by another client.
Unless you [allow sending to the printer](#native-lan-queues), PrintStash omits them from queue destinations and sends no file uploads,
print commands, heater settings or motion commands. Configure the printer on
a trusted local network. Use an address reachable from the PrintStash server,
with no path, query or embedded credentials. Only a superuser can change the
connection. Leave the password or check code blank to keep the saved value
when changing an address. To switch Duet to an open connection, choose
**Remove saved password** and save the change.

After restoring a backup without its encryption key, you can still rename
the printer. A superuser must re-enter the Flashforge check code or Raise3D
API password in the printer's connection settings before it can reconnect.

| Integration | Supported setup | Example address | What to enable or enter |
| --- | --- | --- | --- |
| Flashforge | Adventurer 5M, 5M Pro, AD5X, Creator 5 and Creator 5 Pro | `http://printer.local:8898` | LAN mode, serial number and check code |
| Creality LAN | K1, K1 Max, K1C, K2, K2 Pro, K2 Plus, K3, Hi and Ender-3 V3 KE | `ws://printer.local:9999` | Stock firmware's local WebSocket |
| Duet 3 SBC | Duet Software Framework running on a single-board computer | `http://duet.local` | Optional DSF password. Standalone RepRapFirmware uses a different API. |
| UltiMaker | 3, 3 Extended and S5 | `http://printer.local` | Allow local reads of the v1 printer, print job and history endpoints |
| Raise3D | Pro2 with RaiseTouch | `http://printer.local:10800` | Enable the [developer API](https://support.raise3d.com/RaiseTouch/1-5-1-9-developer-17-1264.html) and set its API password |

PrintStash waits for a job result. Reaching 100%, losing a connection, returning
to idle or waiting for the operator to clear the build plate cannot establish
success or failure. A job that disappears remains in Jobs with the reason
the printer stopped reporting it. Statistics excludes that unresolved outcome.
If UltiMaker history later supplies the result, PrintStash updates the same
record using its job ID. This includes a print that was already running when
you added the printer. Other older jobs require a separate history import.

- **Flashforge** reports layers, progress, elapsed time and a countdown while
  printing. Creator 5 models can report four nozzle temperatures. A valid
  tool selection identifies the active nozzle. AD5X material slots share one
  nozzle. Negative chamber readings on Creator 5 are unavailable readings.
- **Creality LAN** sends files only to a K1, K1 Max or K1C that somebody
  [allowed](#native-lan-queues). To send files and control a K2, K2 Pro or K2 Plus,
  add it with the [Creality K2 family](#creality-k2-family) setup instead.
  Creality LAN keeps the last reported fields across partial updates and
  answers the printer's heartbeat, without which it can close the connection.
  At a new print, PrintStash can read one additional greeting to confirm
  counters omitted by the firmware. Print progress can fall after reaching
  100%. The printer's final state decides the outcome. Pausing, resuming and
  stopping each show a state of their own first, for up to 75 seconds on the
  recorded printers. A pause or resume counts as taken once that state shows. A
  cancel is confirmed when the printer has stopped.
  The [printer's own history](#printer-history) supplies the prints that
  PrintStash did not see. It does not tell a cancelled print from a failed one,
  so both are recorded as failed.
- **Duet 3 SBC** uses the active tool's heater and fan mappings, job byte
  counts and remaining time estimates. Simulations stay out of print totals.
  A print stays under way while the board cancels it or runs its closing macro,
  and for one more reading when it is idle but has not said how the print ended.
- **UltiMaker** preserves separate print-core readings. The first core
  supplies the main temperature. A cleanup screen can follow a cancellation.
  History distinguishes `Finished`, `Aborted` and `Failed` and keeps the
  reported elapsed time, which may include pauses. Explicit offsets are
  converted to UTC. PrintStash assumes UTC for legacy timestamps without an
  offset. Check the printer clock if your history appears shifted. A scan
  exceeding 5,000 records reports an incomplete history. A paused print says who
  paused it when the printer does: the print file, a person at its display, its flow
  sensor, the printer itself or an app. The printer does not say why it paused by
  itself. Not tried on a printer.
- **Raise3D** uses the left nozzle for the main reading and keeps the right
  nozzle separately when present. RaiseTouch reports progress as a percentage.
  The countdown uses estimated total seconds and elapsed seconds. An explicit
  stopped job counts as cancelled. The printer does not give the cause.

## Finding printers on the network

[Printer discovery](printer-discovery.md) looks for printers in four ways. Tests
run against emulators, and no detector has been checked against a physical
printer yet.

| Detector | Finds | Evidence it accepts | Networking |
| --- | --- | --- | --- |
| Bambu Lab announcements (beta) | Bambu Lab printers | The SSDP `NOTIFY` a printer repeats on UDP `2021` and `1990`, when its `Location` is the address that sent it | Host, `macvlan` or `ipvlan` |
| OctoPrint, Klipper and Prusa announcements | OctoPrint with its Discovery plugin, Moonraker with `[zeroconf]`, Prusa printers and PrusaLink on a Raspberry Pi | Answers to a multicast DNS question for `_octoprint._tcp`, `_moonraker._tcp` and `_prusalink._tcp` | Host, `macvlan` or `ipvlan` |
| Elegoo broadcast (beta) | Centauri Carbon and Carbon 2 | Answers to one broadcast on UDP `3000` and `52700` | Host, `macvlan` or `ipvlan` |
| Address search | Moonraker, OctoPrint, PrusaLink, UltiMaker, stock Creality, Centauri Carbon and Carbon 2 | A known answer to a read without credentials on TCP `80`, `5000`, `7125` and `9999`, and UDP `3000` and `52700` | Any |

Duet, Flashforge and Raise3D have no answer that identifies them without a login,
so add them by hand. An address search does not find PrusaLink on a Raspberry Pi
either, because its login prompt does not name the program. It is found by its
announcement, which it also makes under OctoPrint's service for older slicers.

A Prusa printer that announces itself and also answers an address search is offered
once, under the network name it has. Its password is asked only after you choose it.
A Prusa Connect server that you host yourself uses the same service, so PrintStash
recognises it and leaves it out.

A stock Creality printer that also runs Moonraker is offered
as Moonraker. A K2, K2 Pro or K2 Plus that also names its model on port `9999` is
offered with the [Creality K2 family](#creality-k2-family) setup.

## Native LAN queues

PrintStash only watches these printers until somebody allows it to send. Allow
it for a trusted printer on an isolated LAN. Anyone with print access to the
printer can then send sliced G-code and control the current print. None of this
has been tried on a printer, only on emulators.

| Integration | Queue delivery | Controls |
| --- | --- | --- |
| Flashforge Adventurer 5M and 5M Pro | Upload with automatic start disabled, then request the named file with leveling enabled. The start counts once the printer shows that file printing, within 15 seconds. | Pause, continue, cancel |
| Creality K1 family, stock LAN | HTTP upload on port 80, then look up the exact file and start over WebSocket on port 9999 | Pause, resume, stop |
| Duet 3 SBC in FFF mode | Upload to `0:/gcodes` through DSF, then start with M32. The start counts once the board answers that it selected that file. | M25, M24, M0. The board only cancels a paused print, so cancelling a running one pauses it first. |
| UltiMaker 3, 3 Extended and S5 | Submit the file and start together using paired Digest credentials. Use the queue or select **Start after upload**. Upload alone is rejected. | Pause, print, abort. Each is sent only in a state that allows it, because firmware 8.0 can stop with an error when a pause arrives while a print resumes. |
| Raise3D Pro2 with RaiseTouch | Upload to Local, then create the job if the printer is idle. While it shows a finished print it takes no new one: close that view at the printer. | Pause, resume, stop |

Other models of these brands stay read-only.

### Allow sending from the printer's settings

A superuser can do this for Creality, Flashforge, Duet and Raise3D.

1. Register the connection above. Check that the live reading matches the machine.
2. Open the printer's **Settings → Sending and control** and turn on
   **Allow PrintStash to send and control**. PrintStash asks the printer first
   and saves nothing if it does not answer. Creality and Flashforge also say
   which model they are, and a model outside the table is refused. Duet and
   Raise3D do not say it, so check the model yourself.
3. Queue a text G-code file sliced for that printer. Material station mapping,
   binary G-code, remote file management and console commands are not supported.
4. Watch the first print. If a start cannot be confirmed, check the device
   before resolving the uncertain job. After a managed print ends, remove
   the part and release the bed before the next queued print.

The permission belongs to the connection that was allowed. After a change of
address, serial number, password or check code, PrintStash stops sending until a
superuser allows it again. The same happens after restoring a backup on a server
that does not have the original encryption key.

Turning it off stops new starts, including one whose file is still uploading. It
does not stop a print in progress, and PrintStash can no longer pause or cancel
that print. Resolve outstanding jobs and holds first.

### Allow sending from the server

UltiMaker needs this route, because its pairing is saved on the server. It also
works for the other four, and the printer's settings then show that the server
enabled it. Here PrintStash does not check the model.

1. Set `VAULT_NATIVE_PRINTER_QUEUES` in the server environment or Compose
   `.env` file. Use a single JSON object with the integration name, printer
   ID from its page URL, and the exact saved address. Include only the
   printers you want to enable. Replace the sample credentials with the
   ID and key from an approved UltiMaker pairing. Keep this file private.

```dotenv
VAULT_NATIVE_PRINTER_QUEUES='{"ultimaker:10:http://um.local":"pairing-id:pairing-key","flashforge:7:http://forge.local:8898":"enabled","creality_lan:8:ws://k1.local:9999":"enabled","duet:9:http://duet.local":"enabled","raise3d:11:http://pro2.local:10800":"enabled"}'
```

2. Recreate the API and any workers with the same setting.

Remove an entry and recreate the services to disable it. A changed address
requires a new entry.

## What has been tried

"Emulator" means that automated tests pass against a program imitating the
printer. "User report" means that somebody told us it works. "Real printer" has
an entry in the [validation log](#hardware-validation-log). "No" means that
PrintStash does not offer the action.

<!-- evidence:start -->

| Printer or connection | Status | Send | Start | Pause | Resume | Cancel |
| --- | --- | --- | --- | --- | --- | --- |
| Moonraker / Klipper | Emulator | Emulator | Emulator | Emulator | Emulator | Emulator |
| Anycubic with Rinkhals | Emulator | Emulator | Emulator | Emulator | Emulator | Emulator |
| Bambu LAN | Emulator | Emulator | Emulator | Emulator | Emulator | Emulator |
| Creality K2 family | Emulator | Emulator | Emulator | Emulator | Emulator | Emulator |
| Elegoo Centauri Carbon | Emulator | Emulator | Emulator | Emulator | Emulator | Emulator |
| Elegoo Centauri Carbon 2 | Emulator | Emulator | Emulator | Emulator | Emulator | Emulator |
| Elegoo Neptune 4 family | Emulator | Emulator | Emulator | Emulator | Emulator | Emulator |
| OctoPrint | Emulator | Emulator | Emulator | Emulator | Emulator | Emulator |
| PrusaLink | Emulator | Emulator | Emulator | Emulator | Emulator | Emulator |
| QIDI | Emulator | Emulator | Emulator | Emulator | Emulator | Emulator |
| RatRig with RatOS | Emulator | Emulator | Emulator | Emulator | Emulator | Emulator |
| Snapmaker U1 | Emulator | Emulator | Emulator | Emulator | Emulator | Emulator |
| Sovol SV06 ACE family | Emulator | Emulator | Emulator | Emulator | Emulator | Emulator |
| Sovol SV08 family | Emulator | Emulator | Emulator | Emulator | Emulator | Emulator |
| Sovol Zero | Emulator | Emulator | Emulator | Emulator | Emulator | Emulator |
| Voron with Moonraker | Emulator | Emulator | Emulator | Emulator | Emulator | Emulator |
| Creality K1 | Emulator | Emulator | Emulator | Emulator | Emulator | Emulator |
| Creality K1 Max | Emulator | Emulator | Emulator | Emulator | Emulator | Emulator |
| Creality K1C | Emulator | Emulator | Emulator | Emulator | Emulator | Emulator |
| Creality K2 with Creality LAN | Emulator | No | No | No | No | No |
| Creality K2 Pro with Creality LAN | Emulator | No | No | No | No | No |
| Creality K2 Plus with Creality LAN | Emulator | No | No | No | No | No |
| Creality K3 | Emulator | No | No | No | No | No |
| Creality Hi | Emulator | No | No | No | No | No |
| Creality Ender-3 V3 KE | Emulator | No | No | No | No | No |
| Duet 3 SBC | Emulator | Emulator | Emulator | Emulator | Emulator | Emulator |
| Flashforge Adventurer 5M | Emulator | Emulator | Emulator | Emulator | Emulator | Emulator |
| Flashforge Adventurer 5M Pro | Emulator | Emulator | Emulator | Emulator | Emulator | Emulator |
| Flashforge AD5X | Emulator | No | No | No | No | No |
| Flashforge Creator 5 | Emulator | No | No | No | No | No |
| Flashforge Creator 5 Pro | Emulator | No | No | No | No | No |
| UltiMaker 3 | Emulator | Emulator | Emulator | Emulator | Emulator | Emulator |
| UltiMaker 3 Extended | Emulator | Emulator | Emulator | Emulator | Emulator | Emulator |
| UltiMaker S5 | Emulator | Emulator | Emulator | Emulator | Emulator | Emulator |
| Raise3D Pro2 | Emulator | Emulator | Emulator | Emulator | Emulator | Emulator |

<!-- evidence:end -->

A Flashforge printer can accept a start and not carry it out. If it does not show
the file printing in time, the outcome is uncertain: check the printer, then
resolve the job. The 15 seconds have not been measured on a printer. A model that
reports leveling as another state may need longer. The only
[recording](https://github.com/danm1989/spoolio-orcaslicer/issues/25#issuecomment-7911577626)
found of a Flashforge preparing a print, a Creator 5 Pro on firmware 2.0.0, shows
it as printing with the whole file name while it still heats.

On a stock Creality printer, PrintStash reads the file list (up to 16 MiB) before
the start. A busy printer, a missing file, a longer list or a printer that stops
answering is reported as such, and nothing is started. A list without the file is
asked again for up to 8 seconds, because a new upload can take a moment to appear.
When the printer reports a
connected CFS, PrintStash never starts a print through this connection, not even
one with a single filament: it cannot choose a CFS slot yet. The queued job waits
with that reason. Start it on the printer. None of this has been tried on a printer.

## Sliced G-code archives (since 0.16.0)

Files named `.gcode.3mf` can be stored as one Revision with several sliced plates.
Sending, queuing or batching requires a selected plate when more than one exists.
Bambu LAN receives the original archive over FTPS and starts the selected plate with
a project command. Other integrations that support upload receive the extracted G-code for that plate.
Slice for the target printer before sending. Ordinary unsliced `.3mf` projects remain source files.

Other users report that the H2 series, P2S and X2D receive files only on a card
or USB drive, because their FTPS server offers no other storage. Insert one
before sending. PrintStash has not tested this on those printers.

## Condition and diagnostics

The printer page of a Bambu printer shows the stage inside a print, why it is
paused, its active faults, its firmware, its Wi-Fi signal and whether Developer
Mode is on. A common fault has a short explanation. Any other shows the part it
is about and its code, with a link to Bambu Lab's page. A fact the printer does not report reads as
**Not reported**. This follows the messages others have documented and has not
been tried on a real Bambu printer.

On a model with two nozzles, **Temperatures** shows the reading and the target
of each, left and right, and which one is active when the printer reports it. A
missing reading shows **Unavailable**. The curve and the telemetry history follow
the active nozzle only. Other printers that report several tools, such as the
Snapmaker U1, show each of their nozzles in the same place.

Requests for upkeep, such as lubricating the lead screws or changing the air
filter, are listed under **Maintenance**, apart from the faults. They stay until
someone confirms them on the printer. PrintStash moves a message there only when
Bambu publishes its code with a text that asks for upkeep. Any other code
stays a fault. Neither has been tried on a printer.

The notice for a paused print names the cause the printer gives with its stage.
Without one, the notice carries the code of the active print error, and its
cause when Bambu publishes what the code means.

[Elegoo Centauri](#elegoo-centauri-carbon) printers show their steps, faults and
upkeep in the same places, and a paused UltiMaker says who paused it.

Some models, such as the A1, end a print without reporting that they unload the
filament. PrintStash then reads the end from two signs together: every layer is
printed and the printer reports the last step of the print. The
[photo of the finished print](cameras.md#photo-when-a-print-ends) is taken then.
This has not been tried on a printer.

For every integration, **Diagnostics** checks each part of the connection and says what to
do about a failure. An administrator of the printer can also:

- **Create a report** to send when asking for help. It holds the checks, the
  status and the latest messages. It leaves out the printer's name, serial
  number, address, access code and file names.
- **Show the latest messages**, with the same things left out. PrintStash keeps the last
  100 in memory and forgets them when it restarts. Integrations that PrintStash
  asks for their status show those answers instead.

## Material and tool state

Every provider supports operator-managed tools and material feeds in PrintStash.
Printer groups remain stable routing/location labels and are never treated as
loaded-filament state. Unknown material state remains schedulable for backward
compatibility; a proven material or nozzle mismatch requires confirmation for a
direct/manual print and is excluded from safe automatic routing. Color is shown
as an advisory only.

The queue also reads the printer model a G-code was sliced for. When another of
your printers has that model, automatic routing leaves this printer out and the
job waits for the right one. To print it here anyway, choose the printer, allow
the mismatch and confirm the model PrintStash names. A model none of your
printers has never blocks a print. The check needs the **Printer model** set on
your printers. A start from a printer's **Files** list checks it only for sliced
Bambu `.3mf` files, and refuses them.

- Bambu LAN reports AMS trays, empty trays, the external spool feed, colors, and
  the installed nozzle when firmware includes it. Incremental MQTT reports are
  merged with the last full state. AMS units are named A to D and their trays A1
  to D4, as on the printer. A single-spool AMS HT is named HT-A onwards. A unit
  that numbers itself outside those ranges, such as the AMS lite of an A2L, is
  named by its model and its slots count from 1. Two such units of one model are
  numbered apart, and an unknown model keeps the printer's number.
  Lists that know only the feed, such as spool reservations, show that number too. The
  printer page shows the humidity, temperature and remaining drying time each
  unit reports. Units without a percentage show the printer's own grade, from 1
  (humid) to 5 (dry). Firmware that reports individually addressed external inputs can show feeds 254 and 255 separately. These readouts do not assign a feed to a nozzle or change print commands. Provider state becomes stale while offline.
- Moonraker can report an active Spoolman number. A macro or operator can set
  it. Moonraker and PrintStash may use different Spoolman servers, both with
  a spool numbered `#7`. Check the physical label before you choose a spool.
  The dated Moonraker reference stays unverified and can appear alongside a
  manual feed. It supplies no material, color or automatic spool selection.
  The material-state API exposes this number as `external_spool_id` and
  reports the physical state as `unknown`, including for older observations.
- Moonraker on a QIDI printer reports the slots of up to four QIDI Boxes. A slot
  reads as loaded or empty when the Box and its filament switch agree, and as
  unknown when they differ or the Box is offline. A loaded slot shows the
  material, brand and color saved on the printer. Older firmware saves numbers,
  which PrintStash looks up in the printer's own filament list
  (`officiall_filas_list.cfg`); without that list they stay unknown. The external
  spool appears with what was entered on the printer and an unknown state. When
  FilaMan records a spool number for a slot of the first Box in `save_variables`
  (`spool_slot0` to `spool_slot3`), the **Materials** tab shows that number as an
  unverified reference: FilaMan may use a different inventory. The API reports it
  as `external_spool_id`.
- A QIDI Q2 lists its Boxes in another way, and its slots appear like those above.
  Loaded and empty come from the filament switch of each slot alone. Material,
  brand and color come from the Box, or from the saved numbers when the Box has
  none. PrintStash shows no external spool and no FilaMan number for a Q2. While
  the Box is off or starting, its last slots stay marked as stale. If one of
  several Boxes is missing, every slot reads as unknown, because the printer
  doesn't say which one. The published readings are from one Q2 with one Box.
  Several Boxes, and other models that report this way, are unproven.
- Moonraker on a printer with Happy Hare reports each gate, with its material,
  brand and color. An Anycubic ACE under Rinkhals publishes the same report and
  appears the same way, as a **Multi-material unit**. A gate reads as unknown
  when Happy Hare doesn't know its state. The report doesn't say whether a sensor
  or a person set it. The spool number appears, unverified, only when Happy Hare
  uses Spoolman.
- Moonraker on a Snapmaker U1 reports the spool of each toolhead, with its
  material, brand and color. A toolhead that no sensor confirms and that has no
  official tag shows **No sensor reading**.
- Moonraker on a Creality K2 with a CFS reports the slots of each connected
  unit as **CFS 1** to **CFS 4**, slots A to D. A slot reads as loaded when
  the CFS reports an RFID tag or an untagged spool. It then shows the material
  and color the printer gives for it. Any other slot reads as unknown, even
  when it is empty: the printer can keep showing the last material after a
  spool is removed, and some firmware reports an untagged spool like an empty
  slot. After a restart the slots appear once the CFS connects, which can take
  about 30 seconds. CFS material plays no part in compatibility checks, routing
  or spool selection, and a slot is not mapped to a slicer tool. PrintStash
  cannot tell a CFS which slot feeds which filament, so it does not start a file
  that uses several filaments, or whose filaments it cannot read, on a printer
  with a CFS. Start that file at the printer. The check needs a current CFS
  report. Until the CFS connects after a restart, PrintStash cannot see it and
  can start such a file. PrintStash does not keep the CFS serial number or RFID
  data, and does not show the external spool holder. This reader and the refusal
  follow a K2 capture and have not yet been tried on a live printer.
- A Creality printer with stock firmware, on port 9999, reports the slots of its
  CFS as **CFS 1** to **CFS 4**, slots A to D, with material, brand and color. The
  external spool appears when the printer names its material. A slot is loaded
  when the printer says it holds a spool, read by its tag or not, and empty when
  it says so. The printer describes the CFS only when asked. PrintStash asks on
  the connection it already holds, once a minute and soon after the printer
  mentions a change. Without an answer the last slots stay marked as stale. A
  printer that doesn't mention a CFS is never asked, and a CFS Mini or a spool
  rack is not shown. PrintStash does not keep the serial numbers. Creality
  publishes no meaning for the slot states: loaded and empty follow its slicer
  source and public recordings. Starts with a CFS stay
  refused. Not tried on a printer.
- An Elegoo Centauri Carbon or Carbon 2 with a Canvas reports each slot, with its
  material, brand and color, as **Canvas 1**. A slot is loaded or empty when the
  printer says so. It doesn't say whether a sensor saw the filament. A slot nobody
  set up shows no material. PrintStash asks on the connection it already holds, at
  most once a minute. A Carbon is asked only after its own status says that a
  Canvas is connected, and a Carbon 2 also reports each change by itself. An answer
  PrintStash cannot read leaves the last slots marked as stale. Not tried on a
  printer.
- Moonraker on any other Klipper printer shows the lanes that AFC or a community
  firmware writes to Moonraker's `lane_data`, as **Filament lanes**. The list
  records what was entered, not what a sensor sees, so every lane reads as
  unknown beside its material, brand, color and spool number. AFC lists a lane
  once for each virtual tool; lanes with the same spool number appear once.
  PrintStash reads the list when it connects and after a lane changes, and at
  most once a minute during a print. While the list is empty it asks less and
  less often during a print, down to once an hour. It shows no new lanes when
  two programs write different data for the same lane.
- Flashforge AD5X, Creator 5 and Creator 5 Pro report the slots of their
  **Material station**, with the material and color entered at the printer or in
  the slicer. A slot is loaded or empty when the printer says so, and unknown
  when it says nothing. The answer doesn't say whether a sensor saw the
  filament. The slot the printer names as current reads **In use**. A printer
  that reports no connected station, such as an Adventurer 5M, shows no slots.
  The slots play no part in compatibility checks, routing or spool selection.
  An answer PrintStash cannot read leaves the last slots marked as stale.
  Field meanings come from
  [Flashforge's slicer source](https://github.com/FlashForge/Orca-Flashforge/blob/c45cc8216c184574c36873314ae7caea67c7a1ad/src/slic3r/GUI/FlashForge/FlashNetwork.h#L397-L418)
  and the [published recordings](#flashforge). This reader has not been tried on
  a printer.
- The slots of a QIDI Box, a CFS, a Canvas, a Happy Hare or ACE unit, a Snapmaker
  U1 and written lanes play no part in compatibility checks, routing or spool selection, and
  aren't mapped to a slicer tool. A report PrintStash cannot read leaves the
  last slots marked as stale. PrintStash reads up to 64 slots and changes
  nothing on the printer. These readers follow the published interfaces and
  have not been tried on a printer.
- PrusaLink and OctoPrint feeds are manual in this release, and so are those of a
  Centauri Carbon without a Canvas.

When you send a file from the Library, PrintStash looks for a ready
printer first, then one that is printing or paused. It skips printers in
maintenance, printers waiting for a part to be removed and printers that
are offline or blocked from taking work. If the fleet summary cannot
confirm a destination, choose one yourself. You can still select a printer
to upload a file without starting a print. A new reading never replaces a
choice you made.

**Prepare print** lists the filaments the print needs beside the slots of the
chosen printer. A sliced 3MF gives the material, color and estimated weight for
the selected plate. Any other G-code gives the materials and colors listed in
the file, and the weight when it lists a single filament. A file that doesn't
mark which filaments it uses lists every filament set up in the slicer.

| Message | What the printer reports |
| --- | --- |
| No message | A slot holds the material, or the printer reports no slots. |
| Different color | A slot holds the material, but every report of it names another color. |
| Not found | At least one slot names its material and none matches, or every slot is empty. |
| Not confirmed | No slot names its material, or the report is out of date. |

Only manual feeds and Bambu feeds count here. The slots of any other material
station, such as a CFS or a QIDI Box, are shown but prove nothing: with those
alone the material reads as not confirmed, whatever the station names.

The list follows the printer while the dialog is open. It is a reading aid: it
doesn't choose a slot, change the print or stop it. The compatibility check
described above still asks for confirmation on its own terms. A Bambu plate
with a feed choice shows its filaments there instead.

Provider synchronization can be disabled per printer. A current Bambu feed
or tool takes precedence over a manual entry with the same key. Saving
another feed preserves that manual entry, its assigned tool and its
observation time. The manual entry becomes visible again if the printer
report goes stale.

API clients that use `PUT /api/v1/printers/{printer_id}/material-state/manual`
still replace the full manual state by default. For a partial edit send
`mode: "merge"` and set `expected_updated_at` to the `updated_at` from the
last read or successful save.
Include only the tools and feeds to update. To remove a manual feed, include
its key in `removed_slot_keys`. To change only the diameter of `tool0`, send
its key and `nozzle_diameter_mm` without a label. This keeps the saved label
even if a current printer observation hides it. Use an explicit `null` to
clear the diameter. After a conflict, read the current feeds and review the
changes before saving again.

For a fresh pick, send the spool's `selection_target` as
`spool_selection_target` on that feed along with its `spool_id`. PrintStash
checks the administrator's access and the connection before saving. Keep
the recorded name and number on an older feed until you check the physical
label. A saved number alone cannot confirm which inventory supplied it.

## Track spools locally

**Adding or importing the first local roll selects local inventory for
the installation.** Archiving every roll keeps the inventory and its history.
A saved Spoolman connection keeps its inventory even when you disable it.
You cannot switch sources here.

For USB scanning, see the [ESP32 NFC reader setup](../integrations/esp32-nfc/README.md).
It reads the same roll URL as a printed QR label.

As an administrator, open **Materials → Spool database** to browse the
bundled [SpoolmanDB](https://github.com/Donkie/SpoolmanDB) catalog. Search
for a brand, material, color or size, for example `Prusament Galaxy PLA`.
The search runs locally. Selecting a product fills in the new roll’s name,
material, manufacturer, primary color, starting weight, diameter, density
and tare when known. Check these values against your roll before saving.
Some catalog combinations may be unavailable from the manufacturer.
Browsing leaves your inventory unchanged. Saving creates one physical roll
with its own history. Later catalog updates leave existing rolls unchanged.

To register a roll from scratch, follow these steps.

1. As an administrator, open **Materials** and choose **Add spool**.
   Enter the roll's name, material and starting filament weight. For a
   partly used roll, enter the actual amount left as the remaining weight.
2. Enter the empty spool's weight as the tare if you know it. Save the roll.
3. After printing, choose **Weigh**. If the scale reads 825 g including
   the spool and the tare is 200 g, enter 825 g as the gross weight.
   PrintStash records 625 g of filament. Without a tare, enter the net
   filament weight directly.
4. Use **History** to check how the balance changed. To correct a mistake,
   record a new measurement or adjustment with a reason.

If you have filament profiles, choose one in **Add spool** to copy its
material, manufacturer and available physical properties. The rate per kg
sets the price for the starting weight. You can override that price.
Later profile edits leave the roll’s details unchanged.

In Materials, filter by material, manufacturer or storage location. Choose
**Group by** to total the matching rolls and grams in each group. Search
and stock filters also apply to these totals. An open inventory refreshes
when another administrator records a change or a print consumes stock.

Expand **Filament and purchase details** to record diameter, density, price,
purchase and opening dates, a lot number, notes or custom fields. Search for
a lot number or custom value to find its rolls. Enter both diameter and density
to see remaining meters alongside grams. Use the purchase price of the whole
roll in your installation’s currency. A completed print using that roll costs
the fraction of the price corresponding to the grams used. For example, 50 g
from a 1 kg roll bought for €20 costs €1.

### Record usage for several rolls

In the print queue, open **Review stock → Review accounting** for a print
awaiting a decision. For each active local roll, choose **Filament used (g)**
and enter its measured share, or record that the balance is already correct.
Enter only the amount still owed after any manual weighing. A combined printer
measurement cannot tell which roll supplied how much. **Save accounting**
applies all shares together. If a balance changed, recheck stock first.

### Report measured extrusion by tool

A companion with an administrator session and final extrusion counters can
settle a completed local print that used a per-tool plan with several rolls.
The companion must know which job and physical run its counters belong to.
Leave the print for review if that link is uncertain, a feed changed, or
the only numbers available are slicer estimates or a combined counter.

1. Read `GET /api/v1/spoolman/reservations/queue`. In `accounting`, find the
   matching job and printer. Check `can_account`, the production attempt and
   the local rolls. Use the revision for each roll from `local_rolls`.
2. POST to `/api/v1/spoolman/reservations/attempts/{attempt_id}/accounting`
   with the item's `etag` in the `If-Match` header. Send one measurement for
   every planned tool, including zero for an unused tool. For example, a
   1,200 mm run could have the following report.

```json
{
  "production_attempt_id": 42,
  "tools": [
    {"tool_index": 0, "spool_id": 7, "revision": 3, "length_mm": 500},
    {"tool_index": 1, "spool_id": 9, "revision": 1, "length_mm": 700}
  ]
}
```

PrintStash matches the sum to the run’s recorded length and checks the
tool assignments. It adds lengths for tools sharing a roll before converting
to milligrams with that roll’s diameter and density. A missing measurement,
changed balance since start, unknown dimensions on a used roll or insufficient
stock leaves the entire report unapplied. A successful report retires the
accounting item. After a lost response, read the queue and movement history
again. A repeated submission with the old tag returns HTTP 412.
Do not also send individual usage deductions for the same print.

### Reuse inventory fields

In **Materials → Manage → Custom fields**, save a name and a type before registering
any stock. For example, define **Drying cycles** as a number, then select it
under **Reuse field** when entering a roll. The value starts blank.
Removing a definition leaves saved values intact. Fields still used on a
record remain available as suggestions. To change a definition, remove it
and save the new type. This leaves earlier records in their original type.

In **Profiles → Filaments**, select a local profile and choose **Filament
properties**. Administrators can set diameter, density and custom fields.
Anyone signed in can read the profile. New rolls take their initial diameter
and density from the selected profile. Editing the profile later leaves saved
rolls unchanged. Edit Spoolman-managed profiles in Spoolman.

In **Materials**, edit a manufacturer or open **Filament and purchase details**
on a roll. Use **Add custom field** for a new name or **Reuse field** to select
a name and type saved on a roll, manufacturer or filament profile. Enter a value for
this record and save. For example, a manufacturer’s recommended drying time
and the actual time on a roll can use the same numeric field with different
values. Archived rolls also supply suggestions.

### Switch from a connected Spoolman server

Back up PrintStash and Spoolman. Finish active prints and settle
pending stock reviews. Pause external writers until the switch finishes.
In **Materials → Preview migration**, choose **Read from Spoolman** to
preview up to 1,000 rolls from the enabled connection, including archived
rolls. Check the count against Spoolman. PrintStash reads the inventory
again when you confirm. If stock changed, read it again and review the new
totals. The two servers cannot lock each other during the switch.

Alternatively, open the JSON export described below. For larger inventories,
include all rolls assigned to manual feeds or queued jobs in the first file. Each must be
active and match both the saved spool ID and the filament ID. Clear any
unverified links or unsupported assignments first. Printer-reported numbers
from other inventories stay external.

Queued jobs can move if dispatch has never started and every planned tool
or whole-print assignment has a verified roll on this server. The exported
material and color must match the saved reservation. Jobs without a verified
plan block the switch. Finish or remove those jobs first.

Check the printer names, feeds, balances and source server. A JSON file does
not prove which server produced it. Confirm the backup and choose **Switch
to local inventory**. PrintStash checks the snapshot and assignments again, clears
the saved Spoolman URL and API key, disables write-back, imports balances and
updates manual feeds and queued plans to the new roll IDs in one transaction.
Transferred jobs stay on hold. In **Review stock**, check the new balances
and printer setup before choosing **Release hold** for each job. Old mismatch
approvals do not carry over. A conflict during the switch leaves
the connection and stock unchanged. Preview again after resolving it.

The switch is permanent for this installation. It leaves Spoolman itself
untouched. To revert, restore the PrintStash backup. Import any remaining
pages through **Manage → Import from Spoolman**. Do not resume external writers
against the old server if PrintStash now owns the stock.

### Import a Spoolman snapshot

On an installation without a saved Spoolman connection, an administrator
can bring in opening balances from one Spoolman server.

1. Save the JSON response from `/api/v1/spool?allow_archived=true` on your
   Spoolman server. Keep a backup of the original database. For larger
   inventories use `limit` and `offset` to save separate pages.
2. In **Materials → Manage → Import from Spoolman**, select a JSON list of up to
   1,000 rolls and 8 MB. Review the number of new, archived and previously imported rolls,
   plus the active grams to add. The preview leaves inventory unchanged.
   Resolve any listed source ID conflicts before importing.
3. Check **Archived** and a roll’s **History**. Each opening entry carries
   the original Spoolman number. A retry of the same snapshot skips existing
   entries, even if a roll has been weighed since. A conflicting source
   number or invalid roll rejects the entire file.

The import copies current balances rounded to milligrams, physical properties,
prices, storage locations, lot numbers, comments and compatible custom values.
The first use date supplies the opening date. Verify the currency matches.
Old movements, printer assignments and custom field definitions stay in
Spoolman. To reuse an existing NFC tag, [pair its UID with the imported
roll](../integrations/esp32-nfc/README.md#reuse-an-existing-tag) in Materials.
Importing a file leaves tags unpaired and does not synchronize later edits.

To suggest a tag during import, use a spool custom text field named
`nfc_uid` with seven hexadecimal byte pairs, such as `040001aa0bff55` or
`04:00:01:AA:0B:FF:55`. The preview counts valid suggestions on new rolls.
Other formats remain ordinary custom values. Retrying an import preserves
pairing decisions. For rolls imported before this feature, pair manually.

### Read local rolls from a printer client

Use a PrintStash administrator bearer token. A read token can list active
rolls with `GET /api/v1/spool` or read one with `GET /api/v1/spool/{id}`.
The list accepts `allow_archived=true`, `offset` and `limit`. The default and
maximum page size is 1,000 rolls. Advance `offset` by the number of rolls
returned until a page is empty. Each roll has its
own filament snapshot. Names identify manufacturers.

A write token can report consumption to `PUT /api/v1/spool/{id}/use`.
Send exactly one of `{"use_weight": 2.5}` in grams or `{"use_length": 1000}`
in millimeters. Length requires a diameter and density. Set the
`Idempotency-Key` header to a new UUID for each report and reuse that UUID
on retry. Without the header, every request deducts stock. Choose one
reporter per print to prevent duplicate deductions.

Connect to `/api/v1/spool` over WebSocket with the same administrator bearer
header. A committed creation emits `added`. Corrections, deductions and archive
changes emit `updated`. Messages include `resource` (`spool`), `type`, `date` and
the current roll in `payload`. Refetch the list on reconnect to cover missed
events. The socket closes when access expires or is revoked.

### Use a local Moonraker proxy

[Moonraker's Spoolman component](https://github.com/Arksine/moonraker/blob/master/moonraker/components/spoolman.py)
opens its socket without a bearer header. For a trusted, single-user host
running Moonraker and PrintStash together, an Nginx loopback listener can
attach the header. Every process that can reach that listener can read and
charge rolls. Keep the listener off the LAN and out of shared containers.
Do not enable this writer for prints already charged by PrintStash.

Place this server block in the Nginx HTTP configuration. Adjust the upstream
port for the local PrintStash server. In a separate file readable only by the
Nginx administrator, set `proxy_set_header Authorization "Bearer TOKEN";` with
a valid administrator access token. Renew the token before expiry and reload
Nginx. Use the same IP address in the Moonraker configuration.

```nginx
server {
    listen 127.0.0.1:7913;
    server_name 127.0.0.1;
    if ($host != 127.0.0.1) { return 403; }
    if ($http_origin != "") { return 403; }
    location ~ ^/api/v1/spool(/[0-9]+(/use)?)?$ {
        limit_except GET PUT { deny all; }
        proxy_pass http://127.0.0.1:8000$uri$is_args$args;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_set_header Cookie "";
        include /etc/nginx/printstash-spool-token;
        proxy_read_timeout 1h;
        proxy_next_upstream off;
    }
    location / { return 404; }
}
```

```ini
[spoolman]
server: http://127.0.0.1:7913
```

Select a roll by its PrintStash ID. Length reports need its diameter and
density. If Moonraker loses a response and retries without an operation
key, check movement history before correcting the balance. The proxy covers
spool reads, usage reports and spool events. Other Spoolman resources
are unavailable through this listener.

### Monitor stock in Prometheus

Scrape `/api/v1/inventory/metrics` with a read-only administrator API
token as a bearer token. This endpoint is separate from the general server
metrics. During an active or paused single-roll print, Materials shows measured grams
separately from the recorded balance. The corresponding gauge is
`printstash_spool_in_progress_grams`. A single-roll print with reliable final
measurements records one deduction. Multi-roll totals remain unattributed.

Each series carries only the local `spool_id`. Track
`printstash_spool_remaining_grams`, `printstash_spool_used_grams` and
`printstash_spool_archived`. The used amount is the difference from the
starting weight, floored at zero. Weighing can correct that value in either
direction. `printstash_spool_remaining_meters` appears when diameter and
density are known.

### Record a print against a roll

On the model page, choose **Record result** for a print missing from history.
Choose the printer or enter its name, select a spool and enter the filament
used in grams. Check the balance shown before saving. This works for completed,
failed and cancelled prints. The spool history records the print number.

Leave **No spool** selected if you already accounted for that material.
Changing an existing print’s verdict leaves its balance unchanged. If someone weighs the roll while you are editing, check
the new balance and select the roll again.

### Reserve local stock for a print

Choose a local spool in **Prepare print** or when adding a job to the queue.
You can also record the physical roll on a printer feed. Select the spool on
the job to reserve it. Queue reservations use the slicer’s demand. For
example, after one job reserves 60 g on a 100 g roll, a second 60 g job
needs 20 g more. Open **Review stock** in the queue to change its assignment.

When a single-roll print completes, fails or is cancelled, PrintStash converts the
printer’s final extrusion length to grams and records the deduction once.
A missing or inconsistent final reading, several rolls, an intervening
weighing, or insufficient stock leaves the attempt for review. Check the
roll, correct its balance in Materials if needed, then resolve the attempt
in **Review stock**. The printer’s progress alone never changes the balance.

### Label a roll or register another like it

Open the roll’s **More actions** menu in Materials.

- **Duplicate** opens a new roll with the same details and a full starting
  weight. Check the tare, location and remaining weight before saving.
  The new roll has its own number and history.
- **Print label** previews the roll number, material, name and a QR code.
  Choose 85 × 40 mm or 50 × 25 mm and up to 12 copies. Select the details
  to include and check the preview for long names. Use actual size in the
  print dialog. Print from a PrintStash address your scanner can reach. The code opens
  the roll in Materials after administrator sign-in. It grants no access
  by itself. A label keeps pointing to the same roll after renaming or
  archiving. Reprint it if the server address changes.
- **All spools** returns from a label to the catalog.

Choose **Manage → Export CSV** in the page header for all local rolls, including
archived rolls and those outside the current filter. Weights are in grams.
This file is a stock snapshot. Use a vault backup to retain movement history.

## Find a spool

1. As a vault administrator, save your connection in **Settings → Spoolman**.
   Leave consumption write-back off if you only want to read stock.
2. Open **Materials** in the sidebar. Search by spool number (such as
   `#12`), name, material, manufacturer, color or storage location. Combine
   terms to narrow the list. Search covers active spools beyond the rows
   currently shown. For a custom color, use its six-digit hex code.
3. Check the spool number, storage location and remaining grams. Spoolman
   supplies the location label. **Exhausted** means the reported balance
   is zero or negative. **Unknown** means the weight is missing. Cost per
   kg uses the spool's price and starting weight. When the starting weight
   is missing, PrintStash uses the filament's nominal weight. When the spool
   has no price, it uses the filament's pricing. The inventory API supplies
   no currency code.
4. In **Prepare print** or **Add to queue**, choose a spool by the same
   number. Confirm its location below the selector. Check the actual feed
   on the printer before starting. Choosing a spool leaves the printer's
   recorded material state unchanged.

**Last read** measures the age of the last successful list request. After five
minutes the view marks that reading **Out of date**. It cannot tell you when
someone last weighed a spool. Use **Refresh** after moving,
weighing or archiving a spool in Spoolman. If a refresh fails, the page
can keep the previous list for that connection with an **Out of date** warning.
An unavailable inventory or an invalid response gives no evidence that a
particular spool is gone. Check access and refresh after a connection change.
If a read fails or the list is five minutes old, the picker stops offering
that stock. Use **Retry** to check it again. Your draft keeps the selection.
PrintStash checks the selection again after the compatibility check, before
sending or queueing the print.

API clients can pass the `ETag` from `GET /api/v1/spoolman` as `If-Match` on
`GET /api/v1/spoolman/spools`. If the settings change before the inventory
read finishes, the request returns HTTP 412. Read the current settings
before requesting the new catalog. Spool and filament IDs in the catalog
must be positive integers up to 2,147,483,647 so that a selection can be
saved on either database engine.

**Profiles** holds reusable material presets. Several physical spools can
share a preset. **Materials & maintenance** on a printer records its feeds.
An operator entry, a printer observation and an externally tracked number
have different sources. An older feed can refer to a different inventory
with the same number. Verify the physical label and explicitly select the
current spool when updating that feed. Confirm the material type if it
differs from the saved one. Changing the nozzle diameter or renaming a
feed keeps the date of the last material observation.

An unchanged printer report refreshes its observation time without
interrupting an edit. If another operator saves first or the printer
reports a change, review the current feeds before trying again.
If the Spoolman connection changes while you edit, select the spool
again from the new inventory or clear the pending selection. Saving a feed
neither starts a print nor changes the remaining weight.

## Reserve filament for the queue

As a vault administrator, select a spool from the connected inventory in
**Prepare print** or **Add to queue**. For a sliced 3MF, choose the plate
first. A preview checks the current draft. Saving a job adds its demand
to the queue. Consumption write-back can stay off.

Open **Printers → Queue → Review stock** to find the first shortage. For
example, two plates each need 60 g from a spool with 100 g remaining.
At the second plate, the four readings have different meanings.

| Reading | Grams | What it covers |
| --- | ---: | --- |
| Observed | 100 | Last weight read from Spoolman |
| Reserved | 60 | Earlier work on this roll, including work on other printers |
| Margin | 0 | Material kept aside once per roll |
| Free | 40 | Material available for the selected plate |

The second plate is **20 g short**. It gets no partial allocation.
Use **Edit margin** in the review to change the allowance for every spool
in the installation. It starts at zero. With a 5 g margin, the second
plate has 35 g free and needs another 25 g.

PrintStash protects work already being dispatched. It considers waiting
jobs by priority and queue position across the workshop. Canceling a job
or changing its priority or routing can change the next forecast.
**Send now** also respects earlier allocations. Each tool needs one roll
that can cover its entire run. Tools on the same roll count together.
When assigning Bambu feeds, pair each tray with one spool and each spool
with one tray. Tools sharing a tray must also share its spool.
If any roll falls short, the plate waits. Prints without a verified spool
selection and transfers that only upload a file leave these allocations alone.

### Correct a shortage or clear a stock hold

1. Review the affected job, printer and plate. Use **Recheck stock** after
   weighing a spool, correcting a balance or restoring a connection. The
   reading expires after one minute. If a change to the margin, stock or
   queue order leaves a job short, you can correct it before dispatch.
2. To switch rolls, use **Reselect spools**. Check the suggested roll's
   number and shelf location. A 60 g run needs a replacement with at least
   60 g free, even if the shortage is only 20 g. If several rolls run short
   or the inventory has no shelf locations, choose a compatible roll for
   each tool yourself. If the file omits the material, keep the same material
   as the previously verified roll for that tool. Check each assignment,
   load the rolls on the indicated machine and verify the actual feeds.
   A routed job can still be waiting for a printer.
3. **Save replacement** puts the job on hold. **Release hold** asks for
   confirmation and checks the plan again. Once released, the printer can
   start through normal queue dispatch. Other holds still apply.

If the selected tray is empty, load it or edit the feed assignment in
the queue. Then use **Recheck stock**. A manual compatibility override
only covers the printer, revision, plate and physical setup you reviewed.
After a nozzle or material change, review the mismatch again. **Print
anyway** still requires a valid feed and enough filament.

PrintStash checks the current inventory at dispatch and again before
issuing the start command. A changed material, missing estimate or
unavailable inventory needs review. The person who queued the job must
still have access. Jobs queued before this feature may need a fresh
selection to verify their material.
Another application or a person can still change a physical spool after
the last check. Reservations coordinate this PrintStash installation only.

### When the filament estimate is missing

PrintStash reads estimates in the background after upload and rechecks
stored files after an upgrade. Once processing finishes, use **Recheck
stock**. A held job still needs an explicit release. If the estimate
remains unavailable, check the selected file before preparing a new revision.

- A sliced 3MF needs a weight for every required tool on the selected plate.
- A plain G-code file needs a single per-filament weight in grams and
  verifiable single-roll use throughout the file. A total alone, conflicting
  estimates, tool changes or unrecognized commands such as custom start
  macros can leave the estimate unverified. This check covers text files
  up to 512 MiB with lines up to 64 KiB. Binary G-code lacks this proof.

### Account for a finished print

While a printer may have consumed filament, free weight can remain unknown.
A drop in the external balance by itself cannot identify the print that used
it. Resolve an uncertain printer start in the queue first. For an existing
consumption receipt, follow the link to **Settings → Spoolman**. For a
finished print without a receipt, check each affected roll in Spoolman
and record what happened under **Review accounting**. This records the
decision locally. It sends no deduction to Spoolman.

After confirming the consumption, recheck stock. PrintStash uses the new
balance without subtracting the estimate again. Review and release any
waiting jobs individually.

## Spoolman consumption

Spoolman owns the inventory balance. PrintStash can read the inventory while
its consumption write-back is off. This is the default.

1. As a vault administrator, open **Settings → Spoolman**. Save the connection
   and test it. If Moonraker already records usage, leave PrintStash write-back
   off for a workshop where all printers use that integration.
2. Open a printer's **Materials & maintenance** tab and check who tracks
   consumption. Repeat for each Moonraker printer, even when they share one
   Spoolman server. The result is a dated observation. Refresh it after changing
   the printer or the connection.
3. If some printers need PrintStash to record usage, enable write-back in
   **Settings → Spoolman** and confirm the saved connection. Choose the
   physical spool when preparing a print.
   The setting enables checks for each eligible print. It cannot force a
   deduction on a printer where ownership is unclear.

Bambu Lab printers follow [their own rules](#bambu-lab-printers). On any other
printer, PrintStash only sends a deduction for a completed print it dispatched
with one selected spool and positive measured usage. An estimate from the
slicer is insufficient. A queued copy or a file uploaded without a start request
cannot authorize a deduction when a printer runs a file with the same name.
PrintStash must observe the start and end of the same run on an uninterrupted
Moonraker connection and confirm that the native Spoolman component is absent.
The printer must acknowledge the start command. PrintStash checks the
controller identity, run ID, start time, filename and saved configuration.
Keep the clocks on both hosts synchronized. If the printer did not name its last
print before the start, a run that appears to predate the command cannot
authorize a deduction. If tracking is uncertain, PrintStash keeps the print
result for review.

An unreadable start acknowledgement leaves the outcome uncertain even
when the printer's HTTP response indicates success. Check the printer before
trying again. If the printer reports that the job finished while PrintStash
was waiting for the reply, the matching result can close the local job.
It cannot authorize a deduction.

PrintStash converts measured length to grams using the filament diameter
and density saved when it observed the run. A conflicting profile at the
last check before submission requires review. Later profile edits cannot
change the amount already authorized. If the first measurement arrives
through history for that same observed run, check the consumption record.
Importing history never initiates a deduction.

If a connection was lost for an entire print, check the printer's history
before starting the same file again. A later run cannot confirm the outcome
of an earlier start. If the printer is idle and the original job is known
to have failed or been cancelled, choose **Resolve** on the active job in
the printer queue. This closes the local job without sending a command.

PrintStash tells the job's own print from an earlier print of the same file. See
[Repeated results of an earlier print](#repeated-results-of-an-earlier-print).

Turning off write-back prevents new deductions. An operation already recorded
as in flight may still reach the original Spoolman server, even after you change
the connection. Check its receipt before adjusting that spool.

### Bambu Lab printers

A Bambu Lab printer does not report the filament a print used. With write-back
on, PrintStash deducts the weight the slicer planned instead, once per spool.
The receipt says **estimated**. This follows the documented reports and has not
been tried on a real printer.

It covers prints that PrintStash sent, whose start the printer confirmed, with
every filament assigned to a spool of the current inventory. A print sent from
Bambu Studio, or with an unknown weight, deducts nothing.

- A finished print deducts the full planned weight of each spool.
- A stopped or failed print deducts what its toolpath feeds up to the last layer
  the printer reported. When the toolpath has no layer marks, it deducts the
  same part of each spool as the progress of the print.
- A print that stopped without reporting progress or a layer deducts nothing.
  Settle it in [Review accounting](#account-for-a-finished-print).

When a spool runs out and the AMS goes on with a backup tray, the spool you
chose pays only for the part it fed. PrintStash cannot know which spool is in the
other tray, so that part waits in **Settings → Spoolman → Consumption to
review**. Open it, pick the spool and select **Deduct**.

If nobody can tell which filament moved to that tray, nothing is deducted and the
print waits in Review accounting. Printers that
[cannot take a feed assignment](#bambu-lab-models) do not say which tray
feeds, so the spool you chose pays for the whole print. The change of tray was
tested on an emulator, not on a real AMS.

Correct an estimate that Spoolman already confirmed in Spoolman itself.

If Spoolman does not answer before the request, PrintStash tries again for a
short time and then leaves the receipt for review. You can retry it from the
background work list. A request whose reply was lost is never repeated.

### Choose the source inventory

A spool number can identify different physical spools on different servers.
Choose from the current inventory, including when repeating an old print.
A previous choice can carry over if its inventory still matches. An older
selection without that reference or a spool reported by a printer is a hint.
Changing the Spoolman address or credentials invalidates earlier choices, even
if you later change them back. Refresh the inventory and select again.

Clients that show connection status alongside stock can send the `ETag`
from `GET /api/v1/spoolman` as `If-Match` on
`GET /api/v1/spoolman/spools`. This checks the saved settings while reading
the list. On `412`, discard the list and read the connection again. A disabled
connection still returns an empty list for compatibility. A `503` with reason
`malformed_inventory` means the provider response could not be used as a
complete inventory. The settings tag does not identify a spool.

API clients that create a print or queue entry can read
`GET /api/v1/spoolman/spools` as a vault administrator. Keep the opaque
`selection_target` from the row the operator selected. Send that value as
`spool_selection_target` alongside the spool plan. Use one inventory for all
the rows in a plan. If the server responds with `412` and
`spool_selection_target_changed`, ask the operator to choose again before
submitting a new request. An older client can still submit a spool number
alone. PrintStash holds the consumption for review when it cannot verify
where that number came from.

### Review a consumption record

Open **Settings → Spoolman** even if the integration is off or unreachable.
Use **Refresh** beside the receipt filter to check for new entries while the
page is open. Refreshing these records reads the local print history.
Match the printer, print attempt, time, spool ID and grams against the original
Spoolman inventory. If the connection changed, a spool with the same number
on the new server may be a different spool.

- If Moonraker reports native tracking or queued usage, let it synchronize
  first. Tracking alone does not confirm the balance on a particular server.
- If PrintStash held the request, check for usage reported by another client.
- If the reply was lost, Spoolman may already have applied the change.
  PrintStash leaves the record open and never resends that request automatically.

Only adjust the balance in Spoolman after confirming a deduction is missing.
Record the outcome in PrintStash once you have checked it. This saves the
operator's decision locally and sends no new deduction. Leave the record open
if you cannot confirm the outcome. Use **All receipts** to check a previous
resolution. If a save was interrupted, choose **Check latest receipt** before
trying again.

## Printer dashboard

Fleet printer artwork uses [OrcaSlicer printer profile cover images](https://github.com/SoftFever/OrcaSlicer/tree/main/resources/profiles) when available.

Opening a printer shows the current job, heater chart, materials and the controls
its integration supports. Operators can change a heater target, jog or tune a
Klipper printer and watch the controller report the result on the same page.

The graphs retain up to five minutes of reported heater readings.
Moonraker starts with the available controller temperature store and continues
with live readings. The controller supplies a nominal one-second interval,
so placement of stored readings on the timeline is approximate. Bambu starts
with live readings when the detail page opens. The graph uses observations,
and the current target is shown separately. Fan percentage is the reported output level,
with no speed displayed when the printer omits it. Add to queue opens the
saved-Revision picker with this printer fixed as its destination. The usual
format, material compatibility, routing holds and printer permissions apply.
For an eligible finished Vault print (completed, failed or cancelled), **Queue
again** in the printer's Jobs or the Model's Activity preselects the same
Revision, plate and printer for review before submission. With Spoolman
enabled, the dialog can preselect each tool's prior choice from the same
inventory for that plate. It flags a missing or changed selection. If
PrintStash cannot verify the prior plan, use **Retry** or **Continue without
spools**. Both leave the dialog open for confirmation. A number reported by
the printer is a hint. Check the physical feed and choose the matching
spool in the current inventory yourself.
Nothing is recorded until the new attempt is submitted.

If the last print of a file failed on one printer and you send or queue it to another,
or let the queue choose, PrintStash names the printer where it failed and asks you to
confirm.

### Finding work in the queue

Choose **View queue** on a printer to see its jobs in the list. The routing
map still shows the fleet. Selecting a group filters both the list and the
map. The address keeps your selection when you reload. When you open
**Add to queue** from a filtered view, PrintStash suggests a destination
within the selected printer or group. If you have permission to route automatically,
you can send the job to a group and let it wait there for a free printer.
When you select a printer, PrintStash warns you about a known mismatch
with the machine, material or nozzle before you submit. It checks again
when you send the job.

A batch can span several views. Each heading shows how many copies are in
that view and how many you requested in total. If maintenance is keeping
a job on its assigned printer from starting, the queue shows when the
maintenance window ends. For a group, you can see the earliest end time
when every suitable printer is in maintenance and you have access to the
whole group. If another condition could block the group, the queue leaves
the time out.

### Fleet cards

The foot of each printer card on **Printers → Fleet** shows its first four
loaded feeds, each with the filament's color, its material and a gauge. **+N**
opens the rest on the printer's **Materials & maintenance** tab. The gauge uses
the Spoolman balance of the recorded spool. Without one, it uses the fill level
the printer reports, such as a Bambu AMS estimate. Press a feed for its spool,
material, color and amount left, and for **Assign spool** or **Change spool**,
which opens the same tab.

A printer that PrintStash cannot reach says so in place of its job, with when it
last answered. **Check connection** opens the printer's **Diagnostics** for
administrators, where the technical reason is.

Anyone who can view the printer sees these levels. They come from
`GET /api/v1/fleet/spool-levels`, which returns only the spools loaded in the
caller's printers and reads Spoolman at most once a minute. A level appears
only when the current Spoolman spool has the filament recorded on the feed.
A spool number from another inventory, or a feed saved without its filament,
shows no gauge.

A printer bound to a smart outlet shows its latest power reading beside the
feeds, and the outlet name when you point at it. When no reading arrived in the last ten minutes the card
says **No recent reading**, and an outlet that needs attention shows its state
instead.
Administrators can assign, change or remove the outlet from the card's
**Edit connection** dialog as well as from the printer's **Telemetry** tab.

### Recorded telemetry

When analytics and telemetry are enabled, PrintStash records a sample at the
chosen interval (every 30 seconds by default; 5, 15 or 60 seconds under
**Settings → Maintenance → Printer readings**) for each printer whose integration
reports live status, including [read-only LAN monitors](#read-only-lan-integrations).
A sample keeps the printer
state, the active print, nozzle, bed and chamber temperatures with their
targets, progress, fan output and speed factor, as far as that integration
reports them. A value the printer does not report is stored empty and charts
show it as no data. Chamber readings exist only on printers with a chamber
sensor. A failed or timed-out status query is recorded as offline with no
readings. The samples feed the **Telemetry** tab, per-print thermal summaries
and utilization. They follow the
[telemetry retention](deployment.md#api-settings-reference) setting and are
included in backups. See [Statistics](statistics.md#printer-telemetry-history).

The speed factor is the printer's override relative to normal speed.
For example, Bambu's 124% override is recorded as 1.24. It does not measure
toolhead velocity. PrusaLink fan readings in RPM cannot supply a fan percentage.
PrusaLink, OctoPrint and Centauri countdowns use reported seconds rounded up
to whole minutes. Bambu already reports minutes. Missing readings stay blank.

If you lose permission to print or edit the linked collection while
PrintStash checks the printer or uploads a file, the next command is
blocked. An acknowledged upload stays in **Files**. Revoking access
cannot stop a command already sent to the printer.

In **Files**, browse the printer’s folders or search by filename, path or
matched Model name. Select a file to inspect its details and available actions.
Use **Upload from library** to transfer a saved Revision to this printer. For a
multi-plate Revision, select the plate to transfer. A successful transfer shows
the remote filename. Starting that file is a separate action.

When upload history or a verified Vault marker identifies the Revision,
**Start** requires that Revision and its Model to remain available. You
need permission to print on the machine and edit the linked collection.
After a Revision is withdrawn, choose an available Revision and upload it
before starting. A name or size match alone cannot confirm
which Revision was uploaded.

A print sent from a slicer to a Klipper printer is linked to the Revision with the same
file name and size, even when PrintStash receives the G-code after the print. The size
tells apart files that share a name. Moonraker makes a file larger when it marks the
objects in it. The print time and filament that the slicer wrote in the file then tell
its Revision, if only one Model uses the name. This needs Moonraker's print history. A
file with neither its size nor those figures goes by its name once the print ends, and a
Revision with other time and filament is left out. Two Models with the same file leave
the print unlinked.

In **Jobs**, search runs or filter by outcome, then select a run for timestamps,
evidence and repeat printing. The heading counts the filtered results. Files
that were only transferred appear as **Sent to printer** and have a separate
count. With camera access, you can reopen [failure alert photos](failure-alerts.md#what-happens-during-a-print)
even after the alert was dismissed.

When reports stop, the printer page replaces **Live** with the age of the
last reading. It does this after about 20 seconds during a running or paused
print, or two minutes when idle. A connection to the server alone cannot
confirm that the printer is still reporting.

**Materials & maintenance** puts the loaded feeds,
nozzle, service history and scheduling controls together. **Diagnostics** shows
individual check results and the capabilities reported for the integration.

## Starting while a print is running or paused

PrintStash never starts a file on a printer that reports a print running or
paused. Before each start it asks the printer for its state, and this applies to
queued jobs, direct sends, files already on the printer, API keys and MCP tools
alike.

- **Send and Files** do not offer the start while the printer is printing or
  paused, and say why. If the print began a moment earlier, the server refuses
  the start with `409 printer_busy`.
- **Queued jobs** wait, and the queue shows why. The job stays queued and starts
  after the current print finishes or is cancelled. Jobs for other printers
  continue, and printers that do not answer are asked again only after the others
  had their turn.
- **Sending without starting** still works on a busy Moonraker, OctoPrint,
  PrusaLink or Elegoo printer. Bambu accepts files only while it is idle.

For a send that also starts, PrintStash asks before the upload and again right
before the start command. A start from **Files** is also asked twice, before
PrintStash records the job and right before the command. Bambu repeats its check on the connection that carries
the start. A state PrintStash does not recognize refuses the start with
`409 printer_not_ready`.

These states also count as a print in progress:

- **PrusaLink:** Attention and Error. Both wait for a person and can hide a print
  that has not ended. A job in Attention shows as paused, as Prusa's own
  firmware reports it. Busy counts too: loading filament or a self-test at the
  printer shows as printing, without a file.
- **Elegoo:** homing, file and printer checks, levelling, preheating and
  resonance testing. The same steps run from the printer's menu refuse a start
  until they end.
- **OctoPrint:** a cancel that has not finished.

A Bambu keeps showing `FAILED` until its next print. That is how the last print
ended, and the printer takes a new one. PrintStash shows it as ready and goes on
with the queue, still waiting for the bed when the printer is set to ask. While
the printer reports an active fault, or does not say, nothing starts and the
queued job says that someone has to clear the error. Not tried on a printer.

An OctoPrint whose printer is off or not connected yet shows as offline. A queued
job waits for it, and a direct start is refused with `printer_not_ready`. OctoPrint
ends a print whose connection is lost, so the job fails, at the latest when the
printer is connected again.

What happens when the printer does not answer within five seconds, or answers
with an error, depends on whether the printer itself refuses a start while it
has a print:

| Printer | Refuses by itself | Without an answer |
| --- | --- | --- |
| Moonraker | No: Klipper replaces a paused print | Nothing starts: `409 printer_did_not_answer`, and a queued job waits |
| Elegoo | Not documented | Same as Moonraker |
| Bambu | Not relied on | The send fails and nothing starts |
| OctoPrint, PrusaLink | Yes | The start is sent, and the printer decides |

A print begun at the printer in the instant between its answer and the start
command cannot be detected, because these printers accept no conditional start.
Klipper refuses the start if a print is running. When Moonraker then shows
another file, PrintStash reports `409 printer_busy`. When it shows the same file,
or none, the outcome is [uncertain](#uncertain-print-starts), because a macro can
start the file and report the refusal of its own second start. Klipper does not
refuse if the print is already paused.

The G-code console is not covered. An administrator who types a start command
there, such as `SDCARD_PRINT_FILE`, sends it to Klipper as written.

### Waiting for the bed

**Wait until someone removes the part before the next print** is ticked when you
add a printer. The queue then waits after every print until someone selects
**Release only** or records how the print came out. This includes a print started
at the printer, when the queue can print there and PrintStash saw it running.
This check also applies when you start a file from the printer’s **Files**
tab or choose to start it immediately after upload. If a part is waiting,
remove it and release the bed in the queue before trying again. Releasing
the bed needs the print role on the printer. You can change the setting on
the printer’s page.

If another print starts at the printer while the first still awaits release,
check the bed after the latest print. Releasing that print also clears
earlier pending requests for prints known to have ended before it started.
A deliberate operator hold stays in place. If records arrive out of order
and PrintStash cannot establish that the bed was cleared, it can still ask
you to check it.

A print can also start and end at the printer while PrintStash is off or
disconnected. Moonraker, OctoPrint, Elegoo Centauri, UltiMaker and stock Creality
printers keep a history that tells PrintStash about it afterwards. The printer's
last print then holds the bed too, where the queue can print,
unless something shows that the bed was cleared: a print that began later, or a
bed released on this printer after that print ended. Older prints in the history
never hold it. PrusaLink gives PrintStash no history, so such a print does not hold
the bed there.

After PrintStash starts or reconnects, the queue waits until it has read that
history, because the printer already says it is ready. This usually takes seconds.
If the read fails, the queue goes on at once. If the read never ends, the queue
goes on after 5 minutes. This was tested against simulators, not tried on a printer.

### Bed label

When a printer waits for a clear bed, its administrators can open **Bed label**
under **Current job** or in its settings. Select **Create label**, print it and stick it next to the
printer. Whoever takes the part off scans it with a phone and selects **The bed is
clear**.

Choose who can use it. You can change this later without printing another label:

- **Anyone with the label**: the code carries a random key for this printer alone, and
  nobody signs in.
- **Only people who sign in**: the phone asks for an account that can print on this
  printer, and the decision is recorded in its name.

Under **Finish photo**, choose who sees a [saved photo](cameras.md#photo-when-a-print-ends)
while the print waits on the bed. The default is **Hidden**, including for existing
labels. **People with camera access** requires a signed-in account with camera
permission. **Anyone who can open this label** follows the sign-in choice above.
Only a printer administrator who can also manage its cameras can turn on this
last option. With an open label, anyone with a copy of the QR code can see the photo.

The label opens one screen for that printer: its state, the prints on its bed, the
current print and the next one. There a person can say how a print came out and confirm
the bed. Scanning alone changes nothing. The label cannot pause or cancel a print, show
live video or open anything else, and it never replaces what somebody already said about
a print.

With **Anyone with the label**, a photo of it works too if the phone reaches PrintStash.
Where strangers could confirm a bed that still holds a part, ask for an account. **New
label** and **Remove label**, in the menu of the dialog, stop the printed one from working.

The code holds the address PrintStash was open at when you printed it. Open
PrintStash at an address that phones can reach first, and print the label again if
that address changes. Behind your own reverse proxy, set `FORWARDED_ALLOW_IPS` to its
address, or all phones share one limit of requests. It has not been tried with a paper label and a phone camera.

## Uncertain print starts

For Moonraker, OctoPrint and PrusaLink, a lost or unreadable reply or an
HTTP 5xx response after a start command leaves the outcome uncertain. This applies to
direct sends, files already on the printer and queued jobs, including those
without a verified spool selection. PrintStash keeps the printer reserved
and blocks retries while the outcome is unknown.

While the printer has not answered a start, **Resolve** in the queue does not
close the job, because a second print could then reach the same printer. If no
answer arrives within 30 minutes, the job moves to **Recent** as uncertain.

Rinkhals answers HTTP 400 when it stops waiting for an Anycubic printer to
begin, and the print may still start. With the **Anycubic with Rinkhals** setup,
a 400 after a start is therefore uncertain too. Every other Moonraker setup
treats it as a refusal.

Check the printer and its history. If the job still needs review, use
**Resolve print outcome** in the queue’s **Recent** view and report
**Printed** or **Did not print**. Check older transport failures before
retrying them, too. Existing records keep their original status.

On OctoPrint and PrusaLink, a redirect after a start also leaves the
outcome uncertain. A failed connection before sending the command can
be retried. PrusaLink checks its storage before sending the start.

An administrator can still resolve a job whose printer was deleted, through the
API: `POST /api/v1/fleet/queue/{job_id}/resolve`, or `resolve-dispatch` once the
job is uncertain. The queue does not list jobs of deleted printers.

### Repeated results of an earlier print

A printer can repeat the result of its previous print after you send the same
file again. Before each start, PrintStash asks the printer for its last print and
keeps the answer with the job. Bambu answers in the readiness check, before the
upload. The others answer right before the start command. A later report of that
same print does not close the job. The first different print does. Live status,
the printer's history and spool accounting use this same rule, with or without a
verified spool, and it does not depend on the printer's clock being right. A
print that begins more than a day after the start is always another print. The
same answer says whether the printer already has a print, so what happens
without it depends on the provider: see
[Starting while a print is running or paused](#starting-while-a-print-is-running-or-paused).

What identifies a print depends on the provider:

| Provider | Identifies the last print by | What PrintStash cannot tell |
| --- | --- | --- |
| Moonraker | Its newest history entry: job ID and start time | A print dated before the last one, if it was not seen in progress |
| Bambu | The start time the printer reports | A report that arrives before the printer updates that time |
| PrusaLink | Job ID | Prints it never saw, because PrusaLink keeps no history |
| Elegoo Centauri | Task ID | The order of older history entries when the clock is wrong |
| OctoPrint | State and file name only | Whether a repeated "complete" of the same file is the old print or the new one |

On OctoPrint, PrintStash ignores such a result while the start is unanswered, and
accepts it once OctoPrint has accepted the start.

If someone starts the same file at the printer before the job's own print, on any
provider, PrintStash takes that print for the job's own.

If the printer did not say what its last print was, only times are left. While the
start has no answer, the printer's history does not decide. If the answer was
lost, a print in the history is the job's own when it began within 75 seconds of
the command by both clocks and did not end before it. After an accepted start, a finished print is new when
at least half of it falls after the command. If the clocks differ by more, the
job stays open and the print is recorded separately. Resolve the job as not
printed, or as failed or cancelled if its start was accepted, so the print counts
once.

If the printer's clock is moved back between two prints, or runs more than a day
ahead, and PrintStash did not see the second print in progress, its job stays
open. On Moonraker with the clock moved back, **Import from printer** on the
Model finds that print and closes the job, because Moonraker numbers its prints
in order. Otherwise the print is recorded separately. Resolve the job before you
send the same file again. Until then, later jobs for that file can also stay
open.

When the reply to a start was lost and the printer then reports that print,
PrintStash does not record it as a print started elsewhere. On Moonraker,
OctoPrint and Elegoo Centauri, the job stays uncertain until the printer's
history confirms the outcome or you resolve it. Bambu and PrusaLink have no
history to read, so you resolve it. When the printer identifies its prints, the
next one is recorded separately. OctoPrint does not, so PrintStash cannot tell
two prints of the same file apart while the job is uncertain. A Moonraker print with a verified spool
selection is recorded separately if the printer did not say what its last print
was.

## Printer file sync

Moonraker, OctoPrint and PrusaLink must return a complete file list before
PrintStash can mark a previously listed file as missing. If the printer reports
an error or sends a damaged listing, the Files tab keeps the last confirmed
inventory. Retry the sync when the printer can return a complete list.

For OctoPrint and PrusaLink, an explicit empty list confirms that a folder is
empty. An OctoPrint folder without its list of children leaves the contents
unknown and stops the sync. PrusaLink lists folders without what they hold, so
PrintStash asks for each one. If one of them cannot be read, or there are more
than 500, the sync stops.

Files on PrusaLink appear under their full names. Prusa's own firmware also
gives each a short name such as `BRACKE~1.BGC`, which PrintStash uses only when
the full name is missing. An inventory saved by an older PrintStash can still
show short names until the next sync. You can start such a file, and its job takes
the full name once the printer reports it. A job that was printing during the update
also takes the full name, or the folder on OctoPrint.

PrintStash links a listed file to a Library Revision by the first evidence that
fits:

1. the Vault marker in the name of a file it uploaded, checked against the
   Revision's digest
2. its own record of uploading that name to this printer
3. the stored filename, in any folder and any letter case
4. the sliced archive the file may come from: `bracket.gcode` matches a stored
   `bracket.gcode.3mf` if only one Revision has that name
5. the file size

Only the first two confirm which Revision is on the printer. A match with a
sliced archive does not say which plate was extracted.

PrintStash preserves spaces at the beginning and end of a listed filename.
Use the exact listed name when starting a print through the API.

OctoPrint file commands target local storage. Sync excludes SD card files,
even when a local file has the same name. Older listings without an origin
are treated as local. An unrecognized origin stops the sync.

Moonraker and PrusaLink must return HTTP 200 for a complete listing. An
accepted request (202) or a partial response (206) leaves the inventory
unchanged. For PrusaLink, PrintStash remembers which storage held the file.
If the printer switches from USB to local storage, sync and check the new
list before deleting a file. The same applies to older entries whose storage
is unknown. Firmware that answers storage discovery with 404 or 204 uses
the legacy `/local` path.

API clients must send the selected file's `delete_etag` as the `If-Match`
header on `DELETE /api/v1/printers/{printer_id}/files/{printer_file_id}`.
Keep the double quotes in the value. A missing header returns 428. A changed
selection returns 412, a missing file returns 404 and a storage change returns
409. Refresh the list and ask the operator to confirm the new selection
before trying again. The tag identifies the last observation in PrintStash.
Changes made directly on the printer may remain invisible until the next sync.

## Moonraker / Klipper

The **Sovol SV08 family** (SV08 and SV08 MAX), **Sovol SV06 ACE family**
(SV06 ACE and SV06 Plus ACE), **Sovol Zero**, **Snapmaker U1**, **RatRig
with RatOS**, **Voron with Moonraker**, [**Creality K2 family**](#creality-k2-family),
[**QIDI**](#qidi) and [**Anycubic with Rinkhals**](#anycubic-with-rinkhals) presets use the same local API.
Enter the reachable Moonraker URL, typically `http://printer.local:7125`,
and its API key if required. The ACE preset is specific to the ACE models.
RatRig and Voron require an existing Moonraker installation.

U1 follows the selected nozzle across the four toolheads. Its reported
extrusion is the aggregate across tools. It cannot say which spool supplied
each millimetre. U1's cavity sensor and the optional chamber heaters on
SV08 MAX and Zero fill in the chamber reading when standard sources are
missing. A dedicated chamber sensor takes priority over a chamber heater,
including at 0 °C. SV08, SV08 MAX and Zero use the part cooling channel
`fan0` when the standard fan is absent.

Printer admins can send a single G-code command from **Status → Console**. The console shows the latest 100 commands and firmware replies, newest first. Select a past command or a loaded macro to edit it in the prompt, then press Enter or **Send**. While the printer prints, only `M600` can be chosen from the list. The others come back when the print pauses or ends. **Refresh macros** reloads the list after a Klipper configuration change.

Support level: stable.

Current behavior:

- live printer status over WebSocket, including nozzle and bed readings and
  targets, toolhead position and homing, extrusion readiness, speed and flow
  overrides, and the part-cooling output when the Klipper `fan` object is
  configured. Status resumes by itself after Klipper restarts. If Klipper stays
  away for a minute, the printer shows as offline until it answers again
- heater targets, per-axis or all-axis homing, signed axis jogs and manual
  filament feed/retract on the printer dashboard. Homing and motion require
  ready firmware with no print running or paused. Jogging requires the
  selected axis to be homed. Manual filament motion requires the primary
  extruder to be active and report that it can extrude.
- part-cooling fan (0–100%), print speed (50–150%) and extrusion flow
  (50–150%) tuning on ready, printing, and paused machines. Fan tuning
  requires a configured Klipper `fan`.
- how uneven the bed is, on the printer dashboard, when Klipper reports an
  active mesh. **View mesh** opens the probe grid, profile and extents
- Measure bed for Control operators on a ready, idle printer with X, Y and Z
  homed, a configured Klipper bed mesh and an automatic probe. Clear the bed
  before confirming. The measured mesh becomes active for the current firmware
  session. PrintStash leaves the firmware configuration on disk untouched.
- upload Vault G-code to Moonraker
- optionally start a just-uploaded file
- pause, resume, and cancel active prints. Moonraker answers each one when its
  macro ends, so PrintStash waits up to 120 seconds. Until then it refuses other
  controls for that printer, except the emergency stop, and starts no print on
  it. Without an answer it says that the command is unconfirmed and never repeats
  it: look at the printer. Every control of any printer is answered within
  130 seconds, including the wait for an earlier one. The proxy in the PrintStash
  image waits longer. Behind your own reverse proxy, allow at least 150 seconds
  for a response
- skip one object of a print that runs or is paused, for Control operators. It
  needs `[exclude_object]` in the Klipper configuration and a file whose slicer
  labels its objects. Skipping cannot be undone. The last object left cannot be
  skipped: cancel the print instead. Not tried on a printer
- sync remote G-code file inventory
- start an already-present remote G-code file
- import matching print-history entries into a model's print history
- read the printer's job history after it reconnects, so runs it finished
  while PrintStash was stopped or unreachable are recorded, with energy from a
  configured Moonraker power sensor

Pause automatic routing to the printer and use one controlling application
during manual motion. PrintStash checks fresh firmware state, and Moonraker
can accept other commands between the state check and the move. Klipper
enforces travel and extrusion limits. Manual moves use the current firmware
feed rate within those limits.

Recommended smoke test:

1. Register a Moonraker printer with its reachable LAN URL.
2. Open the printer detail page and verify status changes.
3. Sync printer files.
4. Send a small known-good G-code file without auto-start.
5. Start, pause, resume, and cancel only on a printer where that is safe.
6. With the print ended and clear travel, home one axis and jog it. Verify
   the reported position and homed axes. With a hot primary extruder,
   verify a short manual feed and retract. Change each available tuning
   control and confirm the new reported value.

### Source configuration files

On a Moonraker printer, the Config tab lets printer administrators browse
existing `.cfg` and `.conf` files in Moonraker's `config` root, including nested
files. It reads and saves UTF-8 text up to 256 KiB per file. Source files retain
their existing line endings and trailing text when editing other lines.
Moonraker's root and file permissions determine whether the editor can save.
The Config URL identifies the selected file, so reloading it, going Back, or
opening the same URL in another tab keeps that file selected. If it becomes
unavailable, choose a file from the browser.

PrintStash checks the file's revision immediately before uploading and verifies
the saved bytes by reading them back. If an external edit is detected, review
the printer's version beside the draft. If a save cannot be confirmed, reread
the printer file before retrying. Structured configuration reported by Moonraker
is available under **Reported configuration**. Saving never restarts firmware.

### Creality K2 family

For the K2, K2 Pro and K2 Plus with stock firmware. Root access is not needed.
Not tried on a printer.

1. Choose **Creality K2 family** in **Printers → Add printer**.
2. Enter `http://<printer IP>:7125`. If it does not answer, use port `4408`.
   Port 80 is Creality's own server and does not work. After switching the
   printer on, allow it two minutes to answer.
3. Leave the API key blank.

This setup reads the chamber and the part cooling fan under the names Creality's
published configuration gives them. A reading the printer does not report stays
blank. It does not ask for a Spoolman spool, because the stock firmware has no
Spoolman component. If you added one, use **Moonraker / Klipper**.

What does not work, or needs care:

- The part cooling fan never runs below the printer's own minimum, so the reading
  can be higher than the percentage you set. In quiet mode it can also be lower.
- After a start the printer tests itself for several minutes. **Cancel** does
  not stop that test. Stop it on the printer's screen.
- Resuming reheats and purges, which can take more than a minute. PrintStash
  waits up to two minutes. If it says the command is not confirmed, look at the
  printer before pressing **Resume** again.
- With a CFS, PrintStash shows the slots and does not choose one, so it refuses
  a file with several filaments. For a file with one, check the filament on the
  printer's screen before you start.

### QIDI

For QIDI printers with stock firmware, at `http://<printer IP>:7125` with no API
key. Choose the printer model yourself: every QIDI printer reports the same name.
Published reports confirm the port on a Plus 5. The Q1 Pro, Q2, Plus 4, Max 4 and
series 3 are expected to work the same way. Not tried on a printer.

This setup reads the printer like **Moonraker / Klipper**. The model only
selects its image. [Material and tool state](#material-and-tool-state) describes
the QIDI Box.

### Anycubic with Rinkhals

Stock Anycubic firmware does not offer Moonraker.
[Rinkhals](https://github.com/rinkhals-community/Rinkhals) adds it to the
Kobra 2 Pro, 3, 3 V2, 3 Max, S1 and S1 Max. It cannot be installed on the
Kobra X, and its documentation does not list the Kobra 4. Not tried on a printer.

1. Install Rinkhals by following its own guide.
2. Turn on LAN mode on the printer. Without it, a print sent to the printer does
   not appear on its screen.
3. Choose **Anycubic with Rinkhals** in **Printers → Add printer** and enter
   `http://<printer IP>:7125` with no API key.

What does not work, or needs care:

- Rinkhals accepts five connected programs at once. PrintStash uses one, and
  each open Mainsail or slicer window can use another.
- A start whose result is unknown stays reserved, as described in
  [Uncertain print starts](#uncertain-print-starts). Look at the printer first.
- Starting a large file straight after sending it can fail with code 10111. Wait
  until the printer has finished reading the file.
- PrintStash does not choose the slot of an ACE unit. Check the filament on the
  printer's screen before you start a print.

### Changing the setup of an added printer

A printer added as **Moonraker / Klipper** can take its own setup later, and go
back. Open the printer, choose **Settings**, and under **Connection** pick the
setup in **Integration**. Then choose **Save changes**. Print history and the
printer's file list are kept, and the new setup applies at once, also during a
print.

- Only a PrintStash administrator can change it.
- The list holds the Moonraker setups. A printer on another connection, such as
  Bambu Lab or PrusaLink, does not show the field. For the two Elegoo Centauri
  Carbon setups, add the printer again.
- PrintStash refuses the change while a print start is being sent or its outcome
  is unknown. Wait for it, or choose **Resolve print outcome** in the queue.
- A start that had already failed is not judged again. After you choose
  **Anycubic with Rinkhals**, look at the printer before you retry such a print.

### Community firmware

Most of these replace or extend the stock firmware and bring their own
Moonraker. The last two rows are printers whose maker already uses Klipper. Add
them all as **Moonraker / Klipper**. None has been tried with PrintStash.

| Firmware | Printers | Address | Know before you connect |
| --- | --- | --- | --- |
| [COSMOS](https://github.com/OpenCentauri/cosmos) | Elegoo Centauri Carbon, Carbon 2 and Centauri 2 | `http://<printer IP>` (port 80) | Port 7125 does not answer. The Elegoo setups are for stock firmware |
| [Z-Mod](https://github.com/ghzserg/zmod) | Flashforge Adventurer 5M, 5M Pro, AD5X and Creator 5 | `http://<printer IP>:7125` | Its published files do not say whether print history is on |
| [Forge-X](https://github.com/DrA1ex/ff5m) | Flashforge Adventurer 5M and 5M Pro | `http://<printer IP>:7125` | By default it accepts commands from any address without a key. Keep it on a trusted network |
| [Reforge](https://github.com/Klipper4FlashForge/firmware) | Flashforge Creator 5 and Creator 5 Pro | `http://<printer IP>:7125` | It removes port 8898, so the **Flashforge** setup stops working. It does not announce itself, so use an address search |
| [Kiln OS](https://github.com/kilnos-labs/kiln-os) | Flashforge AD5X | `http://<printer IP>:7125` | Other printers are still in testing there |
| FLSUN | S1, T1 and Speeder Pad | Not published. Try `http://<printer IP>:7125`, Moonraker's default | Nothing published confirms that the stock firmware accepts other devices |
| [Phrozen Arco](https://github.com/phrozen3d/Phrozen_ARCO), stock | Phrozen Arco | `http://<printer IP>:7125` | Moonraker runs on the printer. Nothing published confirms that it accepts other devices |

- **401 or "Unauthorized"**: COSMOS, Reforge and Kiln OS trust private home
  ranges only. From another network, such as Tailscale, add the address of
  PrintStash to `trusted_clients` in the printer's `moonraker.conf`, or enter an
  API key.
- **No camera image**: these firmwares can announce a camera address without the
  printer's own address, and PrintStash then looks for it on the wrong port. Add
  the full address by hand, as described in [Cameras](cameras.md).
- **No Spoolman number**: COSMOS, Z-Mod and the others leave Spoolman out until
  you add it to `moonraker.conf`.
- **Material units** (Canvas, IFS and similar): PrintStash does not choose a slot.
  Check the filament on the printer's screen before you start a print.
- [CC2 Community](https://github.com/Neme77/centauri-carbon-2-community) for the
  Carbon 2 is different. Its port 7125 is a read-only bridge for accessories and
  not a Moonraker. Keep the **Elegoo Centauri Carbon 2** setup.

## Bambu LAN

Current behavior:

- local MQTT status, including nozzle and bed readings and targets and
  part-cooling output, current layer counts, estimated minutes remaining, chamber
  temperature and SD card presence when supplied by the installed firmware. A1,
  A1 mini, A2L, P1P and P1S have no chamber sensor, so they show no chamber temperature
- upload plain-text G-code and sliced Library projects over LAN FTPS. File transfers offer the authenticated TLS session on the passive data connection for firmware that requires session reuse. When a printer confirms an upload late, never or with an error, PrintStash compares the size of the file on the printer instead of sending it again
- use **Files → Sync printer files** to browse G-code and 3MF files under
  `/cache`, including nested folders. **Start** accepts plain-text G-code and a PrintStash-uploaded project with a recorded plate. For other projects, import the sliced Revision and select its plate.
- choose upload only, send and start, or queue. The Queue map connects each queued Revision to its routing rule and assigned printer. A job that waits names its printer and says whether it is offline or busy. One without a printer yet shows how many it can use; select the job, or a printer, to see those possible routes. Drag its output port to another printer, or select the job and choose **Edit routing**, then **Save job**. Printer nodes show reported progress and time remaining during a print. Select a printer to inspect its current job and next job. Switch to **Table** for a list of printers and routing holds; the queue opens in the view you chose last.
- pause, resume, and cancel controls
- [light, speed, start options and the memory card](#light-speed-start-options-and-memory-card),
  implemented, not tested on a printer
- record externally-started jobs with the task, subtask, project, profile,
  plate, layer, nozzle, and G-code identity fields the printer actually reports.
  An invalid plate or layer counter leaves the last valid reading for that
  print intact. A new print starts with its own readings. A nozzle diameter
  must be a positive, finite number to appear in the tool and print details.
- best-effort archive of an external G-code or project 3MF while it remains in
  the printer's FTPS cache; the history labels whether the exact artifact was
  archived or only printer-reported metadata is available

### Bambu Lab models

PrintStash finds the model by the first three characters of the serial number.
No model has an entry in the [Hardware Validation Log](#hardware-validation-log)
yet, so this table says what PrintStash does, not what a printer was seen doing.

| Model | Serial starts with | Start a print | File address in the start | Feed assignment | Built-in camera |
| --- | --- | --- | --- | --- | --- |
| X1 Carbon | 00M | Yes | `file:///sdcard/cache/` | Yes | go2rtc |
| X1 | 00W | Yes | `file:///sdcard/cache/` | Yes | go2rtc |
| X1E | 03W | Yes | `file:///sdcard/cache/` | Yes | go2rtc |
| P1P | 01S | Yes | `file:///sdcard/cache/` | Yes | Bambu chamber |
| P1S | 01P | Yes | `file:///sdcard/cache/` | Yes | Bambu chamber |
| A1 mini | 030 | Yes | `file:///sdcard/cache/` | Yes | Bambu chamber |
| A1 | 039 | Yes | `file:///sdcard/cache/` | Yes | Bambu chamber |
| A2L | 26A | Yes | `file:///sdcard/cache/` | No | Bambu chamber |
| P2S | 22E | Yes | `ftp:///cache/` | Yes | go2rtc |
| H2S | 093 | Yes | `ftp:///cache/` | Yes | go2rtc |
| H2D | 094 | No, several nozzles | | No | go2rtc |
| H2D Pro | 239 | No, several nozzles | | No | go2rtc |
| H2C | 31B | No, several nozzles | | No | go2rtc |
| X2D | 20P | No, several nozzles | | No | go2rtc |
| H3C | 32X | No, several nozzles | | No | go2rtc |
| P3C | 331 | No, several nozzles | | No | go2rtc |
| Any other | | No, unknown model | | No | Bambu chamber, if it answers |

The address applies to sliced projects. Public sources disagree about the one
the A2L expects. A model that cannot start a print can still be watched, receive
files, pause and cancel. A start is refused before any file is uploaded.

Safety rules:

- Status needs only the access code. On firmware that restricts local write
  commands, printing also needs LAN Only and Developer Mode on the printer.
  They disconnect it from Bambu Cloud and Bambu Handy. PrintStash does not sign
  commands. Record the firmware and network mode with a validation result. [Bambu Lab security white paper](https://cdn1.bambulab.com/trust-center/file/bambulab-security-whitepaper-en.pdf#page=15)
- All PrintStash dispatch paths share a per-printer lease. Before publishing
  a start command, the Bambu client requests a fresh report on the same
  connection. `PREPARE`, `SLICING`, active prints, and pauses block a start.
  The start connection closes on disconnect and does not reconnect or replay
  a command awaiting acknowledgment.
- A printer can acknowledge a start and give no result. PrintStash then asks for
  a new report. If the printer runs this start, the job continues. If it shows
  the same idle run as before, the job fails as not accepted. In every other case
  the outcome is unknown.
- When a queued start is refused for missing permission or not accepted, that job
  fails and routing to the printer pauses with the reason. Turn on LAN Only and
  Developer Mode, choose **Resume routing**, then retry the job. To print without
  them, [send the file and start it at the printer](#send-a-file-and-start-it-at-the-printer).
- A print cancelled at the printer is recorded as cancelled. The printer can report
  a failure first and name the cancellation seconds later, so PrintStash waits up
  to 20 seconds before it records a failure that has no error code. A failure with
  a code is recorded at once.
- If the start outcome is unknown, the job retains the lease. A matching
  subtask report from the same printer within 30 minutes can recover a project
  print. Otherwise use **Resolve print outcome** in the queue's Recent view.
  Check the printer, then report **Printed** or **Did not print**.
- **Upload from library** transfers the file. Choose **Start** in Files or select
  **Start print immediately** in the send dialog to run it.
- Upload and start have no entry in the [Hardware Validation Log](#hardware-validation-log) yet. Supervise the first
  print on a new printer or firmware.

### Send a file and start it at the printer

A printer without Developer Mode refuses a start from PrintStash. It can still
take the file, and you start it on the printer's screen. This was not tried on a
printer.

1. Open **Send** on a sliced file and leave **Start after upload** off, or choose
   **Files → Upload from library** on the printer page. The printer must be idle.
2. On the printer's screen, open the files of the memory card or USB drive, then
   the `cache` folder, and start the file. The name is the Library name without
   spaces, the plate, and a marker such as `__vault-f12-3fa9c1d20b77`.

P2S and H2 printers need a USB drive for this. If the file is not listed, open the
file list again, or take the card out and put it back.

PrintStash reports the file as sent, never as started. The file holds no queue
place, bed or spool. When the printer reports the print, PrintStash reads the
marker and digest in the name and records a print started at the printer, of the
revision you sent. A file renamed on the card stays an external print of unknown
file. So does a print of a titled project on an X or H printer when PrintStash was
not connected as it began. X and H printers name the plate. P1 and A1 printers
may not, and the plate then stays unknown.

A file is published on the card only when its size is right. A full card or a lost
connection gives an error, and PrintStash removes the unfinished part when the
printer allows it. Sending the same plate again replaces the file.

Sources agree less than the text above suggests, so check your own printer first:

| Printer | File transfer with Developer Mode off | Source |
| --- | --- | --- |
| A1 | Upload works, and the file was then started from Bambu Handy | [Test by a client's author](https://github.com/Hustilin-Y/bambu-mcp/pull/11) |
| P1S 01.10.00.00 | Upload works and reads back identical | [Validation notes](https://github.com/danielyaa5/bambu-headless/blob/main/docs/validation.md) |
| H2D | Upload works and reads back identical | The same validation notes |
| X1 Carbon | Listing and download work with LAN Only off. Upload was not tried | [Owner's report](https://github.com/LordEisenfaust/bambu-twitch-liveview/issues/13#issuecomment-7385752223) |
| P1 and A1 series | The access code is enough, LAN Only is not needed. New files can stay unlisted until the card is put back | [Owners' thread](https://forum.bambulab.com/t/we-can-now-connect-to-ftp-on-the-p1-and-a1-series/6464) |
| P2S and H2 series | Only the USB drive can be written. Without one every upload is refused | [H2 report](https://github.com/maziggy/bambuddy/issues/2762), [P2S report](https://github.com/gccammelli/pandy/issues/47) |
| A2L | Uploads can stop with an error after 128 KB | [Report to Bambu Lab](https://github.com/bambulab/BambuStudio/issues/13718) |
| X1, X1E, P1P, A1 mini, X2D, H2C | No report found of an upload with Developer Mode off | |

Bambu Lab says the opposite: its wiki describes FTP as [opened by Developer
Mode](https://wiki.bambulab.com/en/knowledge-sharing/enable-developer-mode) and
lists port 990 [for LAN mode](https://wiki.bambulab.com/en/general/printer-network-ports).
Owners' tests contradict it for the models above. Firmware can change this at any
time.

### Light, speed, start options and memory card

Everything in this section is implemented, not tested on a printer. It was built
against an emulator from public descriptions of the protocol. Stay next to the
printer the first time you use each one.

| Action | Where | When PrintStash sends it | Status |
| --- | --- | --- | --- |
| Turn each chamber light on or off | Printer page, **Status** | The printer reports the light | Implemented, not tested on a printer |
| Set the speed to Silent, Standard, Sport or Ludicrous | Printer page, **Status** | During a print or a pause | Implemented, not tested on a printer |
| Pause, resume, cancel | Printer page, **Status** | During a print or a pause | Implemented, not tested on a printer |
| Choose start options | Prepare print, Add to queue, **Files → Start** | With the start | Implemented, not tested on a printer |
| Assign feeds of an AMS 2 Pro | The same dialogs | With the start | Implemented, not tested on a printer |
| List and download prints and videos | **Files → Memory card** | At any time | Implemented, not tested on a printer |
| Delete a file | **Files** | While the printer is idle | Implemented, not tested on a printer |

Before each command or deletion PrintStash asks the printer for a new report. A
command follows on the same connection, a deletion over FTPS. Without a report, or with a state it does not know, it sends
nothing and says so. It also sends nothing when the printer already shows what
you asked for. Each command is sent once. If the printer does not confirm it,
the outcome is unknown: look at the printer before you try again.

Without Developer Mode the controls of the print stay visible, closed, and say
why. The light stays open: PrintStash sends its command and the printer accepts it
or not. If nothing confirms the change, PrintStash says so. Firmware that does not
report Developer Mode accepts or refuses each command itself.

A printer that reports two chamber lights, as the H2 series does, has one switch
for each. That the light works without Developer Mode comes from public descriptions
of the protocol and was not tried on a printer.

**Start options.** Each option is **Printer decides**, **On** or **Off**.
**Printer decides** sends nothing about it. The dialogs offer options only for a
sliced project on a printer you choose yourself. With several printers they offer
the options that all of them support. A queued job keeps its options and loses
those that its new printer does not support.

| Printer | Bed leveling | Timelapse video | Flow calibration | First layer inspection |
| --- | --- | --- | --- | --- |
| X1, X1 Carbon, X1E | Yes | Yes | Yes | Yes |
| A1, A1 mini, P2S, H2S | Yes | Yes | Yes | No |
| P1P, P1S, A2L | Yes | Yes | No | No |

**Memory card.** A printer administrator can open the timelapse folder, the model
folder and the top folder. PrintStash reads a folder when you open it and lists
only prints and videos directly in it, at most 1,000. It never opens another folder by path.
Prints outside `/cache` can be downloaded and deleted, not started. A deletion
needs a confirmation. It is refused if the file changed after you saw the list.

**Save a timelapse.** In the printer’s history, select a completed run and open
**Timelapse**. Check the run number and time. Download a candidate to inspect
it if needed, then choose **Attach**. Printer administrators can save one MP4
or AVI up to 512 MiB per run. Wait for the recording to finish first. A changed
file or interrupted transfer requires a new selection.

Open **Timelapse** again to download the saved copy even without the card.
Only printer administrators can access it. **Remove copy** lets you correct a
selection and leaves the original on the card. Otherwise the copy stays until
the print is permanently deleted. Attaching a video never starts recording.

H2, P2S and X2D printers can store files in their internal memory. PrintStash
reads only what the printer offers over FTPS, so those files may not appear.

API clients send `POST /api/v1/printers/{printer_id}/light` with
`{"light": "chamber", "on": true}` (`chamber_2` is the second light),
`POST /api/v1/printers/{printer_id}/speed-profile` with `{"profile": "silent"}`,
and `start_options` such as `{"timelapse": true}` with a start or a queued job.
`GET /api/v1/printers/{printer_id}/card/{folder}` lists `root`, `models` or
`timelapse`. Its `delete_etag` goes in the `If-Match` header of the `DELETE`
request for the same folder and `name`.

### Assign feeds to a sliced plate

Select the plate and a printer. Prepare print, Send, queue edit, and Start from
Files show the filaments used by that plate. For a multicolor plate on a printer
reporting an AMS, confirm a physical feed for every used filament. For a
single-filament plate, **Printer chooses** keeps firmware-selected behavior.
Queue assignments pin the job to its printer. After changing the destination,
review the feed selections before resuming the job.

PrintStash checks the saved material and color against the fresh report before
starting. A queued job is held if a feed is missing, empty, changed, or unknown.
Edit that job to confirm new choices. A different tray UUID with the same
material and color can start and appears in job detail as **Spool replaced**.

Feed assignment uses unsigned LAN commands and requires **LAN Only** and
**Developer Mode**. Signed control on restricted firmware is outside this
integration. The following matrix describes the implemented wire format.
Physical firmware validation is pending.

| Printer or feed | Feed assignment |
| --- | --- |
| A1, A1 mini | AMS lite, AMS 2 Pro and external spool |
| P1P, P1S, X1, X1 Carbon, X1E | Standard AMS, AMS 2 Pro and external spool |
| P2S, H2S | AMS 2 Pro, standard AMS and external spool |
| H2D, H2D Pro, H2C, X2D, A2L and other models | `feed_mapping_unsupported` |
| AMS HT, rack systems and any other AMS outside units A to D | Cannot be assigned |

A connected AMS HT does not stop a multicolor plate whose filaments all come from
normal trays. This is implemented, not tried on a printer: PrintStash assumes that
the numbers of units A to D stay the same beside an AMS HT. Watch the first layers.
With only an AMS HT connected, a plate can use one filament, which the printer
chooses. A plate with several filaments is refused with `feed_mapping_unsupported`.

For a completed sliced 3MF, Statistics uses the weight and filament cost
for the selected plate. If the plate has no total weight, PrintStash can
add up its filament requirements when every used filament has a weight.
For a project started outside PrintStash, the printer must identify the
plate and the archived project's plate estimates must be ready when the
print finishes. A missing plate never borrows another plate's figures.

Per-filament grams come from slicer estimates. When the start and terminal
reports include RFID percentages for the same spool, the job details show
the change in remaining percentage points as printer-estimated usage.

Not supported:

- browsing memory card folders other than `/cache` and the three named above, or
  the printer's internal memory
- manual homing, jogging, filament feed/retract, heater targets, or fan and flow
  tuning through PrintStash
- measured filament consumption
- cloud printer control

When a Bambu report has no usable task, subtask or project ID (missing or `0`),
PrintStash matches the filename to an identityless external job on that printer.
Repeated terminal reports reuse the recorded history, including after restart.
An observed new printing or paused run creates a new row after the previous run
finished. When the printer reports the run's start (`gcode_start_time`), a
terminal report with a different start is a reprint finished while PrintStash
was disconnected and becomes its own row. Without that start, such a reprint
cannot be distinguished from the previous completion. Typed external-job
identities are never replaced by this filename fallback. Existing duplicate
history is not automatically merged.

External-job recovery is deliberately evidence-based. MQTT does not provide a
complete slicer profile, so PrintStash never invents scale, orientation, wall,
infill, or support settings. Cache entries can disappear before retrieval, and
cloud-originated jobs may not expose a LAN path at all; those jobs remain useful
metadata-only history. FTPS cache capture is bounded by
`VAULT_BAMBU_EXTERNAL_CAPTURE_MAX_MB` (256 MiB by default; `0` disables it). Bambu's
FTPS endpoint uses a device-local self-signed certificate, so the stored SHA-256
proves the captured bytes stay unchanged after ingestion, not the authenticity
of their transport.

The API exposes this through provider capabilities and diagnostics. The UI
disables unsupported actions.

## PrusaLink

PrintStash connects directly to PrusaLink on the local network; it does not
send printer credentials or jobs through Prusa Connect cloud. Supported:

- HTTP Digest username/password authentication on modern PrusaLink
- legacy `X-Api-Key` authentication
- storage discovery across Raspberry Pi (`/local` or `/sdcard`) and Buddy
  firmware (`/usb`) layouts, including Core One
- polled printer/job status and temperatures
- streamed Vault upload and explicit start for plain-text G-code and validated
  PrusaSlicer binary G-code (`.bgcode`)
- remote G-code inventory and deletion
- pause, resume, and cancel controls

When local slicer weights are unavailable, Statistics can use the estimated
grams in the job's file metadata from PrusaLink. PrintStash uses the total
or, if absent, the sum of a complete set of per-tool weights. This also
works for prints started on the printer. Some firmware and file formats
omit this metadata. A new job ID clears the previous estimate even if the
filename stays the same.

Raw G-code commands and measured filament consumption are not supported.
PrusaLink's job ID tells a reprint finished while PrintStash was disconnected
apart from the previous run of the same file. PrusaLink keeps no job history, so
a run that starts and ends while PrintStash is away is not recorded. It also
forgets the job the moment a print ends, and then shows only Finished, Stopped
or Error. PrintStash can tell which job that was only if it was watching, or if
it lost sight of its one open job for less than five minutes, too short for
another print. Any other end reads as **Print outcome unknown**, not as a failed
print. A Raspberry Pi shows the result for about eleven seconds, Prusa's own
firmware until someone dismisses it.

An error at the printer without a job ends the print that was running as failed.
An error that still names a job decides nothing, because the firmware also gives
that answer for a state it does not know. Not tried on a printer.

PrusaLink does not say which tool or MMU slot is printing. The temperature of a
multi-tool XL is that of its active tool.
BGCODE is validated locally before transfer, keeps its `.bgcode` suffix, and is
uploaded as `application/octet-stream`; upload never implies start. Other
providers remain plain-text-only until their capability contract declares
otherwise. The integrated [BGCODE v1 toolpath preview](bgcode-preview.md)
converts a temporary copy; downloads and printer uploads retain the original bytes.
Physical-printer coverage is still expanding, so supervise first prints after
adding or updating a PrusaLink device.

## OctoPrint

PrintStash connects to an OctoPrint/OctoPi instance on the local network
using an `X-Api-Key`. Supported:

- pushed printer/job status and temperatures over OctoPrint's socket, falling
  back to polling where the socket is unavailable
- G-code upload and explicit start of an existing file
- G-code inventory and deletion on OctoPrint's local storage
- pause, resume, and cancel controls
- print history from each file's latest run

Raw G-code commands and measured filament consumption are not supported.
The socket reports OctoPrint's brief cancelling state and its print-done,
cancelled and failed events, so a cancelled print is recorded as cancelled.

The printer can still be moving when OctoPrint reports that a file finished.
PrintStash records the completion once and waits for the printer to become
available before starting another job. After a reconnect, the `finishing`
flag identifies these last moves. If the server omits that flag and the
connection missed the completion event, the same print can appear twice.

OctoPrint keeps only the latest run of each file and counts a cancel as a
failure, so history recovers at most one run per file, as completed or failed.
A failed print shows a reason only when OctoPrint gives an error text.
Physical-printer coverage is still expanding, so supervise first prints after
adding or updating an OctoPrint device.

## Elegoo Neptune 4 family

Neptune 4, 4 Pro, 4 Plus, and 4 Max use the Moonraker provider through a
dedicated setup preset. This intentionally avoids a second implementation of
the same Klipper/Moonraker protocol. PrintStash does not install or update
Elegoo firmware and sends no vendor-specific maintenance macros.

Other Elegoo families are not implied by this Neptune preset; native Centauri
support is documented separately below.

## Elegoo Centauri Carbon

- Original Centauri Carbon: local SDCP v3 over WebSocket port 3030; no
  authentication. Saving the mainboard ID is needed for reliable command paths:
  firmware announcements become intermittent while idle and may be absent while
  idle, paused, or errored. HTTP upload itself does not use the ID.
- Centauri Carbon 2: authenticated local MQTT on port 1883. Enable **LAN Only**
  in printer network settings and enter the access code shown by the printer.
- Both models: live status, temperatures, progress, upload, start of a file
  already on printer storage, pause, resume, and cancel.
- Upload runs over plain HTTP (CC1: chunked multipart POST, 1 MiB chunks; CC2:
  chunked PUT with `Content-Range`), independent of the SDCP/MQTT control
  channel used for status and print control.

If the start reply is lost, PrintStash keeps the printer reserved. A Carbon
reply must include the integer `0` in `Ack` to confirm a start.
Right after an upload the printer can answer that it cannot find the file
(`Ack` `2` on the Carbon, error `1021` on the Carbon 2, both named in Elegoo's
own SDK). Nothing began, so PrintStash checks that the printer is still free and
asks again, up to five more times two seconds apart. After that the job fails
with that reason, and you can retry it. This wait has not been tried on a printer.

Any other unexpected acknowledgement leaves the outcome uncertain. Check the
printer before using **Resolve print outcome** in the queue’s **Recent**
view. An idle printer may already have finished the print.

A Carbon that levels the bed first can take about eight minutes before it names
the file it prints. PrintStash shows it as printing and keeps the job it sent.

The Carbon 2 ends a failed and a cancelled print with the same step.
PrintStash reads the state of the print itself to record the first as failed.
If the step arrives first, PrintStash waits up to two seconds for that state and
then records a cancelled print.
While the Carbon 2 changes filament during a print, the print stays shown as
printing. Loading or unloading filament from the printer's menu keeps queued
prints waiting until it ends.

Both models accept few connections at once: a Carbon refuses the sixth, and
owners report between two and four for a Carbon 2. The Elegoo app, the slicer and
other tools count too. PrintStash keeps one connection open to follow the printer.
Pause, resume, cancel, status checks and most history reads go over that same
connection while the printer is heard on it. If it is down, each of them opens its
own. Uploading and starting a print always open a second one, so they need room for
one more client. So do a history read as PrintStash connects, a camera on the
printer, and jobs when the worker runs in another process.

A pause, resume or cancel is sent once. If its answer is lost, or a Carbon answers
with anything but success, PrintStash says that the command is unconfirmed. Look at
the printer before you press again.

When the printer has no room, PrintStash reports a connection error and sends
nothing. Close another client, or restart the printer if the error stays. None of
this has been tried on a printer by this project.

The printer page says what the printer does inside a print: homing, levelling the
bed, heating, and on a Carbon 2 also loading or unloading filament. When a print
stops, it shows the fault in words with Elegoo's code, and a notice for a paused
print names it, unless the pause was sent from PrintStash. A code that Elegoo does
not explain shows as a fault with its number. A worn air filter (`109`) shows under **Maintenance**. Some things differ:

- Elegoo also uses `109` for filament that ran out on a Carbon 2 without a Canvas.
  PrintStash reads it that way when the print stopped and the sensor in the tool head
  sees no filament.
- A Carbon 2 also raises `1211`, filament ran out, while a Canvas changes colour
  by itself. PrintStash shows it only when the print is paused or has ended.
- Elegoo gives its codes no severity. PrintStash shows the two about its cloud
  (`2002`, `2003`) as a notice, because they stop no local print.
- The Carbon only gives the number of its last print error, of which Elegoo
  explains five: a damaged or unreadable file, and a file for another printer. The
  codes on its screen are not in the status that PrintStash reads.
- Elegoo's own sources disagree about the Carbon's steps `23` to `26`, so they show
  no step.

None of this has been tried on a printer.

Both models keep a task history. PrintStash reads it only while the printer is
not printing (CC1: SDCP commands 320 and 321; CC2: method 1036), and each
task's ID tells a reprint apart from the previous run.

Both report chamber temperature, part cooling, current layer and remaining
time when available. The original Carbon can also report total layers and
its selected speed override. Carbon 2 uses the remaining seconds supplied
in the status response. PrintStash leaves the layer total and speed override
blank when the device supplies no reliable values.

File inventory/deletion, raw G-code, and measured consumption are not
advertised. Original Carbon file-list probes can terminate
its printer daemon when sent with an empty payload, so PrintStash never sends
them. The Carbon 2 does answer its documented file-list request: other projects
published replies from firmware 02.01.00.00. PrintStash does not use that
request yet, so it cannot show the files on a Carbon 2.

Upload is advertised for both models, but only CC1's path has any real-world
confirmation. A community report (PR #62) first exercised `pycentauri` 0.9.1's
`upload_cc1()` and control-enabled connection directly, then ran PrintStash
0.11.3 from source in an isolated instance against the same physical CC1. Live
status/model detection and an upload-only Vault send completed through
PrintStash's service layer, credential retrieval, capability gate, and ingest
to send path; an independent SDCP listing confirmed the file on printer
storage and the printer remained idle. Start, pause/resume/cancel, and
reconnect-while-paused were not exercised because that printer could not start
a job due to a separate hardware filament-runout fault, so this is still a
partial hardware smoke rather than a complete Validation Log entry. CC2's
upload path (`upload_cc2`, PUT with `Content-Range`) has no real-hardware report.

## Emulator sources and limits

The [manual test stack](../deploy/manual-testing/README.md#replay-native-printer-telemetry)
can replay local status changes without a printer. The testkit keeps selected
measurements, replaces identifying data and uses synthetic names, times and
credentials. A replay verifies the client against those inputs. Physical
validation is tracked [separately](#hardware-validation-log).

### Bambu Lab

`backend/tests/fakes/bambu_run.py` plays one job from start to end as a printer
reports it, and `mock_bambu.py` carries it over the emulated MQTT connection. The
messages are written for the tests, with invented values. No recording is copied.
A P1 or A1 sends one full report and then only changes. An X1, P2 or H2 repeats
everything, with the old values nothing has replaced yet.

| Behaviour | Evidence |
| --- | --- |
| Changes only, pause and stop | [P1S pause and stop](https://github.com/sirmeili/rollcall/tree/bdc8a43f5557ce0d7d29092d267a67c598921072/server/tests/printer/reports) from Bambu Studio |
| `project_file` names the next job while the state is still the old one, then `PREPARE` with the new IDs and `RUNNING` | [P1S 01.10.00.00 message logs](https://github.com/Rdiger-36/HaspelSync/issues/146) |
| `PREPARE` and `RUNNING` with the file name and no job name | [A1 01.06.00.00 log](https://github.com/maziggy/bambuddy/issues/1078) |
| The new name in a status that still says `FINISH`, for 48 to 210 seconds | H2D and H2D Pro 01.01.00.00: [first report](https://github.com/maziggy/bambuddy/issues/1078), [log with three starts](https://github.com/maziggy/bambuddy/issues/1157) |
| `PREPARE`, then `FINISH` with code `0500-4008` and no print | The same H2D Pro log. Bambu's text for the code is "Starting task failed" |
| `FINISH` to `RUNNING` without `PREPARE`, with the old layer in the first report | [H2S 01.02.00.00](https://github.com/maziggy/bambuddy/issues/3317) |
| A stop reports `FAILED` first and its code 4 to 8 seconds later, then repeats the code in every report | [H2D stop](https://github.com/persano/bamboo-network-plugin/issues/32) and [H2D 01.03.00.00 log](https://github.com/maziggy/bambuddy/issues/1078) |
| A code left from before a start is still in the first `RUNNING` reports | The H2D Pro log above |
| A start without Developer Mode is repeated with `err_code` and no `result` | [Refused start](https://github.com/hapo31/pi_wedge/issues/10). Bambu publishes no text for this code |
| `result` `FAIL` with the reason `ERROR STATE` | [Protocol notes](https://github.com/Doridian/OpenBambuAPI/issues/72) |
| A new print accepted while the state is still `FAILED` | [Protocol notes](https://github.com/Doridian/OpenBambuAPI/issues/72), and three clients that start from it: [first](https://github.com/DMontgomery40/bambu-printer-mcp/pull/133), [second](https://github.com/polimero-app/melt/pull/81), [third](https://github.com/ypMrg/omarchy-bambu-companion/issues/11). None says what happens with an active fault |
| `IDLE` with IDs of `0` and no name after a power cut | The P1S message logs above |
| A print resumed after a power cut under its file name, first paused and then running | [A1 mini 01.08.01.00 log](https://github.com/kainpl/bamdude/issues/115). The layer went on from 25 to 26. The log does not show the IDs |
| A file left on the card printed again from the start after a power cycle | [Owner's report from several A1](https://github.com/maziggy/bambuddy/issues/1542) |
| A file started on the screen of a P1 or A1 is named by its file, without IDs | [P1S report](https://github.com/vena/bambino/issues/630) and [a plain 3MF](https://github.com/maziggy/bambuddy/issues/3009) |
| A file started on the screen of an X2 or H2 is announced by a `project_file` with its address and no name. The status then shows the project's title, or the file's name without a title | [X2D research notes](https://github.com/ClusterM/open-bamboo-networking/blob/master/research/13.05-cloud-print.md) and [H2S report](https://github.com/maziggy/bambuddy/issues/1820) |
| Files sent over FTPS are in a `cache` folder on the screen | [P1S owner's observation](https://github.com/vena/bambino/issues/637) |
| A full card answers `452`, a missing drive `553` | `553` from the [H2 report](https://github.com/maziggy/bambuddy/issues/2762). `452` is the standard FTP reply, no recording |
| A start given up while the state stays the same | No recording. The simulator uses the code of the H2D Pro log |

The A1 mini follows the P1S messages, and the X1C and P2S follow the H2 ones. Only
single reports of those three were found, not a whole job. Trays, nozzles and
AMS numbers were compared with [one report per model](https://github.com/greghesp/ha-bambulab/tree/f68d1d3a58fb8f871b51065f0c412b3b0df71194/custom_components/bambu_lab/pybambu/mock_data).

### Elegoo Centauri

`backend/tests/fakes/mock_centauri.py` simulates both models for the tests. The
messages have the shape of the recordings below, with invented values. No capture
is stored.

| Behaviour | Evidence |
| --- | --- |
| Carbon status and attributes, and a printer at rest that keeps the last code without a file or task | [Read-only capture](https://github.com/TigerTag-Project/TigerTag-Studio-Manager/issues/41), firmware 1.4.49 |
| Carbon start with bed levelling, without a file name for minutes | Two owners' observations, firmware [1.4.46](https://github.com/bjan/pycentauri/issues/2) and [1.4.49](https://github.com/bjan/pycentauri/issues/2#issuecomment-5377365248) |
| Carbon refuses a sixth connection with HTTP 500 | [Owner's report](https://github.com/elegooofficial/CentauriCarbon/issues/30), firmware 1.4.49 |
| Carbon 2 messages at the end of a completed print | [Capture of one print](https://github.com/spooler-v2/spooler-v2/pull/66), firmware 02.01.01.13. The failed ending is built from the same report's description of the firmware |
| Carbon 2 registration, its refusal and the states of a print | [Protocol notes](https://github.com/danielcherubini/elegoo-homeassistant/blob/5db6c8a2c0f06f33afc750cee1b870a49e95c91a/docs/CC2_PROTOCOL.md) |
| Carbon 2 stays in its printing state while a Canvas swaps filament | [Owner's notes](https://github.com/runnane/elegoo-web/blob/8b80bbd07d3a903eece133dade1712eb7036edab/.github/lessons-learned.md), firmware 01.03.01.89. The notes also list code `1211` during a normal swap |
| Carbon answers command 324 with its Canvas, also during a print | [Owner's report](https://github.com/bjan/pycentauri/issues/2), one printer on firmware 1.4.46 and 1.4.49 |
| Carbon says in its status whether a Canvas is connected | [A client that reads it](https://github.com/spooler-v2/spooler-v2/blob/f4db9976a91dcca47b468e5536cc9f92172744fa/printers/cc1.py#L230). Only a status without a Canvas was found recorded |
| Carbon 2 pushes the whole Canvas after each change | [Published messages](https://github.com/spooler-v2/spooler-v2/tree/f4db9976a91dcca47b468e5536cc9f92172744fa), firmware 02.01.01.13 |
| Slot states 0 to 2, and the Canvas commands of both models | [Elegoo's SDK](https://github.com/ELEGOO-3D/elegoo-link/blob/ec2d2269b588608a1b9ccb4ff9627ddb758ea482/include/types/printer.h#L402) |
| Names of the steps, and the list of codes in the Carbon 2 status | [elegoo-link](https://github.com/elegooofficial/elegoo-link/tree/ec2d2269b588608a1b9ccb4ff9627ddb758ea482), Elegoo's SDK, and the [Carbon firmware source](https://github.com/elegooofficial/CentauriCarbon/tree/e5c8dac7f8689a9a45e4153b80c6a6e3617f2b26) |
| Meaning of the Carbon 2 codes | [Error page](https://wiki.elegoo.com/en/centauri-carbon-2-combo#error-code) on Elegoo's wiki, read in December 2026. It names no firmware, and has [one page](https://wiki.elegoo.com/en/centauri-carbon-2-combo/errorcode-109) and [another](https://wiki.elegoo.com/en/centauri-carbon-2-combo/errorcode109) for `109` |
| Meaning of the Carbon print errors | [SDCP V3.0.0](https://github.com/cbd-tech/SDCP-Smart-Device-Control-Protocol-V3.0.0) |

### Flashforge

Run `printstash_core_testkit.mock_flashforge` with `--trace`. For a sequence,
advance one reading with `POST /emulator/advance`. With
`--start prints`, `ignores` or `refuses` it also takes uploads and answers a
start that way. It refuses a start while it prints, and pauses, continues and
cancels through the states in the
[documented list](https://github.com/Parallel-7/flashforge-api-docs/wiki/State-Machines/885702f513425c7be378cdb3820e19b639051295).
Those answers are synthetic.

| Trace | Evidence |
| --- | --- |
| `5m`, `5m-pro`, `creator5-pro-example` | Synthetic demonstrations of the local status format |
| `ad5x-station`, `creator5-station` | Synthetic material stations. The `ad5x-station` sequence loads four slots, then leaves one empty and one undescribed, then disconnects the station. The shape follows the [AD5X](https://github.com/relayforge-ai/peoples-slicer/blob/942cdcfb04ad88c15dbcbdaa8de80e62883e6a5a/fixtures/ad5x/detail_response.json) and [Creator 5](https://github.com/fbechevarria/Forge/blob/09f28dd9e2a34fbd58c2aaf82bd09948d7d216ef/tools/phase0/creator5_detail_sample.json) recordings |
| `5m-start`, `5m-pro-ready` | Reconstructed [start observation](https://github.com/KeganHollern/waybar-flashforge/blob/26dfc4aa025d9e2033014e99d83132d9828d7208/README.md#L48-L59) and partial [Pro idle response](https://github.com/nvs161023/tridi-project/blob/788e1629c58b60e8e6f0defbfcf11f33c07c563f/PROJECT.md#L8623-L8637) |
| `ad5x`, `ad5x-finish` | [Running job](https://github.com/relayforge-ai/peoples-slicer/blob/942cdcfb04ad88c15dbcbdaa8de80e62883e6a5a/fixtures/ad5x/detail_response.json) and [paired printing and completion readings](https://github.com/tombanbury-cyber/hass_flashforge/blob/c8b4abed9b0059bd05f42b745342a4d7e8560c99/tests/http_response.py#L132-L268) with the same estimated weight |
| `creator5-printing`, `creator5` | Separate [printing](https://github.com/fisromildojr/favo3d_vigia/blob/977fa18ac3aa23975bdb5a7bc2d0d185d0d95a9d/tests/captures/creator5_api.json) and [completed](https://github.com/fbechevarria/Forge/blob/09f28dd9e2a34fbd58c2aaf82bd09948d7d216ef/tools/phase0/creator5_detail_sample.json) samples with four toolheads |
| `creator5-pro` | [Owner's tool change and cancellation sequence](https://github.com/danm1989/spoolio-orcaslicer/issues/25#issuecomment-8047561128) |

### PrusaLink

`printstash_core_testkit.mock_prusalink` plays the two programs called PrusaLink.
`--storage-path /usb` is the one in Prusa's firmware for the MINI, MK3.5, MK3.9,
MK4, XL and CORE One. `/local` is the one on a Raspberry Pi. All its values are
synthetic.

| Behaviour | Evidence |
| --- | --- |
| Printing, with a job in both answers | [CORE One with MMU3](https://github.com/sargonas/filabridge/issues/36), [CORE One](https://github.com/pubeldev/prusa_exporter/issues/114), [MINI+ 6.4.0](https://github.com/prusa3d/Prusa-Firmware-Buddy/issues/5217) |
| Finished and stopped, without a job | The same CORE One and MINI+ reports |
| Attention, with the job called paused and a refused resume | [CORE One 6.4.0](https://github.com/prusa3d/Prusa-Firmware-Buddy/issues/5488) |
| Short and full file names | The CORE One reports, and [the firmware's job answer](https://github.com/prusa3d/Prusa-Firmware-Buddy/blob/cf37f497cc034886fbd0d87f95111f624ae99c1c/lib/WUI/link_content/basic_gets.cpp#L392-L463) |
| Folders without their content, refusals and login prompts | The [firmware's API](https://github.com/prusa3d/Prusa-Firmware-Buddy/blob/cf37f497cc034886fbd0d87f95111f624ae99c1c/lib/WUI/link_content/prusa_link_api_v1.cpp) and [file answers](https://github.com/prusa3d/Prusa-Firmware-Buddy/blob/cf37f497cc034886fbd0d87f95111f624ae99c1c/lib/WUI/nhttp/file_info.cpp#L232-L263) |
| Raspberry Pi answers and announcements | [PrusaLink's job answer](https://github.com/prusa3d/Prusa-Link/blob/f9c30a56109688ed5669c430b9dd2a595d57adf9/prusa/link/web/main.py#L566-L603), [file answers](https://github.com/prusa3d/Prusa-Link/blob/f9c30a56109688ed5669c430b9dd2a595d57adf9/prusa/link/web/files.py) and [announcements](https://github.com/prusa3d/Prusa-Link/blob/f9c30a56109688ed5669c430b9dd2a595d57adf9/prusa/link/service_discovery.py) |

No recording was found for the MK4, MK3.9 or XL, nor for a Raspberry Pi. Their
behaviour comes from the source alone. The emulator does not simulate a running
transfer, an expired login or an unplugged USB drive.

### OctoPrint

`printstash_core_testkit.mock_octoprint` answers requests and pushes states and
print events over the socket. `app.state.link` disconnects its printer. All its
values are synthetic.

| Behaviour | Evidence |
| --- | --- |
| State texts and flags, with the printer off or in error | [Three recorded states](https://community.octoprint.org/t/how-do-i-interpret-printer-state-string-in-my-plugin/16128) and [OctoPrint 1.11.3](https://github.com/OctoPrint/OctoPrint/blob/1.11.3/src/octoprint/printer/standard.py) |
| `409` from `/api/printer` while the printer is off | [Printer API](https://github.com/OctoPrint/OctoPrint/blob/1.11.3/src/octoprint/server/api/printer.py) |
| The job after a print, a cancel or a lost connection | [Printer state](https://github.com/OctoPrint/OctoPrint/blob/1.11.3/src/octoprint/printer/standard.py) and [job API](https://github.com/OctoPrint/OctoPrint/blob/1.11.3/src/octoprint/server/api/job.py) |
| Push messages and login | [Push socket](https://github.com/OctoPrint/OctoPrint/blob/1.11.3/src/octoprint/server/util/sockjs.py) |

No recording was found of Klipper behind OctoPrint, of a printer with several tools
or of a plugin that changes these answers.

### Announcements

The Bambu Lab packet follows [published captures](https://gist.github.com/Alex-Schaefer/72a9e2491a42da2ef99fb87601955cc3).
PrusaLink's services on a Raspberry Pi follow its source. The Prusa printer follows
the [firmware source](https://github.com/prusa3d/Prusa-Firmware-Buddy/blob/cf37f497cc034886fbd0d87f95111f624ae99c1c/lib/WUI/mdns/mdns.c), whose
responder ignores a question from an ordinary port unless it comes alone, and
describes the service without any field. The Prusa Connect server follows its
[announcement](https://github.com/prusa3d/prusa-connect/blob/34c5a2f4e18190470ebcb434b6a689e392c9c2a1/internal/discovery/announcer.go). Published answers of a Centauri Carbon 2
were not found again for this comparison.

### Creality

Run `printstash_core_testkit.mock_creality` with `--trace`. The client reads
the initial WebSocket greeting and subsequent changes. It sends only the answer
to a heartbeat and, while the printer is idle, a request for its history. The HTTP advance endpoint controls the emulator. `--heartbeat 5`
drops a connection that leaves a heartbeat unanswered, `--file PATH` lets it list
and start a file, and `--cfs` connects a CFS that describes its slots when asked.
`--history` lists a finished, a stopped and an unresolved print. Those four are synthetic. The shape of the CFS answer follows the
[K2 Pro recording](https://github.com/pumpCurry/3dpmon/blob/5e5e69daf0b06c6dc35b4e74a2a412dc02914e42/tests/fixtures/printers/k2-pro-cfs/events.ndjson),
firmware 1.0.0, and a
[sample with several units](https://github.com/bloodf/crealitycontrol/blob/d202650a03f6cf221c6298ef29d56904d753362c/tests/fixtures/multi_cfs_sample.json).
How a slot without a color reads follows
[Creality's slicer](https://github.com/CrealityOfficial/CrealityPrint/blob/1db0d6476cf7d2d79323806cea806fb04f306c6b/src/slic3r/GUI/print_manage/PrinterBoxFilamentPanel.cpp).
Every client receives every message, including file lists it did not ask for, as in
the [K3 recordings](https://github.com/HoffmanEngineering/printlog-bridge/issues/87).
A start gets no reply and shows as state 9 first, as in the K2 Pro recording. A
pause, resume or stop shows state 6, 8 or 7 before its result, as in the
[K2 recordings](https://github.com/sairaph/creality-k2-mcp/tree/25f789cc64b077db30c93f1742c44c9565b8585e/internal/printerstate/testdata).

| Trace | Evidence |
| --- | --- |
| `start`, `finish`, `runout`, `cancel` | Reduced [K1C startup](https://github.com/3dg1luk43/ha_creality_ws/blob/58c00818e8303a0d636bd05929cad215aed9ccb3/tools/tests/fixtures/k1c_print_start.jsonl), [completion](https://github.com/3dg1luk43/ha_creality_ws/blob/58c00818e8303a0d636bd05929cad215aed9ccb3/tools/tests/fixtures/k1c_print_end.jsonl), [filament runout](https://github.com/3dg1luk43/ha_creality_ws/blob/58c00818e8303a0d636bd05929cad215aed9ccb3/tools/tests/fixtures/k1c_runout.jsonl) and [self-test cancellation](https://github.com/3dg1luk43/ha_creality_ws/blob/58c00818e8303a0d636bd05929cad215aed9ccb3/tools/tests/fixtures/k1c_cancel_during_self_test.jsonl) |
| `k1-max`, `k2-pro` | [K1 Max greeting and changes](https://github.com/pumpCurry/3dpmon/blob/5e5e69daf0b06c6dc35b4e74a2a412dc02914e42/tests/fixtures/printers/k1-max/device-b/events.ndjson) and [K2 Pro split start](https://github.com/pumpCurry/3dpmon/blob/5e5e69daf0b06c6dc35b4e74a2a412dc02914e42/tests/fixtures/printers/k2-pro-cfs/scenarios/benchy-print-command/events.ndjson) |
| `k2`, `k2-plus` | [K2 start and stop](https://github.com/sairaph/creality-k2-mcp/blob/25f789cc64b077db30c93f1742c44c9565b8585e/internal/printerstate/testdata/ws9999_screen_start_stop_20261006.jsonl) and [K2 Plus readings](https://github.com/DaviBe92/k2-websocket-re/blob/bc33fd2bdf4d8564907bbdc5da3fa16c3c4362de/readme.md) |
| `k1`, `ender-ke`, `hi` | Selected fields from [K1 and Ender diagnostics](https://github.com/3dg1luk43/ha_creality_ws/issues/47) and the [Hi diagnostic](https://github.com/user-attachments/files/24818923/CREALITY.DIAGNOSTIC.DATA.json). These are snapshots. |
| `k3` | [K3 completion sequence](https://github.com/user-attachments/files/34208660/k3-print-finish.json) including a progress reversal and terminal counters |

| Print history | Evidence |
| --- | --- |
| Request and list of entries | [K2 Pro recording](https://github.com/pumpCurry/3dpmon/blob/5e5e69daf0b06c6dc35b4e74a2a412dc02914e42/tests/fixtures/printers/k2-pro-cfs/scenarios/benchy-print-command/events.ndjson), where an idle printer answers and requests sent during a print get no answer |
| Finished and stopped prints, zeros while one is running, 50 entries | [K1 family diagnostic](https://github.com/3dg1luk43/ha_creality_ws/issues/33) |
| Meaning and units of the start, time used, filament and result | [Filament tracker](https://github.com/Anto5314/filament-tracker), which records result `0` as stopped |

No history answer was found from a K3, a Hi or an Ender-3 V3 KE, nor one that
tells a cancel from a failure or says whether the time used includes pauses.

### Duet, UltiMaker and Raise3D

- **Duet** uses an [MB6HC idle sample](https://github.com/DanalEstes/DuetWebAPI/issues/2#issuecomment-750845479)
  and synthetic job transitions based on the [DSF API](https://github.com/Duet3D/DuetSoftwareFramework/blob/7ad51f2c58c0e12537bd7ccac228b59303e70f2d/OpenAPI.yaml).
  The status after a print has the shape of a [DSF 3.4.1 capture](https://forum.duet3d.com/post/290039).
  The answers to M32, M25 and M0 follow console logs of a [good start](https://forum.duet3d.com/post/365451),
  a [pause](https://forum.duet3d.com/post/335096) and a [refused cancellation](https://forum.duet3d.com/post/216319).
- **UltiMaker** combines [printing counters](https://github.com/helloingob/Ultimaster/blob/231090a155db6502307087f02341c5ce033344f1/Ultimaster-API/src/test/resources/de/fhl/ultimaster/api/v1/response/print_job/PrintJobGetLive.json) with synthetic
  temperatures. Cleanup uses [a separate observation](https://github.com/Ultimaker/Cura/issues/1110#issuecomment-332885291).
  The optional history replay preserves the elapsed and estimated seconds
  from [four finished runs](https://github.com/helloingob/Ultimaster/blob/231090a155db6502307087f02341c5ce033344f1/Ultimaster-API/src/test/resources/de/fhl/ultimaster/api/v1/response/history/print_jobs/HistoryPrintJobsGetLive.json). The failure, cancellation
  and unresolved history records are synthetic. Pause, resume and abort take the
  object that [Cura 4.0](https://github.com/Ultimaker/Cura/blob/00e22d6c112bb5e750d115876b9b4d1cdc777c44/plugins/UM3NetworkPrinting/src/LegacyUM3PrinterOutputController.py#L32-L34)
  sent. The [published schema](https://gist.github.com/SimonIT/ea672554e9d642b517202125b10d3b37)
  shows a bare string instead, which owners report as refused. It also lists who can
  start a pause: the file, the display, the flow sensor, the printer or an app. It
  names no firmware, and no answer from a printer was found.
- **Raise3D** uses [a published running job and heater readings](https://github.com/ptro46/kore.io.raise3d/blob/c37ac8620e999322f870a335312ba8e8e61ecc40/README.md)
  and the [RaiseTouch login format](https://github.com/Cobular/Raise3d/blob/ce54c696db85f74533bf6aa6b0ca93ff46d7c6f7/raise3d-client/docs/user/user.md). Pause, completion,
  stop and expired-session transitions are synthetic. Refusals and the busy state
  after a control follow the [published job calls](https://github.com/Cobular/Raise3d/blob/ce54c696db85f74533bf6aa6b0ca93ff46d7c6f7/raise3d-client/docs/job/set_job.md).
  Its [job list](https://github.com/Cobular/Raise3d/blob/ce54c696db85f74533bf6aa6b0ca93ff46d7c6f7/raise3d-client/docs/job/create_job.md)
  names files and job IDs, and the [job details](https://github.com/Cobular/Raise3d/blob/ce54c696db85f74533bf6aa6b0ca93ff46d7c6f7/raise3d-client/docs/job/get_job_info.md)
  add the time printed. Neither says when a job started or how it ended, so
  PrintStash does not read past prints from it.

### Moonraker model profiles

Use `printstash_core_testkit.mock_printer --profile` with `creality_k2`, `snapmaker_u1`,
`sovol_sv08`, `sovol_sv08_max`, `sovol_sv06_ace`, `sovol_sv06_plus_ace` or
`sovol_zero`. The profiles use synthetic temperatures with object names
from the [U1 configuration](https://github.com/Snapmaker/u1-klipper/blob/ec74215dee209a47fcde0f5db42894fd1d4f2532/lava/printer.cfg#L614-L1198), [Sovol configurations](https://github.com/Sovol3d/SV08/blob/a60644875f8c756d20b3828c9416518b414b5491/home/sovol/printer_data/config/printer.cfg)
and the optional chamber definitions for [SV08 MAX](https://github.com/Sovol3d/SV08MAX/blob/68c28ea4ef5a81279d69c0e7d3b6433f0945192b/home/sovol/printer_data/config/chamber_hot.cfg) and
[Zero](https://github.com/Sovol3d/SOVOL-ZERO/blob/d745b00b87eab492a1917b6f16550f740fa1cffe/sovol/printer_data/config/chamber_hot.cfg). The history tests reproduce the fractional timestamps and
floating-point totals of the [SV06 ACE sample database](https://github.com/Sovol3d/SV06-ACE/blob/b8b1275a258dddbeda2ec964e4beb953ce1d6583/sovol/printer_data/database/moonraker-sql.db).

The `creality_k2` profile takes its object names from
[Creality's K2 configurations](https://github.com/CrealityOfficial/K2_Series_Klipper/tree/bc0a52078ace1e4d82995e396b38457b9f441024)
and the missing `fan` object and Spoolman component from a
[published K2 capture](https://github.com/sairaph/creality-k2-mcp/tree/25f789cc64b077db30c93f1742c44c9565b8585e/internal/moonraker/testdata).
`--start-reply` can start the print and answer 400, as
[Rinkhals](https://github.com/rinkhals-community/Rinkhals/tree/257d3f6/files/4-apps/home/rinkhals/apps/40-moonraker) does when it stops waiting.

`--station qidi_box_extras` is a QIDI Q2 with one Box. Its shape follows the
[readings of a Q2 owner](https://github.com/marcolivierarsenault/moonraker-home-assistant/pull/859),
whose firmware version is not stated. Its values are invented.

The emulator follows [Klipper](https://github.com/Klipper3d/klipper/tree/57330fa0a5b9e7d8ea73984a616f0a9f91470476/klippy)
and [Moonraker](https://github.com/Arksine/moonraker/tree/44c800f5b01becb9d98e45ce5defc83baa16139f/moonraker)
at these commits. Every value is invented, and nothing here was tried on a printer.

| Emulator scene | Observed behavior it follows |
| --- | --- |
| Always | The WebSocket reports only the fields that changed, every 0.25 seconds. A cancel drops the progress to 0 and keeps the file. A pause shows before its macro answers. History lists a print from its start, with zeros and no end. |
| `MockState.shut_down` | Klipper halts and `print_stats` goes on showing the print as paused. Only `webhooks` tells, as [a dashboard for generic Klipper](https://github.com/luke-kearney/klippyface/issues/36) and [one for the U1](https://github.com/bloodf/u1control/pull/286) report. |
| `MockState.restart_moonraker` | History ends as `server_exit` or `interrupted` while Klipper prints on, as [a K1C owner](https://github.com/Arksine/moonraker/pull/1102) found. |
| `MockState.cut_power` | Klipper and Moonraker both stop in the middle of a print and come back idle. |
| `MockState.legacy_history` | After a crash the history job stays `in_progress`, as Moonraker 0.8 leaves it. |
| `MockState.clock_error` | The start and end in the history follow a wrong clock, which can be corrected during the print. |
| `MockState.recover` | The same file prints on under a new history job, with its elapsed time restored, as in the Klipper of [Creality](https://github.com/CrealityOfficial/K1_Series_Klipper/blob/e09f36e6ada60e5467b0bef731a96263b5d8095b/klippy/extras/print_stats.py) and [Snapmaker](https://github.com/Snapmaker/u1-klipper/blob/ec74215dee209a47fcde0f5db42894fd1d4f2532/klippy/extras/print_stats.py). |
| `cancel_clears_file` | The cancel macro also runs `SDCARD_RESET_FILE`, so the status goes from printing to standby. [Rinkhals](https://github.com/rinkhals-community/Rinkhals/blob/257d3f6eec77e84a99b07a327b0cebfe5721ed86/files/4-apps/home/rinkhals/apps/40-moonraker/kobra.py) shows a cancel the same way. |

When a print's own end G-code restarts Klipper, for example with `SAVE_CONFIG`,
Klipper never says that the print completed. PrintStash then reads the rest of
the file from the printer. If no movement and no other macro is left, the job
completes. A restart any earlier, or a file it cannot read, fails the job.
PrintStash must be watching the print: the printer's history does not say where
in the file Klipper stopped.

When Klipper shuts down, PrintStash fails the running job with the reason that
Klipper gives, shows the printer as offline and refuses to start a print until
Klipper is ready again.

## Hardware Validation Log

Automated tests cover protocol logic against mocked transports; they don't
prove a given printer model/firmware combination actually behaves this way.
Entries below are added only after someone verifies status, upload/start,
pause/resume/cancel and any supported file or history operations on real
hardware. Use the per-provider sections above to identify supported actions.

For a complete hardware entry, record the PrintStash commit or release, the
printer model and firmware, and the controller version where applicable.
Use a supervised print and verify these additional cases for the provider:

| Provider | Case to verify on the target hardware |
| --- | --- |
| Neptune 4 family | Select the Neptune preset and confirm the controller reports the expected travel limits. Confirm a connection loss is shown and held work resumes only after the controller reports readiness. |
| Bambu LAN | Confirm an upload-only send leaves the printer idle, syncs its cache entry, and can explicitly start the intended plate. Start a second job from outside PrintStash and record what history shows with the file present and after the cache no longer contains it. |
| PrusaLink | Record the authentication and storage mode. Transfer a locally validated `.bgcode` file, verify the USB or local file, start it explicitly and confirm deletion of an idle test file. |
| OctoPrint / OctoPi | Record the server version and attached firmware. Upload an idle test file, verify native listing, and confirm pause/resume, cancellation and scoped deletion with the correct API key. |
| Centauri Carbon / Carbon 2 | For each model, verify a file larger than 1 MiB transfers without starting, then explicitly start, pause, reconnect, resume and cancel. Confirm the job by its reported filename or printer display. Leave file inventory operations disabled. |

| Provider | Model | Firmware | Date | Tester | Result | Notes |
| --- | --- | --- | --- | --- | --- | --- |
| _(none yet)_ | | | | | | |

Before tagging a release that touches a provider, either add a row here from
a real test or carry forward the "still needs real-world hardware
validation" note in `docs/known-limitations.md` — don't leave it silently
implied as done.

The issue #69 MQTT fixes and issue #70 external-artifact capture still need a
real Bambu firmware validation entry.

## Diagnostics

Use:

```bash
curl http://localhost:8000/api/v1/printers/<printer-id>/diagnostics
```

The response reports provider capabilities, unsupported actions,
configuration checks, and live-status connectivity checks without returning stored
secrets.

## Printer History

Moonraker, OctoPrint, Elegoo Centauri, UltiMaker and stock Creality printers
keep a record of finished runs. PrintStash reads it in the **Printer history sync** background
Job when a printer comes online, when one of its prints ends, and hourly. Each
finished run becomes one attempt, so a run the printer finished while
PrintStash was stopped or unreachable still counts in Statistics. A run whose
file is a single Library G-code revision is attributed to it; any other run is
recorded as an unattributed attempt, like a print started outside PrintStash.
The file is recognized by its Vault marker, by its name in any folder and any
letter case, or as the plain `.gcode` of the only stored `.gcode.3mf` with that
name. Importing history into one Model accepts several archives with the name if
they all belong to that Model, and takes the newest.
The first read of a printer starts when it was added to PrintStash, so older
history does not appear in Statistics at once. Runs are dated by the printer's
clock. If it runs ahead, PrintStash reads what the printer has and continues
from the newest print that is not dated ahead. If it runs behind, a run can seem
older than the last one read and stay out.

A stock Creality printer is read over a separate connection and only while it is
idle. One recorded K1 family printer listed its last 50 prints, so older ones may
be gone after a long absence. An entry without a start, a duration or a known
result is left out. The end of a run is its start plus the time the printer
reports as used. PrintStash records the filament length without a weight. Some
firmware may never answer the request. While the printer is idle and has never
answered, PrintStash takes that as having no history, reports no failure and asks
again daily, when the printer comes online and when a print ends. This has not
been tried on a printer.

On Moonraker, PrintStash resumes from the timestamp and job ID together.
When several prints start within the same stored microsecond, each distinct
job still counts once. An invalid lifetime total leaves the count unknown
without discarding valid runs.

A print sent from the Library that history reports as completed marks its
Revision as known good, as a live report does, if **Auto-mark known good on
successful print** is on and nobody gave the Revision a failed or archived
verdict. A print that PrintStash did not send never marks its Revision.

Moonraker 0.8 and earlier leave a print `in_progress` in their history after a
crash or a power cut. PrintStash records it as failed by a power loss once a
later print follows it, or once Klipper is idle.

If the printer's clock is corrected during a print, as on a host that starts
without the right time, PrintStash works out the start from the end and the
duration that Klipper measured.

A print that a Creality or Snapmaker printer resumes after a power cut stays one
job, with an attempt for each part. PrintStash recognizes it by the elapsed time
that these printers restore. The job holds the duration and filament of the whole
print, and each attempt only what it added. The job shows measured energy when
every part has it. The print stays two jobs when nothing links its parts:
when the printer counts from zero or prints a generated file, as QIDI and the
`plr-klipper` plugin do, when the printer sat idle after the cut for longer than
it had printed, or when the job had a verified spool selection. This was not
tried on a printer.

A print cancelled in PrintStash ends at once, and its duration and filament are
added when the printer reports how it ended. The report must carry the identity
of that print or come on the connection that watched it. Otherwise only a later
history entry can add them.

On Moonraker, if the cancelled print still has no recorded run identity,
PrintStash keeps a run that reports a start after cancellation separate, even
after a reconnect. A printer clock that runs ahead can therefore leave two
records to review. An identity already recorded before cancellation still
matches when the clock runs ahead.

A run PrintStash already recorded on that printer is not added again. This
includes a dispatch, live tracking, an earlier import, or a manual log. The
history completes the recorded attempt instead: it adds the measured duration,
filament and energy the attempt lacks, and the outcome of an attempt PrintStash
saw start but not end. An unattributed live capture of the run moves to the
matched G-code revision, so Statistics counts the run once. PrintStash
recognizes a run by its time on the printer and, where the provider has one,
its run ID. Neither is a key alone: Moonraker reuses job IDs after history is
cleared. On Moonraker, a print sent from PrintStash matches the first entry after
the one the printer had before the start, even when its clock is wrong. Without
that answer, an attempt PrintStash timed on its own clock matches when the
printer and PrintStash clocks agree within 15 seconds.

For a Moonraker print with a verified spool selection, a matching filename
alone cannot link a history entry to a pending command. PrintStash uses the
recorded run identity, or takes the first run after the one the printer had
before the start. If the printer did not name that run, PrintStash checks the
physical start against the acknowledged command. While such a command remains
unconfirmed, an independently imported run can stay separate even after a later
acknowledgement. Check both records before resolving the command or adjusting
the spool.

The per-Model **Import from printer** action reads a printer's whole history
for that Model's G-code files, including runs from before the printer was
added. When a printer reports more runs than PrintStash recorded (for example
OctoPrint's earlier runs of a file), the difference is logged; runs known only
as a count carry no file, time or outcome to record.

Each attempt keeps two spool records apart. The planned spools are the ones
chosen when it was sent, queued or logged, per G-code tool or for the whole
print. The reported spools are the `spool_ids` a Moonraker history entry lists
in its auxiliary data, recorded per provider when the history is read.
These numbers identify neither the inventory instance nor the tool that
used the spool. PrintStash displays a reported Spoolman number without a
catalog label, even when an older import saved a label. It keeps a planned
spool's own name and identity separately. Other providers, such as FilaMan,
keep their own numbers. A report alone never fills a plan or authorizes a
filament deduction. Re-importing a run replaces
that provider's report and leaves the plan alone. The per-Model import does not
match runs PrintStash uploaded under a Vault name; the history sync reports
them on the attempt that sent them.

## Storage And Library-source Compatibility

Storage actions report separate guarantees for `catalog_purge`,
`physical_delete`, `automatic_retention` and `gc_witness`. Guarded Vault catalog
removal requires confirmation and retains bytes that cannot be safely deleted.
Library source originals remain read-only. A backup with no supported exact
deletion operation keeps both its archive and ownership record; its row explains
why automatic retention is unavailable.

The provider catalogue reports each use separately. Installing the optional
dependency, compiling its transport service and supporting a use are prerequisites
for configuring it; they do not prove endpoint behavior. A connection probe
reports which access or listing operation it exercised. GC still verifies the
archive and current independence evidence during approval and finalization.

Administrator-facing reason codes include `storage_dependency_missing`,
`storage_service_not_compiled`, `storage_use_unsupported`,
`storage_exact_delete_unavailable`, `storage_retention_unsupported` and
`storage_independent_backup_required`. The UI translates these into the action
available and the bytes that remain.

There are three storage roles:

- **Managed Vault storage** contains bytes PrintStash owns and may eventually
  delete through capability and ownership checks.
- **Library sources** contain user-owned bytes PrintStash indexes but never
  deletes. S3, WebDAV, SFTP and Google Drive sources are read-only.
- **Backup destinations** receive replicas after the local archive commits.
  They never inherit managed-Vault deletion authority.

`Contract` means the production client runs against a real service over a real
loopback/network socket in the automated suite. `Operator validation` means the
same release has been exercised on the named public service or appliance.

| Interface or service | Role | Automated evidence | Operator validation | Claim |
| --- | --- | --- | --- | --- |
| POSIX local filesystem | Managed and mounted source | Integration tests cover create-only publication, identity, pinned reads, root replacement and missing/empty roots | Default development and Compose path | Stable on a local filesystem; runtime tier still decides destructive capability |
| Mounted SMB/NFS/FUSE | Mounted source; managed storage is possible but may lose Verified semantics | Fail-closed filesystem classification and root-marker tests; no real SMB/NFS server in the contract lane | No appliance matrix yet | Supported as a mounted source; rely on scheduled scans and measured tier |
| S3-compatible, SeaweedFS | Managed, read-only source and backup destination | Real service contract covers native managed storage; Library sources and new backup profiles use OpenDAL | CI service only | Protocol-contract validated |
| Amazon S3 | Managed, read-only source and backup destination | Native managed adapter plus OpenDAL unit cases for region/address style/version identity | No release validation log yet | Compatible by protocol, not live-service certified |
| Other S3-compatible services (MinIO, R2, B2, Wasabi, NAS object stores) | Managed, read-only source and backup destination | Native managed-storage contract plus OpenDAL source/replica tests | No complete public-service matrix | Beta compatibility; configure exact region, endpoint and address style |
| Nextcloud WebDAV | Managed and read-only source | Real Nextcloud contract through the production OpenDAL adapter, including paged source discovery | Containerized contract service | Protocol-contract validated; appliance deployment remains beta |
| Generic WebDAV | Managed and read-only source | Pinned Nextcloud and WsgiDAV contracts plus adapter edge cases | Conditional cleanup evidence matrix | Beta protocol compatibility |
| OpenSSH SFTP | Managed, read-only source and backup destination | Real OpenSSH contract through the production adapter; remote-only API backup probe, listing, verification and byte-matching restore | Containerized contract service | Protocol-contract validated |
| NAS SFTP | Managed, read-only source and backup destination | OpenSSH protocol contract | No model/firmware matrix | Beta protocol compatibility; pinned host key required |
| Google Drive | Read-only source and backup destination | OpenDAL configuration, discovery, hash-verified restore and fail-closed retention tests | No live Google account validation | Beta; automatic remote retention and Vault-GC witness are disabled |

| Unraid, Synology DSM, TrueNAS SCALE, OpenMediaVault, QNAP QTS/QuTS, CasaOS/ZimaOS, Proxmox VE | Mounted source or host for a remote profile | The interface contracts above | No complete appliance validation rows | Installation recipes, not certification |

GC approval requires a recently verified, compatible backup with current evidence
of a failure domain independent of the Vault. Storage locator hashes and profile
names do not prove independence. Recognized S3 endpoints conservatively group
targets by provider; separate buckets, regions, or accounts at that provider do
not establish an independent failure domain. The existing native S3 backup
destination remains the supported witness path.

For custom endpoints, administrators can inspect `GET /api/v1/storage/targets`
and declare a domain with `PUT /api/v1/storage/targets/{target_ref}/failure-domain`
and a body such as `{"failure_domain":"off-site-nas"}`. Use the same domain name
for targets sharing hardware, a site, or another dependency whose failure could
lose both copies. Missing declarations leave custom targets ineligible. A
declaration is bound to the returned target identity and cannot override known
shared storage. Delete that declaration through the same path to withdraw it.

Changing a target or its declaration invalidates previously approved GC evidence.
Approved plans created before this evidence was recorded need a new preview and
approval. Historical backups remain listable and recoverable; upgrading does not
backfill independence claims or change ownership and archive locators.

The [Library Sources guide](./library-sources.md) gives platform recipes and a
disposable-data validation checklist.

### Storage validation log

Add a row only after recording the exact provider/appliance, version,
filesystem, protocol, auth mode and the release-validation checklist result.

| Provider or appliance | Version/model | Protocol/filesystem | Date | Tester | Result | Notes |
| --- | --- | --- | --- | --- | --- | --- |
| SeaweedFS contract container | Pinned CI image | S3 | 2026-08-31 | Automated contract | Pass | Production native S3 managed-storage path; OpenDAL source/backup validation remains pending |
| Nextcloud contract container | Pinned CI image | WebDAV | 2026-08-31 | Automated contract | Pass | Production OpenDAL adapter, including discovery cursor |
| OpenSSH contract container | Pinned CI image | SFTP | 2026-08-31 | Automated contract | Pass | Production adapter and pinned-host-key rejection |
| _(no physical NAS validation yet)_ | | | | | | |

### Backup deletion and retention

Backup recovery and backup deletion have separate requirements. An archive can remain listable and recoverable while its destination cannot safely delete its exact owned object. Such deletion requests return `409 backup_exact_delete_unsupported`, even when the administrator confirms storage risk. Bytes and ownership evidence remain intact.

OpenDAL backup destinations require an immutable object version and compiled version-deletion support. Empty and S3 `null` versions are mutable and do not qualify. Native S3 backups also require an immutable version. An ETag identifies content and can recur after replacement, so it cannot authorize delayed exact deletion. Enable bucket versioning before creating archives; enabling it later does not add immutable versions to existing receipts. Automatic retention leaves unsupported replicas in place without repeating provider-error warnings. The backup operation explanation remains visible until the destination supports safe deletion.

### Remote transport contracts

Remote Library sources and backup replicas share typed streaming adapters:
OpenDAL for S3, WebDAV and Google Drive, and AsyncSSH for SFTP. Closing a reader
or directory iterator releases its acquired handles, including on early exit,
cancellation and transport failure. Source reads preserve available metadata,
reject incomplete content, and verify stability before indexing.

Replica publication is distinct from managed create-only publication. WebDAV
uses a staged no-overwrite MOVE; SFTP uses exclusive creation, which prevents a
competing writer from replacing the winner but can expose the winning upload
before completion. Google Drive remains a replica/source transport and does not
promise atomic managed creation. Exact deletion remains a separate, narrowly
advertised operation. These contracts do not promote provider maturity.

The full image smoke tests recover remote-only S3 and SFTP backups through the
API and compare restored Artifact bytes. The lite image reports unavailable
optional transports while retaining native Local and S3 Vault adapters.

### Bounded remote discovery

Remote sources keep the 1,000-entry processing page, 2 GiB content slice,
15-minute slice and configured pacing. Provider operations receive the remaining
slice deadline. Setup probes inspect one source entry or an isolated Vault probe
prefix instead of enumerating unrelated content.

S3 uses native incremental continuation. WebDAV parses a streamed depth-one XML
response, and SFTP uses AsyncSSH's incremental directory iterator. Observations
are committed in bounded batches to a database inventory. Processing starts only
after enumeration completes; subsequent pages read the inventory without opening
the remote directory again. An interrupted incomplete directory restarts
conservatively. Completed directories and committed processing pages survive a
restart. Failed, cancelled or incomplete discovery never authorizes absence
reconciliation. Inventories are released after completion; abandoned inventories
expire after 30 days and their cursors fail closed.

This is a discovery snapshot, not a provider-wide transaction. A metadata-poor
transport cannot prove that equal-size bytes remained unchanged during a read.
All available markers and exact lengths are checked; markerless sources are
hashed on every scan. Connection pooling is not introduced.

### WebDAV cleanup evidence

Pinned Nextcloud and WsgiDAV contracts exercise conditional deletion, quarantine
moves, replacement races, lost-client-response recovery and lock expiry.
WsgiDAV's filesystem ETag can collide across equal-size rapid replacements, and
Nextcloud's tested configuration does not implement LOCK. Physical deletion and
automatic retention remain disabled. See [storage safety](storage-data-safety.md).

## Storage product presets

The [storage catalogue](./storage-providers.md) includes beta presets for
Synology, TrueNAS, QNAP and Unraid mounted folders; Synology and QNAP WebDAV;
MinIO, Garage, SeaweedFS and Hetzner Object Storage S3; Hetzner Storage Box
SFTP/WebDAV; and Koofr WebDAV. The selected transport and credentials are explicit.
Mounted NAS paths are mounted by the host and bound into the PrintStash container.
Existing files use the mounted Library source workflow, while mounted backup
folders use the existing mounted destination workflow.

Evidence is transport-specific: local filesystem, pinned SeaweedFS, Nextcloud and
OpenSSH contract tests exercise the adapters. These tests do not certify NAS
hardware, each object-store implementation, or a hosted account. Probe each
configured endpoint and intended role. The runtime image must include the chosen
transport dependency. Delivery support never promotes a deletion safety tier.

Google Drive retains its beta read-only Library source and backup replica roles;
managed Drive Vault storage remains unavailable. This catalogue and preset scope
closes the current provider-expansion issue. Direct SMB, Azure Blob, GCS, new
consumer OAuth onboarding and new consumer-drive roles remain demand-gated future
features that require separate issues and provider-specific evidence before they
can enter the catalogue.
