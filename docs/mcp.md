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
