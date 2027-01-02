# Statistics metrics and coverage

**Statistics** shows print outcomes, saved filament costs, and activity by
printer, Model, collection, and material. In **Printer history**, choose a
printer and open **View jobs** on a revision to see the records behind the
totals. The dashboard and monthly export are administrator reports. This guide
also describes the internal metrics catalog. Some catalog entries do not yet
have a chart or a public endpoint.

All [printer integrations](provider-support.md#which-printers-contribute-to-statistics)
can contribute observed print outcomes. After a gap, Moonraker, OctoPrint,
Elegoo Centauri, UltiMaker and Creality LAN can recover runs from printer history.
Coverage varies by firmware. An unknown result on a read-only monitor
stays out of the outcome counts until the printer supplies a result.

On a narrow screen, swipe the tabs or choose **More tabs** to jump to a
section. In **Days with failures**, select a mark to see its date and
outcome. Use **Previous** and **Next** to inspect individual days even
when a single mark covers several days.

## Printer electricity

An administrator can connect a smart plug under **Settings → Energy**. For a
mixed fleet, add the Home Assistant server once and select the sensors of
each outlet on its printer. PrintStash only reads meter data. It does not
switch outlets or change printer power.

1. Choose **Add connection → Home Assistant**. Enter the server URL as seen
   from the PrintStash host and a long-lived token for a dedicated account
   with the minimum permissions available. Prefer HTTPS. The optional HTTP
   setting sends credentials unencrypted.
2. On the printer's **Telemetry** tab, find the relevant sensors. Choose a
   cumulative energy counter in Wh or kWh if possible. A power sensor in W
   or kW can supplement it or provide an estimate on its own. Identify a
   total derived from power as an estimate. Check that the outlet powers
   this printer alone.
3. Set the sensor update interval to match the reporting device. A faster
   poll cannot create a fresh observation. Choose **Test reading**, compare
   the value and unit with Home Assistant, then confirm the assignment.
   Test again if the result has expired or the device has changed.
4. Configure the printer tariff where needed. Calendar bands use local time
   in the chosen IANA zone. Revision start times are UTC. The calendar in
   force at the start of a print prices its intervals, including across
   daylight-saving transitions. If a single untimed total spans different
   prices, review the electricity charge manually.

The server accepts private network destinations within
`VAULT_ENERGY_ALLOWED_NETWORKS`. Use `VAULT_ENERGY_DENIED_NETWORKS` to exclude
subnets. Both settings take comma-separated CIDR ranges. Configure
`VAULT_ENERGY_CA_PEM` for a private certificate authority. Keep the installation's
secret encryption key with the backup credentials. After a restore, check
the server identity and credentials, then test and assign outlets again.
Rotate an expired token on the existing connection. Changing the server
address ends existing assignments.

Direct Shelly Gen2 and Tasmota MQTT support is experimental. Shelly readings
have a collection window rather than a verified measurement instant. For
Tasmota use a TLS broker, a read-only account and a single
`tele/<device>/SENSOR` topic. Short subscriptions can miss messages. For
Tasmota devices already in Home Assistant, select their sensors there.

A repeated or stale reading does not extend coverage. A counter reset,
an implausible jump or a meter change breaks the series. Uncertain intervals
between two prints remain unassigned. A measured zero is different from a
gap. The maintenance Job retains recent readings for 30 days and hourly
summaries for 365 days. It can keep raw evidence longer while reconciliation
is pending. Daily summaries and saved receipts outlive those windows.
Optional per-printer alerts cover missing data, rejected credentials, high
idle consumption and cost deviation. An alert stays open until there is
evidence of recovery. Idle consumption requires confirmed inactivity.

## Estimate a print

The **Costing** tab of a Model estimates one file. Each file has its own saved
estimate. When other files have one too, a notice names them, also when they
belong to another design version. Choose a file in the notice to open its
estimate. PrintStash then shows the version that holds it.

**Cost per print** covers the whole print and **Cost per piece** divides it by
the pieces per print. Enter the filament and the time of the whole print. For
example, 100 g at 20 USD per kilogram costs 2.00 USD per print and 0.67 USD per
piece when you print three pieces.

## From a print to a delivery

**Attempt history** preserves physical runs, including failed attempts before
a retry. If a transfer failed before the printer started, **Earlier attempts**
can show its destination, time and error. The transfer does not count as a
physical print. You can only see attempts on printers you can access.
PrintStash keeps failed transfers when you retry a job after upgrading.
It cannot recover destinations that earlier versions overwrote.

Users with access to the printer and Model can inspect energy evidence. Administrators can
review the financial breakdown, explain overrides and close a receipt.
Each attempt uses one energy source. Alternatives such as printer history
are shown for comparison. When more evidence arrives after closure, review
the proposed change before saving a correction. Previous revisions remain
available.

When calculating machine cost for a newly completed print, PrintStash uses
the printer’s recorded duration first, even when it is zero. Otherwise it
uses elapsed time if both ends of the run are known, then the slicer’s
estimate. The receipt marks a time calculated from timestamps as estimated.
Updating PrintStash leaves existing closed receipts unchanged.

For example, a printer may finish while disconnected. If all PrintStash
knows is when the printer came back online, that report cannot tell you
how long it printed. The same applies if PrintStash first saw a print
partway through. You can still see the timestamps in the history. Without
a measurement or a reliable interval, the duration appears as **Not
recorded**. Older jobs may lack the information needed to tell whether
PrintStash saw both events.

A smart plug can keep recording after the print ends. When the start or
finish of a completed print is uncertain, you can still inspect those
readings. PrintStash leaves the plug total out of the charge. It can use
an energy total reported for that print or estimate consumption from
the configured power and the print duration used for machine cost.

If the print hours are unknown and your tariff has more than one price,
review the electricity charge manually. A different rate on a holiday
also counts. If a print failed or was cancelled while disconnected,
PrintStash can use its last running observation to limit the charge.
Recorded downtime is excluded from machine time and estimated power use.

If G-code analysis finishes later, PrintStash can fill in missing material
estimates from the same file revision and plate using the original rates.
If the source disappeared or changed, check the material warning in the
attempt or cost report. Confirm the quantity, price and currency before
closing. A manual entry without a linked printer shows its recorded start
time but cannot draw consumption from a smart plug.

In **Statistics → Costs**, administrators can do the following.

- **Expenses** stores reusable templates with a currency, applicable scopes
  and effective dates. A period expense such as workshop rent has its own
  date and stays outside the unit price. An Artifact budget estimates a
  future run. It does not add a second charge to a completed run.
- **Production lots** groups attempts that produced a set of pieces. Include
  failed prints that belong to the run, confirm the accepted quantity, and
  review costs before closing. Zero accepted pieces records a loss without a
  unit price. Closing fixes the manufacturing share of each accepted piece.
- **Shipments** selects available pieces from one or more closed lots in the
  same currency. You can save a draft with more pieces than are available.
  The draft shows what is missing. Reduce the quantity or wait for stock
  before reserving the pieces. Add the box and postage once for the shipment. Review the
  allocation before reserving and dispatching. For three pieces, a 5.01 EUR
  logistics charge adds 1.67 EUR per piece. If the total does not divide
  evenly, the first positions receive the extra minor units. Splitting a
  lot between deliveries preserves each original manufacturing share.
  A return records which pieces go back into stock. Enter a separate credit
  for a refunded charge. Returning an item alone does not reverse postage.
- **Reports** groups results by local day and currency. Attempt completion,
  lot closure, dispatch and expense dates answer different questions. Do not
  add the same manufacturing cost across these views. The CSV ZIP includes
  attempts, entries, positions, readings and a manifest for the selected
  cutoff. Unknown values stay blank. A report covers at most 93 calendar days
  in its time zone, also across a clock change. If the range is longer, the
  message gives the first date you can start on. Reports also have row and
  size limits. Shorten the range if it exceeds one.

**Costs** and the other Statistics tabs share their dates. A report opens
on the Statistics time range when it fits in 93 days, and the days you
choose in a report become the range of the other tabs. If Statistics covers
a longer time, the report shows its own period and the other tabs keep
theirs. A report opened from a dashboard panel keeps the exact start, end,
time zone and currency of that panel, also after a reload. The other tabs
count whole days, so a note there gives the period of the report and a link
back to it.

In the **Expenses** ledger, a month with expenses dated later shows its total
and, under it, the amount that counts already and the amount dated later. When
you choose a template, those that start later show their start date. An expense
cannot be negative.

The **Prints** view of a report shows the filament cost of completed prints
and how many of them have one recorded. A missing cost is not counted as
zero. If a printer was removed, its prints are listed apart.

Add a cost panel in **Statistics → Dashboards** to save a metric, rolling
period, currency and time zone. The figures cover the whole workspace and
require administrator access on every read. Cost reports and receipts use
the transactional database even when optional analytics is unavailable.

## Which records count

Print metrics use completed, failed, and cancelled jobs, including jobs
started outside PrintStash. The job date is its finish time, or its
creation time when the finish time is missing. Reprints count as separate
jobs. Statistics excludes jobs in Trash and jobs whose printer, Model,
Artifact, or collection is in Trash. Restoring those records restores their
contribution to the totals. Overview, Rankings, Time series and Printer
history tell administrators how many prints they leave out because the
printer was removed or the Model is in Trash. **Compare in the cost
report** opens the report for the same days, which keeps those prints. A
result recorded by hand is in the report when it has an end time, and its
cost stays unknown until you save a receipt. Administrators can still read
the saved receipt of a deleted print, but nobody can change it.

A completed print that belongs to no Model in the library counts in the totals
and not in **Most printed Models**. The ranking says how many there are. A
print without an identified G-code revision can still contribute to totals
and appears under **Unknown revision** in Printer history.

When a print completes, or fails or is cancelled after it started, you can say
whether it came out well. A print marked
**No** counts as failed everywhere in Statistics: in the success rate, the
failure causes, the insights, and the waste figures, and no longer in the
totals of completed prints. Its cause is the one you chose, or unknown. The
success rate and the completed and failed counts of a Model, a Design Version
and a G-code comparison follow the same rule. The print history still shows
what the printer reported next to your answer, and cost receipts do not change.
A print marked **Yes** counts as completed, also when it failed or was cancelled.
Without an answer, a print counts as the printer reported it. A print whose
printer says that it is over and not how counts only after you answer. That is a
print that a Bambu Lab printer ended without an error code, one that Moonraker's
history closed because Moonraker stopped, and one that did not finish in the
history of OctoPrint or a Creality printer. Cost reports list these prints under
**Unknown**. Their cost stays in the totals and is not counted as a loss.
For a print that belongs to a multipart build, the pieces you confirm are the
answer: a print without a single valid piece counts as failed.

The dashboard uses DuckDB when the projection is current. It reads the
transactional vault while that projection is disabled, pending, or
unavailable. The catalog is projection-only and can report pending fact
changes alongside the last observed generation.

The dashboard offers **7d**, **30d**, **90d**, **1y** (365 days), and **All**.
Its cost series uses UTC day buckets for periods up to 90 days and UTC month
buckets for 1y and All. The [monthly export](README.md#monthly-export-from-a-source-checkout)
also groups by UTC month. The catalog accepts time bounds with an explicit
offset. The start is included and the end is excluded. Its calendar series
default to UTC and support local days, weeks, and months in an IANA time zone.
A date labels the start of its local bucket. A local day can contain 23 or
25 hours at a daylight-saving transition.

The dashboard's **average filament per print** divides total effective grams
by the number of completed jobs with known effective grams. Its cost and
filament series count completed jobs and sum known values in each bucket.
The Overview and its printer table divide filament cost by the number of
completed prints with a recorded cost. A recorded zero counts, and a missing
cost leaves that print out of the average. The collection, Model, and
filament rankings use completed job counts.
The printer ranking uses print time, and the printer filament breakdown ranks
by total known grams. The printer failure list ranks printers by failed job
count and includes their completed count for context.

In **Time series**, the printer and material filters use reports for the
selected period, including printers outside the top ten. The collection
filter offers the 50 leading collections and keeps a collection you already
selected. A chart uses grams when all its weights are below one kilogram,
so you can compare small amounts.

## Reading counts, costs, and missing values

- A result group's `n` counts observations in its population. Each measure
  also has an `n` for the observations that supplied its inputs. Depending on
  the metric, an observation is a job, Model, Artifact, interval, or sensor
  reading. For example, 20 completed jobs and cost coverage of 14 means 14
  contributed to the cost total.
- Recorded zero is a known value. Unknown values are excluded from sums and
  means and reduce coverage. A sum or mean with no known inputs is null.
  Counts can be zero. A grouped result can omit a group with no eligible
  observations. Ratios expose their numerator and denominator and have a
  null value when the denominator is zero.
- Filament cost is the saved `cost` of the print. A later adjustment to a
  profile or rate does not change it. Effective filament grams can come from
  recorded usage or a slicer estimate. The dashboard distinguishes recorded
  and slicer-derived coverage. Total printed time uses the duration recorded
  by the printer. For a completed print without a duration, PrintStash uses
  the time between its observed start and finish, then the slicer estimate
  if that interval is unavailable. When no print of the
  period has a time, it stays blank instead of showing zero. Times under one
  minute are shown in seconds.
- For newly completed prints, [Bambu LAN](provider-support.md#bambu-lan)
  can supply a plate-specific estimate from the sliced 3MF. [PrusaLink](provider-support.md#prusalink)
  can supply an estimate from the print file when the Library has no weight.
  Both count towards slicer coverage. Neither estimate deducts stock or
  counts as a measurement in filament accuracy. Earlier totals stay unchanged.
- Cancellation is its own outcome and is excluded from success rate and
  failed waste. Failed waste reports observed and estimated quantities
  separately. A job without an applicable observation or estimate contributes
  no measurement. The estimate uses saved evidence from the job.
- Money totals use saved cost amounts. The failed-waste breakdown keeps the
  receipt or rate currency where available. Treat buckets with unknown
  currency as unlabeled and compare amounts within the same currency.

## Catalog filters and permissions

**Print** filters are period, printer, collection, material type, and Model.
**Library** filters are period, collection, and Model. **Fleet** filters
are period and printer. The table names the filter set for each metric.

For scoped catalog reads, the caller needs current view access to the
collection before jobs and Artifacts can contribute. Moving a Model or
revoking a grant changes that scope independently of the projection. Thermal
metrics also require view access to the printer. Queue wait, dispatch
retries, between failures, and since maintenance require a superuser.
Printer utilization requires current view access to the printer. It uses
operational states and maintenance windows without reading job identities.

## Dashboards

The **Overview** is a dashboard too. Every user starts from the same panels
(the period summary, daily completed prints against the period before, failure
causes split by printer, and each printer against the fleet) and can add,
move, resize or remove panels like on any dashboard. On a touch screen, edit
the dashboard and choose **Move earlier** or **Move later** from a panel’s
menu. Each user has a separate layout. **Reset to default** brings the
default panels back. Without print analytics, and for all history, the
Overview shows the earlier totals.

Each signed-in user can also keep their own dashboards under **Statistics →
Dashboards**. Nobody else sees them, administrators included. A dashboard
holds up to 24 panels. The grid switches from three columns to one when
space is limited. A panel stores only what to read,
never figures. It can show completed or failed prints, success rate, print
hours, filament use or filament cost by day, week, month or printer, or over
the period. The other two kinds are failure causes and material use. Each panel
reads the catalog when the page loads, with the viewer's own permissions and
the period chosen at the top of the page.

Every other catalog metric is a panel too, grouped in **Add panels** by topic:
Library (most printed Models, prints by collection, revisions printed, Models
never printed, library growth), Fleet (utilization, and for administrators queue
wait, dispatch retries, prints between failures and time since maintenance),
Accuracy (print time and filament against the slicer), Temperatures
(stability, distance from the target and heat-up time), plus reprint rate,
failed-print waste, cost per completed print, cost per kilogram and use by spool.
Panels name printers, Models and collections as they are named now.

Failure-cause panels say where each cause comes from: the only printer it
happened on, the printer most of it came from, or how many printers share it.
List panels keep the order chosen from their menu (largest or smallest first,
or by name), and tables sort by any column header, either way.

Change a panel from its header with the pencil button, choosing what it shows,
how it groups, and which printer, collection or material it covers; a panel
offers only the filters its metric accepts. Its menu sets the width, moves the
panel or removes it; the handle in the header drags it to a new place. Changes
are saved as you make them. **Add panels** previews each panel with the
selected period before adding it.

### Move a dashboard to another vault

**Export** in a dashboard's menu, or beside **Add panels** on the Overview,
downloads it as a JSON file. The file holds the panels, their filters and the
names of the printers and collections they cover. It holds no figures.

To load such a file, open **Dashboards** and choose **New**, then **Import
dashboard**. Drop the file, browse for it or paste its JSON. Nothing is stored
until you select **Import**. Printers match by name and collections by their full
path. Choose a printer or collection for each one that has no match, or let its
panels cover all of them. An import always adds a new dashboard and never replaces one.

You can also ask an [assistant](mcp.md#build-dashboards) to make a dashboard.

**Rankings** reads the same catalog for the selected period: most printed
Models, printer workload with success rate and filament, filament usage by
material and brand, and collections with their print hours and cost. Without
print analytics it shows the earlier totals.

A catalog report (`GET /api/v1/analytics/metrics/{metric}`) also returns
`labels`: the current names of the printers, Models and collections its rows
group by, keyed by id.

`top_models`, `printed_revisions`, `unprinted_models` and `collection_totals`
have one row per Model or collection, so a large library makes a large answer.
Add `limit` (1 to 100) to read only the first rows, sorted before the cut:

- `sort_by` is `name` or one of the metric's measures. It defaults to the
  measure the metric ranks by: completed prints, or `revisions` for
  `printed_revisions`. `unprinted_models` sorts by name only.
- `direction` is `asc` or `desc`. By default measures start at the largest and
  names at A.
- Equal rows keep id order. A missing reading comes last either way, and so do
  prints outside any collection and Models that no longer exist.
- Rows whose ranked measure is zero are left out.
- `ranking` describes every row, not only the ones returned: `groups` counts
  them, and `total` and `largest` are the sum and maximum of the ranked measure.

Without `limit` the answer holds every row and `ranking` is `null`.

The API is `GET`/`POST /api/v1/analytics/dashboards` and
`PATCH`/`DELETE /api/v1/analytics/dashboards/{id}`. The Overview is
`GET`/`PUT /api/v1/analytics/dashboards/overview`, which answers with its
panels and whether the user changed them, and `DELETE` on the same path,
which returns it to the default. A change replaces the
dashboard's name or its whole list of panels. Send the `updated_at` you read as
`expected_updated_at` to have the change refused with `409 dashboard_changed`
when the dashboard changed in between. Another user's dashboard answers `404`.

`GET /api/v1/analytics/dashboards/{id}/export` and
`GET /api/v1/analytics/dashboards/overview/export` return the file.
`POST /api/v1/analytics/dashboards/import/preview` lists its panels and
the printers and collections it names with their matches, and `POST
/api/v1/analytics/dashboards/import` stores it with the ones you chose. A file
from a later format version answers `422`.

## Metric reference

### Production and estimation

| Metric | Source and grain | Filters | Calculation, unit, and coverage |
| --- | --- | --- | --- |
| `monthly_printer_totals` | Terminal jobs, per printer and calendar month by default | Print | Counts jobs by outcome. Sums effective grams and frozen cost for completed jobs, with separate known-grams and known-cost counts. An unassigned printer can form a group. |
| `print_outcomes` | Terminal jobs, per calendar day by default | Print | Counts completed, failed, and cancelled jobs separately. |
| `success_rate` | Terminal jobs, one result per selection | Print | Completed ÷ (completed + failed). The denominator counts jobs with a success or failure outcome. |
| `failures_by_category` | Failed jobs, per recorded category | Print | Counts failed jobs. Historical or unclassified failures, and prints marked bad without a cause, contribute to the unknown category. |
| `print_hours` | Completed jobs, one result per selection | Print | Use recorded duration, then observed elapsed time, then the slicer estimate. Divide the sum in seconds by 3,600. Coverage counts jobs with any of these inputs. |
| `print_filament_kg` | Completed jobs, one result per selection | Print | Sum known effective grams divided by 1,000. |
| `print_cost` | Completed jobs, one result per selection | Print | Sum known frozen filament costs. Costs are rounded to four decimal places. |
| `cost_per_completed_print` | Completed jobs, one result per selection | Print | Sum frozen filament cost ÷ count of completed jobs with known cost. Units are saved cost per job. |
| `failed_waste` | Failed jobs, per currency group | Print | Sum measured grams separately from estimated grams. The estimate is slicer grams × recorded progress (fraction greater than 0 and at most 1), where measured grams are missing. Cost uses recorded filament cost, then the saved production material amount, then eligible grams × the saved material rate. Recorded and estimated cost have separate coverage. |
| `duration_accuracy` | Completed jobs, per printer, Spoolman filament identity, and slicer | Print | Median and 90th percentile of recorded seconds ÷ estimated seconds, using nonnegative recorded values and positive estimates. Coverage counts paired jobs. |
| `filament_accuracy` | Completed jobs, one result per selection | Print | Sum measured grams ÷ sum slicer grams over the same jobs. Both inputs must be known, measured grams nonnegative, and slicer grams positive. |

### Fleet

| Metric | Source and grain | Filters | Calculation, unit, and coverage |
| --- | --- | --- | --- |
| `queue_wait` | Terminal jobs with a valid start, per printer | Print | Median and 95th percentile of start minus creation time, in seconds. Starts before creation and missing starts do not contribute. |
| `dispatch_retries` | Terminal jobs with dispatch attempts, grouped by the job’s final printer | Print | Count attempts after the first, including retries of jobs that never started printing. A single attempt contributes zero retries. |
| `between_failures` | Consecutive failures within the selected jobs, per printer | Print | Mean count of completed jobs and mean print hours between failures, using recorded durations or observed elapsed time. An interval with a missing completed-job duration contributes to the count but has unknown hours. |
| `printer_utilization` | Printer state intervals and maintenance windows, per printer | Fleet | Observed printing seconds outside maintenance ÷ observed online seconds outside maintenance. Returns offline, maintenance, and unknown seconds separately. An omitted start uses the earliest observation for the selected printers. An omitted end uses the current time. |
| `since_maintenance` | Latest eligible maintenance event and subsequent completed jobs, per printer and maintenance category | Fleet | Hours from the latest event in the period to the end of the period, or to now if no end was specified. Print hours sum recorded durations or observed elapsed time for completed jobs since that event. With no such jobs, print hours are zero. With jobs but no known durations, print hours are unknown. |

#### Printer state intervals

The analytics reader derives one row per contiguous state from the telemetry
ledger. Its key is the printer ID and UTC start timestamp. Each interval
covers `[starts_at, ends_at)`. Both timestamps and the printer ID are required.
The nullable state is `printing`, `idle`, `paused`, or `offline`. A null state
represents coverage missing from the ledger.

A sample covers at most its recorded sampling interval (5, 15, 30 or 60
seconds). Older samples without an interval cover five seconds. A newer
sample can end the interval early. DuckDB keeps rebuildable hourly fragments
from the ledger and joins adjacent fragments of the same state when reading. The
reader clips intervals to the requested range and returns a gap for uncovered
time, including before the earliest retained sample and after the last slot.
After an upgrade, historical intervals are available immediately. The next
telemetry collection or backup restore builds the hourly fragments.

Idle and paused time count as available. Overlapping maintenance windows
are merged before measuring their intersection with observed online time.
Offline and unknown time are excluded from both the printing time and the
available time. A printer with zero available seconds has a null utilization
rate. The report's `n` counts observed state intervals, and each measure has
its own count of contributing intervals. The metric reads maintenance from
the current committed projection. The report indicates pending fact changes.

#### Print insights

Open **Statistics → Insights** to review active findings. The same findings
appear with the relevant printer's jobs, the Model's print history, and, for
duration drift, the connected filament preset. Fleet and printer findings
require administrator access. Model findings available to collection members
compare periods within the same Model, and the API checks current access
before returning counts or reference data.

The job waits for a current DuckDB projection and evaluates hourly. A new
committed projection can also request a refresh. It updates the same subject
in place, closes episodes when their evidence disappears, and preserves their
history. Dismissal, seven-day snooze, and helpfulness are per user and per
episode. Administrators can opt in by finding type and destination under
**Insight notifications**. Delivery uses the existing notification channels.

Statistical findings report the target and reference counts, 95% Wilson
intervals, and observation windows. Comparisons use a one-sided Fisher exact
test with Benjamini–Hochberg correction and require a minimum sample and a
material effect. Each printer opens with what stands out most, why, and what to
do about it. Its findings are grouped by what they are compared with: other
printers, its own past, or its last maintenance. Press a finding to see its
prints day by day (UTC) and both intervals under the table. Fleet and spool
alerts state the measurement recorded at evaluation time.

The calendar-series endpoint accepts `insight_id` and `observed_through`
from the finding. The metric must match the finding, and insight series use
daily UTC buckets. The endpoint checks current access and returns the
captured observations for that evaluation. Findings saved by an older
preview gain a statistical series on their next evaluation.

| Finding | Evidence or comparison |
| --- | --- |
| Segment failures | Failure rate on one printer compared with the same material, brand, filament or slicer-parameter segment on other printers |
| Temperature and failures | Failure rates by chamber temperature or deviation from the nozzle or bed setpoint |
| Thermal instability | Last two minutes of measured nozzle deviation compared with the same printer's completed prints using a robust median and MAD |
| Duration or filament drift | Measured values at least 15% above or below the slicer estimate, compared with peers |
| Maintenance | Recorded failure rates before and after 300 printing hours since a maintenance event in the same category |
| Printer degradation | Failure rates in the last 30 days against the preceding 30 days |
| Printer against the fleet | One printer's failure rate in the last 30 days against every other printer's over the same days. Insights headline a printer with this comparison when it fires |
| Model or printer failures | Rates across printers for the same Model or across Models with multiple printers |
| Waste and production cost | Recent material loss or actual cost overruns against the same Model's preceding 30 days |
| Fleet imbalance | Measured idle interval with queued work waiting, excluding active maintenance and telemetry gaps |
| Spool shortage | Known Spoolman balance compared with the total estimated grams of assigned queued prints |
| Before printing | Three or more failures making up a majority of decided prints for the chosen Model, printer and material |

**Apply estimate correction** requires confirmation and only affects the queue
preview when the printer, Spoolman filament and slicer match the finding. Print
history and the original slicer estimate remain intact. **Schedule maintenance**
creates a window for the selected times after confirmation. The queue warning
links to history and still lets the operator proceed.

Read comparison and operational findings at `GET /api/v1/analytics/insights`
and duration findings at `GET /api/v1/analytics/insights/duration`. Duration
insights require at least 30 measured prints on each side and a rate gap of at
least 15 percentage points. The calendar series accepts `spool_filament_id`
and `slicer_name` when reading `duration_accuracy`.

### Library and material

| Metric | Source and grain | Filters | Calculation, unit, and coverage |
| --- | --- | --- | --- |
| `top_models` | Live Models and completed jobs, per Model | Print | Count completed jobs, highest first. Includes Models with at least one match. |
| `reprint_rate` | Live Models and completed jobs, one result per selection | Print | Count Models with multiple completed jobs ÷ count Models with at least one completed job in the selection. |
| `unprinted_models` | Live Models and completed jobs, per Model | Library | Lists Models with zero completed jobs in the selected period. |
| `printed_revisions` | Completed jobs with known G-code Revisions, per Model | Print | Counts distinct revision IDs. Coverage counts jobs with a known revision. |
| `collection_totals` | Terminal jobs, per collection | Print | Counts each outcome. Completed jobs contribute known printed hours, effective filament kilograms, and frozen filament cost. |
| `library_growth` | Live Artifacts, per upload month by default | Library | Counts Artifacts and sums their stored sizes in bytes. Shows the upload dates of Artifacts still present in the library. |
| `material_consumption` | Completed jobs, per recorded material type and brand | Print | Sum known effective filament grams divided by 1,000. Unknown labels can form a group. |
| `effective_cost_per_kg` | Completed jobs, per material type and brand | Print | Sum frozen filament cost ÷ sum effective kilograms over the same jobs. Requires positive effective grams and known cost. |
| `spool_consumption` | Completed jobs with a recorded spool, per spool | Print | Sum measured grams divided by 1,000. Slicer estimates do not contribute to spool usage. |

### Thermal

| Metric | Source and grain | Filters | Calculation, unit, and coverage |
| --- | --- | --- | --- |
| `thermal_stability` | Online job-linked temperature readings, per printer, material type and sensor | Print | Population standard deviation in °C of known nozzle, bed or chamber readings. Period filters use sample time. |
| `thermal_deviation` | Per-print thermal summaries, per printer, material type and sensor | Print | Mean of per-print mean absolute deviations from the G-code temperature target, in °C. Only nozzle and bed summaries with a known target and measurement contribute. |
| `heatup_time` | Per-print thermal summaries, per printer, material type and sensor | Print | Mean seconds from print start to the first recorded nozzle or bed reading at or above its target. Prints that lack evidence of reaching the target do not contribute. |

Telemetry is sampled only while analytics and telemetry sampling are on, at
the interval an administrator chose, and only includes readings the printer
provider reports. Coverage counts each sample for its own interval, so a
print sampled every 30 seconds is fully covered. Gaps can reflect downtime, a lack of
job association, missing sensors, or expired samples. Missing readings do
not represent zero degrees. Raw readings are kept according to
[telemetry retention](deployment.md#api-settings-reference), which defaults to 90 days.
Room temperature and humidity are not captured by these metrics. Chamber
temperature is an internal printer measurement and is not a measurement of
the room. Differences in failure rates by temperature can guide diagnosis,
but these figures alone cannot identify the cause of a failed print.

Older versions recorded a constant 5 °C for the chamber of Bambu Lab printers
that have no chamber sensor. An upgrade removes it from the summary of each
print, so findings stop counting those prints as cold. The printer's own
temperature history keeps the flat line until those readings expire.

## Printer telemetry history

Open a printer's **Telemetry** tab to see its recorded state, temperatures,
heater targets, part cooling and print speed override. The override is a
percentage of the programmed speed. For example, 125% requests a quarter
more speed. Actual nozzle motion depends on acceleration and machine limits.
The speed trace appears only when the printer reports an override.

Select a range or drag across a chart to zoom. The range and
step are saved in the URL. Open **View data table** for time bounds,
values and sample coverage. From a printer's **Jobs** tab, select a run
and choose **View telemetry** to open its range. Print markers link to
the selected run. The print view shows its recorded thermal summary once
processing finishes. For short live ranges, the browser requests new
buckets after the last complete bucket. The final partial bucket is
replaced as samples arrive.

The **Time series** tab in Statistics offers outcome, success rate, cost
and filament graphs. Use printer, material and collection filters, and
choose a day, week or month step. In **Printers → Fleet analytics**,
administrators can compare utilization across printers and see their
state timelines for the last 24 hours or seven days.

## Printer telemetry series API

Use `GET /api/v1/analytics/series` with `printer_id`, a comma-separated
`series` list, and offset-aware `from` and `to` instants. The caller needs
view access to the printer. The temperature series `nozzle`, `bed` and
`chamber` include an average, minimum, maximum and count. The `fan`, `speed`
and `progress` series include the last reported value and count. Fan and
print speed override are percentages, so half cooling is `50` and an override
of 1.25 is `125`. Existing clients that multiplied `fan` values by 100 should
now use them directly. Progress remains a fraction from 0 to 1.
`nozzle_target` and `bed_target` return the last recorded setpoint in each
bucket. Older samples have null setpoints.

The `step` defaults to `auto`. The available steps in ascending order are
`5s`, `15s`, `30s`, `1m`, `5m`, `15m`, `1h`, `6h`, and `1d`. Automatic
selection uses the finest step at least as long as the configured sampling
interval with at most 720 intersecting buckets. For example, with five-second
sampling, an hour aligned to the five-second grid has 720 points at
`5s`. The same hour shifted by one second touches 721 buckets at `5s`
and uses `15s`. A manual step must produce 30–2,000 points or the server
returns HTTP 422. Counts include clipped buckets at both ends.

Steps through one hour align in UTC. The six-hour and daily steps align to
civil time in `tz`, which defaults to `UTC`. A six-hour bucket can be five
or seven hours long at a daylight-saving transition. Boundaries in zones
such as Asia/Kolkata and Asia/Kathmandu report a minute `tier` because
their bucket boundaries do not align with UTC hours. The reader combines
complete hour, quarter-hour, and minute rollups where they fit and uses raw
samples for portions smaller than a minute.

The UTC start of each bucket appears in `t`. Samples are counted within
the half-open request range. Coverage compares observed online time with
the requested part of each bucket. Both durations are rounded up to
five-second units. A 30-second sample can cover six five-second buckets.
If the range starts partway through the sample, only the remaining time
counts. Offline and missing time do not count as online.
Individual series count actual readings only in the bucket where they were
recorded. A bucket with no known values has null measurements. A clipped
or still-open final bucket sets `partial_last`. The `state` intervals and
`gaps` cover the returned portion of the request. Gaps distinguish recorded
`offline` time, `no_data`, and missing time before the committed
`retention_from` cutoff, when known. `as_of` is the UTC time at which the
reader began serving the snapshot.

For incremental reads, keep the same step and timezone and send `since`
with the last **complete** bucket's start time. Send the previous step as
`since_step` to get a full replacement if the automatic step changes. The response includes only
bucket starts strictly after that time, so an earlier partial bucket can
be refreshed when more samples arrive.

To query a print, send `job_id` instead of `from` and `to`. The range
begins five minutes before its recorded start and ends at the recorded
finish or the present for an active print. The caller needs current
view access to the printer. Supplying `printer_id` with `job_id` checks
that the print belongs to that printer. The chart includes the five minutes
of context. The print summary counts only time from the recorded start
through the end of the print.

## Business calendar series API

Use `GET /api/v1/analytics/metrics/{metric}/series` for calendar metrics.
Print outcomes, success rate, print hours, filament and cost support
`step=day`, `week`, or `month`. The `tz` parameter selects the IANA time
zone. Set `week_start` to a number from 0 (Monday) to 6 (Sunday) to match
the user's calendar. Optional time bounds are half-open. The endpoint
applies the metric's existing printer, collection, material and Model
filters and permissions.

Each row labels its local bucket and reports the population and per-measure
coverage. Buckets without eligible data are absent. Rates report their
numerator and denominator. `as_of` identifies the latest completed
projection and `projection.pending_fact_changes` shows whether source changes
are waiting to be projected.
