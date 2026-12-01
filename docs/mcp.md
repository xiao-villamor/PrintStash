# Connect an assistant to PrintStash with MCP

PrintStash can serve MCP over Streamable HTTP at `https://your-vault.example/mcp`.
PrintStash provides OAuth sign-in. Use your PrintStash username and password
or your vault's single sign-on, then review the access the assistant requests.
Its access follows the permissions you approve and your collection permissions. See the [operator setup](deployment.md#remote-mcp)
if the connection is disabled.

## Connect from PrintStash

Sign in to PrintStash and open **Settings → Users &
Access → MCP connection**. Copy the MCP URL for your vault.

- **Claude web:** Select **Add to Claude**. Check the prefilled name and
  URL, then choose **Continue**. Keep the detected authentication settings and
  add the connector. Select **Connect** in Claude to sign in and approve access in
  PrintStash. The first dialog may ask you to confirm that you trust this link.
  Claude web connects from Anthropic's cloud and requires a publicly reachable
  HTTPS endpoint on port 443.
- **ChatGPT:** Open **Plugins**, select **+**, then **Add custom MCP server**.
  Paste the MCP URL and choose OAuth authentication. Follow the
  [OpenAI setup guide](https://developers.openai.com/api/docs/guides/custom-mcp-server)
  if your workspace requires developer mode.
- **Claude Code:** Register the HTTP URL and sign in from your terminal. You
  can also authenticate through `/mcp` in an interactive Claude Code session.

  ```sh
  claude mcp add --transport http --scope user printstash https://your-vault.example/mcp
  claude mcp login printstash
  ```

- **Codex:** Register the HTTP URL. Run the login command if Codex prompts
  for authentication after registration.

  ```sh
  codex mcp add printstash --url https://your-vault.example/mcp
  codex mcp login printstash
  ```

Claude and ChatGPT web connectors need a server their service can reach.
For a vault on a private network, Claude Code and Codex can connect from a
workstation on that network using an HTTPS address it trusts. ChatGPT also
supports a Secure MCP Tunnel. See the OpenAI setup guide for availability.

## Try it with your library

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

## Use a prompt

In a client that displays MCP prompts, select a PrintStash prompt to start a
workflow. You can also ask for the same task in chat.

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
