# Connect an assistant to PrintStash with MCP

MCP runs inside your PrintStash server. To connect an assistant, register your
vault's HTTPS URL in the client and sign in with your PrintStash account.

## Connect from PrintStash

1. Sign in to your vault and open **Settings → API & assistants → AI assistants**.
2. Copy the **Server address**. The address should start with `https://` and end
   with `/mcp`. If this section says MCP is disabled, follow [Enable MCP on your server](#enable-mcp-on-your-server).
3. Pick your client and follow its steps below. When PrintStash opens in your
   browser, use your usual password or single sign-on, then select **Allow access**.
   The page shows what the assistant can do, the account you are signed in with
   and when access ends. Deny the request if you did not start it.

You can also open **My workspace → Connect MCP** to find Claude, ChatGPT,
and setup guidance for other assistants.

### Claude Code on your workstation

Replace the example URL with the one you copied. Run both commands from a
workstation that can reach your vault.

```sh
claude mcp add --transport http --scope user printstash https://vault.example.com/mcp
claude mcp login printstash
```

After you approve access, run `claude mcp list` and check for **Connected**.
You can also sign in by opening `/mcp` inside Claude Code and selecting **Authenticate**.

### Codex on your workstation

Replace the example URL with your own and run the first command. If the
registration opens a sign-in page, finish there. Otherwise run the second
command to start sign-in.

```sh
codex mcp add printstash --url https://vault.example.com/mcp
codex mcp login printstash
```

Open or restart Codex and enter `/mcp` to check that PrintStash is available.

### Connect over a private network

Run Claude Code or Codex on a workstation that can reach your vault. If the
vault uses a private certificate authority, trust it on that workstation
before connecting. For Claude Code, you can also set `NODE_EXTRA_CA_CERTS` to
the CA certificate's path when starting the CLI.

### Claude web

1. In PrintStash, choose **My workspace → Connect MCP → Claude** or select
   **Add to Claude** under **MCP connection**. Prefill sends the configured
   public MCP URL and the name PrintStash to Claude. If the link opens sign-in
   first, open it again after signing in.
2. In Claude, verify the prefilled name and URL, then select **Continue**.
3. Keep the detected authentication settings and add the connector.
4. Select **Connect** in Claude and approve access in PrintStash.

Claude web connects from Anthropic's servers. It needs a publicly reachable
HTTPS address on port 443. PrintStash offers prefill for a named HTTPS endpoint
on that port. You can also sign in to Claude and open **Customize → Connectors
→ Add → Add custom connector**, then enter `PrintStash` and your MCP URL
manually. For a vault only reachable on your LAN, use Claude Code or Codex on
that network.

### ChatGPT

The ChatGPT menu entry opens OpenAI's manual setup guide. Sign in to ChatGPT
on the web, open **Plugins**, select **+**, then **Add custom MCP server**.
Paste your MCP URL and choose OAuth authentication. Your workspace must allow
custom MCP servers. ChatGPT needs a server it can reach or a Secure MCP Tunnel
on a supported workspace. [OpenAI setup guide](https://developers.openai.com/api/docs/guides/custom-mcp-server)

### Meta Muse on WhatsApp

Try this if your Muse account can add a remote MCP connector. Meta documents
[custom connectors](https://www.meta.com/en-gb/help/superintelligence/1687253048996149/)
and [scheduled tasks](https://www.meta.com/help/superintelligence/1484325780075655/).
The PrintStash connection, sending images and scheduled delivery in WhatsApp
have not been verified with Muse.

1. In **Settings → API & assistants → AI assistants**, find **Meta Muse**.
   Choose **Copy setup message**. This option needs a named HTTPS address
   accessible to Muse. PrintStash cannot check reachability from Meta.
2. Review the message and paste it into your own Muse chat on WhatsApp.
   It contains your server address and requests library and printer reads.
   PrintStash only copies text. You choose whether to send it.
3. Check the browser address before signing in to PrintStash. Check the
   requested permissions and grant only the reads you need. If Muse cannot
   open OAuth or asks you to paste a password, token or API key, stop.
4. Compare the returned fleet status with your printers. Once that works,
   try a [completion check](#schedule-print-alerts). Verify that Muse lists
   the scheduled task and delivers a message after your next print.

The setup message excludes cameras. To request a photo, authorize
`printstash:printers:camera` separately along with the read scopes and
use a trusted client that can display MCP images.

### Monitor with Dots or Grok Bot

Both assistants need to reach your vault over HTTPS. Keep a private vault on
its network unless you have a suitable secure connection.

- **Dots** — Connect PrintStash in ChatGPT using the steps above. Check that the
  plugin is available to your dot in the same workspace. Ask it to run a
  [recurring check](https://help.openai.com/en/articles/20001530-getting-started-with-your-dot).
- **Grok Bot** — In the desktop app, open **Connect apps → Add a custom connector**,
  choose **Remote HTTPS**, paste the PrintStash server address and sign in.
  Use a [scheduled routine](https://docs.grok.com/grok-bot/routine-triggers).
  [Grok Bot supports OAuth and tools](https://docs.grok.com/grok-bot/mcp).
  Give it the instructions directly in chat.

For monitoring, request `printstash:read` and `printstash:printers:read`. If
the client asks for more, select **Allow read-only access**. This keeps only
the requested library and printer reads. It includes downloads of visible
files. It excludes camera frames, writes, queue changes, control and
administration. If printer reads are missing on the consent page, reconnect
with a client that requests them. A read-only connection only lists its
read tools. Every call still checks permissions.

Try “What is printing now, when will it finish, and which printers need me?”
The fleet overview shows up to six items per list. Ask for the queue or all
printers for a complete list.

#### Schedule print alerts

For a completion message, try this in Dot or Grok Bot.

> Every ten minutes, use list_print_alerts to check PrintStash since the last
> successful check. Start with the past ten minutes and read every page.
> Tell me once for each new completed Job, with the printer name, Job ID and
> finish time. If the outcome is unknown, ask me to check the printer.
> Leave the printer and queue alone.

With the separate camera grant and an image-capable client, you can then ask
“Show me a photo of that printer now.” The snapshot shows the bed when the
assistant requests it. It may have changed since the print finished.

For failures only, try this version.

> Check PrintStash every ten minutes. Start with the last ten minutes. Use
> list_print_alerts and read every page. Tell me only about new failures and
> unknown outcomes. For unknown outcomes ask me to check the printer. Include
> the printer name and Job ID. Never retry a print or operate a printer.

The assistant runs the schedule. Confirm it appears in the client's scheduled
tasks or routines. Delivery depends on that schedule and an active connection.
For immediate messages independent of an assistant, use [Notifications](notifications.md).
These checks use tools and do not subscribe to MCP Events.

For other clients, pass an offset-aware `after` timestamp. The first page
includes prints ending at that instant. Pass the last row's `finished_at` and
`job_id` as `after` and `after_job_id` while `has_more` is true. Save the last
processed pair between runs. To catch late reports, overlap checks and skip
already seen pairs. The feed reads current history. Deleted Jobs and Jobs on
printers you can no longer see are absent.

### Enable MCP on your server

Assistants need PrintStash on an HTTPS address. Once you have one, an
administrator turns them on without restarting anything:

1. Open **Settings → API & assistants** and turn on **Let assistants connect**.
2. Enter the `https://` address you open PrintStash with, such as
   `https://vault.example.com`, and select **Turn on**.
3. Copy the **Server address** shown there, which ends in `/mcp`.

Turning the switch off disconnects every assistant and keeps the address for the
next time. Changing the address makes connected assistants connect again.
PrintStash handles OAuth for password and SSO accounts. [HTTPS and proxy setup](deployment.md#remote-mcp)

To set it from the server instead, put the full endpoint in `VAULT_MCP_PUBLIC_URL`.
A choice saved in Settings wins over the variable.

## Try it with your library

Start by asking “List three models from my PrintStash library.” Once the
assistant can see them, try a workflow below.

| Task | Example |
| --- | --- |
| Choose a startup page | “Make Gallery my starting page in this browser.” |
| Browse the Library | “Show my favorite STL models in Workshop, excluding subcollections.” |
| Inspect a project | “Find my lamp assembly and list its parts, quantities and guide titles.” |
| Check Home | “How many models and files can I see? Show me the five newest models.” |
| Locate a collection | “Find my Jigs collection and show its parent collections and model count.” |
| Inspect a design version | “Which version did the braced camera mount come from, and how did it print?” |
| Upload from a coding client | “Upload my exported bracket to Workshop and add the router tag.” |
| Record where a design came from | “Set the source link on my cable comb to this page.” |
| Add a slice | “Add this G-code to my cable comb. Note that it uses 3 walls and 25% infill.” |
| Download a source file | “Find my router bracket and give me a download link to the original STEP.” |
| Find something to print | “What can I print now in under three hours?” |
| Preview a batch | “Find untagged mounts in Workshop. Show me which models you would move to Network. Wait for my confirmation.” |
| Link printable alternatives | “Group the reinforced bracket and the original as printable alternatives in Workshop.” |
| Find parts by size | “Find tube holders with an X extent from 24 to 26 mm. Explain why the results matched.” |
| Make a multipart project | “Turn the base, lid and clips already in my library into a project with an assembly guide.” |

For a startup change, `prepare_startup_page` accepts `home` or `gallery`.
Open the link in the browser you want to change, sign in with the same
PrintStash account and select **Apply**. Gallery appears as **Library** in
Settings. The assistant cannot read the browser's current choice. Cancelling
leaves it unchanged.

`find_printable_now` lists Models a free printer can start with the filament it
has loaded, the same as [Ready to print](ready-to-print.md) in the Library. It
needs the `printstash:printers:read` scope, and it starts nothing.

Use `list_projects` to find multipart projects and variant sets. Pass the
returned ID to `get_project` to inspect the parts and guide references.
The same collection access rules apply as in the Library.

A remote download returns a short-lived URL for the original file. Treat it as
a credential until it expires. For small exports up to 2 MiB, a coding client can
supply base64-encoded bytes to the upload tool. For larger exports, a coding client can request a scoped upload ticket and
send the file directly to PrintStash over HTTPS as multipart data. Uploads
use your vault's normal size limit. Ask the assistant to wait for the import
before editing the description, tagging the Model or adding it to a project.

An assistant can add sliced G-code to a Model as a new revision, with the same
2 MiB inline limit and a two-minute upload ticket for anything larger. The
ticket works for that Model only. Every revision an assistant adds starts as
**Needs test**. Mark it known good yourself in PrintStash after it prints well,
because `get_print_options` only offers known-good revisions. This needs
`printstash:upload` and Edit access to the Model's collection.

Collection moves and tag edits use a preview that expires after ten minutes.
If someone edits a Model after the preview, the batch reports the conflict.
Dimension search uses the mesh's outer dimensions. Check hole diameters and
clearance in the CAD file or design notes.

## Prepare a slice for review

An administrator must [connect a slicing engine](slicers.md#slice-in-printstash)
first. Use an account with Edit access to the Model. Approve
`printstash:read` and `printstash:upload`. Add `printstash:printers:read`
to use saved printers, loaded spools or inventory prices. A printer control or
queue grant is unnecessary.

> Use the loaded PLA on my X1 Carbon to slice this STL for quality. Show me
> the time, material, cost and preview before I decide whether to print.

1. Choose an available `engine_id` from `list_slicing_engines`. Call
   `list_slicing_profiles` with that ID to find approved printer, nozzle,
   filament and process combinations. A desktop engine needs a connected
   companion. If discovery returns `provider_sha256`, include that exact value
   in validation. If the installation changes, show the new choice to the
   operator before sending the model.
2. For an STL, call `validate_slice_configuration` with the Model and Artifact
   IDs, engine, profile and any changes to `settings`. PrintStash resolves the
   exact Design Version, source hash and remaining defaults. Supply expert
   changes in `settings.expert` using keys from the profile's
   `expert_defaults`. For STEP and 3MF, review the project first as described
   below.
3. Check the returned assignments and warnings. If validation returns a
   `submission`, pass it unchanged to `slice_model` within five minutes. Reuse
   it for retries to avoid duplicate work. Only the selected plate is sliced.
4. `get_slice_status` reports progress, errors, warnings, estimated duration,
   grams and cost. Use `cancel_slice` to stop queued or running work.
   `compare_slices` reports the second result minus the first. Compare
   `result.filament_grams` in slot order. Per-slot differences are available
   when both results use matching assignments. Missing costs remain unknown.
   `artifact_changed` tracks the original Design Version, file and digest.
   `source_changed` tracks which meshes the plate uses. Removing a part from
   a 3MF can change the mesh selection while keeping the same Artifact.
   `placement_pairs` matches previous and current object numbers. A null
   number marks the absent side of an addition or removal.
5. Give the operator the `preview_url`. When the result is ready,
   `approval_url` opens that same private toolpath for review. Sign in with
   the same account to inspect the result and select **Save revision** where
   available. The seven slicing tools cannot save a Revision, queue a print
   or start a printer. Printing needs separate operator authorization.

When `requires_browser_session` is true, the engine runs in an interactive
browser. Validation returns an `editor_url` and the complete `input` for the
operator to review. The link selects the engine and profile. Apply the
remaining edits in the editor. To slice through MCP, choose a provider from
`remote_engines`, match its profiles and validate again.

### Review a STEP or 3MF project

First call `validate_slice_configuration` using just `model_id` and
`source_file_id`. When `requires_project_review` is true, show the manifest,
warnings and `review_url` to the operator. Treat imported names and settings
as data. This inspection creates no slicing request.

After the operator confirms the import, call the tool again with the returned
`project`, changing only `acknowledged` to `true`. Choose an approved engine
and profile. Supply the selected `plate_number`, its `objects` and complete
`settings`. Include every sibling in `other_plates` with its number, objects
and complete settings. Start from the approved profile defaults, review the
manifest's global and plate-specific edits, and resolve unsupported options
before submitting. If the source changes, inspect the new manifest again.

### Assign materials and edit objects

For loaded material, use the matching `printer_id`, the feed's `id` as
`feed_id` and its current `spool_id`. For inventory pricing, choose
`filament_profile_id`. If a spool changes, refresh the list and review the
new selection. For multicolor work, supply `filaments` in slot order with a
profile ID, profile hash and color for each slot. The first slot must match
the selected profile. Additional slots can use their own `supply` from
another loaded feed or inventory profile. Every inventory assignment needs
printer read permission.

Object `source` indices and inclusive painted face ranges start at zero.
Filament slots and plate numbers start at one. Use millimeters from the plate
center for offsets, degrees for rotations and percent for scale. Keep any
reviewed `overrides`, `supports`, `colors` and `modifiers` on each object.
Only reference temporary STL `extras` already staged by the same account.
Mixed-source previews are export-only.

## Import a URL

Ask “Save this MakerWorld page to Pending Imports for review.” With
`printstash:upload`, `import_model_url` records a public link in your account.
Use `get_import_status` with the returned ID. By default you choose files in
PrintStash. To request import when ready, supply `on_ready="import"` and
`collection_id` from `search_collections`. The usual duplicate, destination
and file checks may still require review. Check completion before using a Model.
For downloads requiring browser access, use the [extension](vault-maintenance-and-capture.md).
Never send cookies, credentials or private download links in chat.

## Manage printers and compare print costs

| Ask your assistant | What PrintStash can do |
| --- | --- |
| “Show the last ten jobs on my Voron and check the failed one.” | Use `list_printer_jobs` to page through one printer’s history and `get_print_job` with that printer ID and Job ID to inspect a specific attempt. |
| “Which spools did we plan for the last print, and which did the printer report?” | Compare planned and reported spools for a specific print Job. An empty report means the printer supplied no spool records. |
| “Which printers are available, and what’s next in the queue?” | Read printer status, queued Jobs, and recent print history. |
| “Find the cheapest tested G-code for my router bracket on the Voron. Include machine time.” | Compare known-good revisions against the selected printer’s supported formats, recorded nozzle size, and loaded material. |
| “What does one bracket cost to produce?” | Read a saved per-piece estimate for its G-code or STL Artifact. |
| “Show print time, filament use, costs, and failed prints for the last 30 days.” | Read the vault-wide print statistics available to administrators. |
| “Queue that revision on the Voron, then move it to the front of the queue.” | Queue, reorder, reassign, remove, or retry a print Job. The queue may start it automatically. |
| “Queue it on the Voron for 2 am, or when electricity is cheapest before noon tomorrow.” | Set or remove [when a queued print starts](scheduled-start.md). |
| “Pause the print currently running on the Voron.” | Pause, resume, or cancel the specific active Job when the printer supports the action. |

Printer tools use separate OAuth grants. Approve `printstash:printers:read` for
status, history, and cost comparisons, `printstash:printers:queue` for queue
changes, and `printstash:printers:control` for pause, resume, and cancel.
The signed-in user also needs the relevant printer role and collection access.
If you connected before these grants were available, authorize again with the
ones you need. Vault-wide print statistics require the administrator grant.

In Codex, request the printer grants you need when signing in.

```sh
codex mcp login printstash --scopes printstash:read,printstash:printers:read,printstash:printers:queue,printstash:printers:control
```

Print options are ranked by estimated cost per run. Material-only rankings use
a matching filament profile for single-material revisions or the slicer’s
reported filament cost. Machine-and-material rankings also need estimated print
time and a cost profile on the selected printer. Missing compatibility or cost
data leaves a revision out of the ranking. Multi-plate projects need a separate
plate selection. Use the vault currency in your slicer’s filament prices.
Confirm the printer profile and bed clearance, then compare the number of
pieces per run before choosing a revision.

### Check stock, inspect a print or plan a batch

| Ask your assistant | How it works |
| --- | --- |
| “Which loaded spools are at or below 15%?” | `get_loaded_filament` uses printer read access. Unknown amounts stay separate. |
| “What should I reorder if I want 500 g of each filament?” | `get_filament_inventory` groups active Spoolman spools, including spares. Pass `reorder_below_g=500`. It needs the administrator grant. Queued work has not been subtracted. |
| “Check the side camera for lifting corners.” | `list_printer_cameras` and `get_camera_snapshot` require `printstash:printers:camera` and permission to view that printer's cameras. The assistant receives a private still image and its capture time. Use an image-capable client you trust. A single frame can miss a failure. |
| “Plan 20 clips on the Voron starting tonight at 10. Show me before queuing.” | `plan_print_batch` checks a sliced file without adding Jobs. Review the start with UTC offset, time, filament, blockers and bed clearing. Quantity counts runs, so a plate of four clips needs five runs. |

A batch preview needs printer read access and permission to print the file on
the target. The printer can become busy after a preview. An estimate does not
reserve it. After you confirm, `queue_print_batch` needs the queue grant and a
new request UUID. Reuse that UUID with identical arguments if the reply is
lost. Without a scheduled start, dispatch can begin immediately. Only an
administrator can let the fleet choose the printers. To reserve a specific
spool for a batch, use PrintStash directly.

## Build dashboards

| Ask your assistant | What PrintStash can do |
| --- | --- |
| “Make a dashboard with failures by cause and filament cost per month for the Voron.” | List the available metrics, then create a dashboard in **Statistics → Dashboards**. |
| “Add print hours by printer to my Quality dashboard.” | Read the dashboard and save its new panels. If you changed it in the meantime, the assistant has to read it again. |
| “Arrange my Home around the printers.” | Prepare a link that previews the layout on Home. |

Dashboards belong to the account that approved the assistant. Approve
`printstash:dashboards` for these tools. If you connected before this grant was
available, authorize again with it. An assistant cannot delete a dashboard or
change the Overview.

An assistant never changes Home by itself. Open its link in a wide browser window,
signed in with the same account, and select **Preview**. Select **Done** to keep
the layout or **Cancel** to leave Home as it was.

In Codex, request the grant when signing in.

```sh
codex mcp login printstash --scopes printstash:read,printstash:dashboards
```

## Use a prompt

In a client that displays MCP prompts, select a PrintStash prompt to start a
workflow. You can also ask for the same task in chat. PrintStash includes
the main workflows and a link to this guide in its MCP server instructions
for clients that read them.

| Prompt | Example |
| --- | --- |
| Reorganize my library | “Review my entire library. Propose a collection and tag structure, then preview changes before applying them.” |
| Find a part that fits | “Find a holder for a 25 mm tube and show the evidence for each match.” |
| Reuse a design | “Find the router mount, download the source and save my revised STL as a variant.” |
| Build an assembly project | “Group the base, lid and two clips in a project with an assembly guide.” |
| Connect a remote library | “Connect Archive from my saved NAS connection and queue its first scan.” |
| Update PrintStash | “Check the latest stable release and help me upgrade this vault.” |

The update prompt checks the installed and published versions using
`check_printstash_update`, which requires the administrator scope. Applying an
upgrade requires access to the deployment. With an MCP connection alone, the
assistant can show the release and the steps for the installation.

## Manage a vault from an assistant

A PrintStash administrator can approve the `printstash:admin` scope to let
an assistant read and change vault configuration, list or configure storage
connections, attach a remote library, and queue library scans. Enter storage
credentials in PrintStash Settings before asking the assistant to use the
connection.

> List my storage connections. Connect the Archive folder from my existing
> NAS connection as an external library, then schedule its first scan.

In Codex, request the administrative scope when signing in.

```sh
codex mcp login printstash --scopes printstash:read,printstash:upload,printstash:edit,printstash:admin
```
