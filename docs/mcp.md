# Connect an assistant to PrintStash with MCP

MCP runs inside your PrintStash server. To connect an assistant, register your
vault's HTTPS URL in the client and sign in with your PrintStash account.

## Connect from PrintStash

1. Sign in to your vault and open **Settings → Users & Access → MCP connection**.
2. Select **Copy MCP URL**. The address should start with `https://` and end
   with `/mcp`. If this section says MCP is disabled, follow [Enable MCP on your server](#enable-mcp-on-your-server).
3. Pick your client and follow its steps below. When PrintStash opens in your
   browser, use your usual password or single sign-on, then select **Allow access**.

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

If you self-host PrintStash, serve the vault over HTTPS and set
`VAULT_MCP_PUBLIC_URL` in the PrintStash server environment to the full endpoint,
such as `https://vault.example.com/mcp`. For the basic Docker Compose file,
add the variable under the PrintStash service's `environment` section and run
`docker compose up -d` to apply it. The advanced Compose file reads it from
`.env`. Reopen **MCP connection** after the service restarts and copy the URL.
PrintStash handles OAuth for password and SSO accounts. [HTTPS and proxy setup](deployment.md#remote-mcp)

## Try it with your library

Start by asking “List three models from my PrintStash library.” Once the
assistant can see them, try a workflow below.

| Task | Example |
| --- | --- |
| Upload from a coding client | “Upload my exported bracket to Workshop and add the router tag.” |
| Download a source file | “Find my router bracket and give me a download link to the original STEP.” |
| Preview a batch | “Find untagged mounts in Workshop. Show me which models you would move to Network. Wait for my confirmation.” |
| Link printable alternatives | “Group the reinforced bracket and the original as printable alternatives in Workshop.” |
| Find parts by size | “Find tube holders with an X extent from 24 to 26 mm. Explain why the results matched.” |
| Make a multipart project | “Turn the base, lid and clips already in my library into a project with an assembly guide.” |

A remote download returns a short-lived URL for the original file. Treat it as
a credential until it expires. For small exports up to 2 MiB, a coding client can
supply base64-encoded bytes to the upload tool. For larger exports, a coding client can request a scoped upload ticket and
send the file directly to PrintStash over HTTPS as multipart data. Uploads
use your vault's normal size limit. Ask the assistant to wait for the import
before editing the description, tagging the Model or adding it to a project.

Collection moves and tag edits use a preview that expires after ten minutes.
If someone edits a Model after the preview, the batch reports the conflict.
Dimension search uses the mesh's outer dimensions. Check hole diameters and
clearance in the CAD file or design notes.

## Manage printers and compare print costs

| Ask your assistant | What PrintStash can do |
| --- | --- |
| “Which printers are available, and what’s next in the queue?” | Read printer status, queued Jobs, and recent print history. |
| “Find the cheapest tested G-code for my router bracket on the Voron. Include machine time.” | Compare known-good revisions against the selected printer’s supported formats, recorded nozzle size, and loaded material. |
| “What does one bracket cost to produce?” | Read a saved per-piece estimate for its G-code or STL Artifact. |
| “Show print time, filament use, costs, and failed prints for the last 30 days.” | Read the vault-wide print statistics available to administrators. |
| “Which settings fail most on the Voron?” | Compare the printer’s failure rate for each recorded material, brand, filament profile, slicer, nozzle, layer height, infill, wall count, support and temperature value, with its failure causes and significant insights. |
| “How has my success rate changed each week this year?” | Read any Statistics catalog metric, as a total or a day, week or month series, narrowed by printer, collection, material or Model. |
| “Which prints failed on the Ender last week, and why?” | List a printer’s finished prints by outcome or G-code revision with each recorded failure cause. Requires the administrator grant. |
| “Queue that revision on the Voron, then move it to the front of the queue.” | Queue, reorder, reassign, remove, or retry a print Job. The queue may start it automatically. |
| “Pause the print currently running on the Voron.” | Pause, resume, or cancel the specific active Job when the printer supports the action. |

Printer tools use separate OAuth grants. Approve `printstash:printers:read` for
status, history, statistics, insights, and cost comparisons, `printstash:printers:queue` for queue
changes, and `printstash:printers:control` for pause, resume, and cancel.
The signed-in user also needs the relevant printer role and collection access.
If you connected before these grants were available, authorize again with the
ones you need. Vault-wide print statistics and a printer's individual prints
require the administrator grant. Statistics only count prints from collections
and printers you can see; an administrator sees the whole fleet.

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
