# PrintStash MCP for Claude Code and Codex

The local MCP server connects your coding assistant to a running PrintStash
instance. It can search Models and collections, upload exported STL, 3MF, OBJ,
STEP and STP files, and edit Model names, descriptions, collections and tags.
It uses your PrintStash account's existing collection permissions.

## Set up the connection

1. Install [uv](https://docs.astral.sh/uv/) on the machine running the
   assistant. Clone the PrintStash repository or copy
   [the MCP script](../scripts/printstash_mcp.py) to that machine.
2. In **Settings → Access → API keys**, name the key and choose **Read, upload
   and edit** for the full MCP workflow. Choose **Read library** for search only,
   **Read and upload** for imports, or **Read and edit** for catalog maintenance.
   You can set an expiry and revoke the key from the same screen.
3. Set the following variables in the environment that launches the assistant.

   | Variable | Value |
   | --- | --- |
   | `PRINTSTASH_URL` | Base URL of your instance, for example `https://printstash.example.com` |
   | `PRINTSTASH_USERNAME` | Required for existing full-account keys; omit for library keys |
   | `PRINTSTASH_API_KEY` | The named API key from step 2 |
   | `PRINTSTASH_EXPORT_DIR` | Absolute path to a directory reserved for exported 3D files |

   Library keys authenticate directly and lose access when revoked or expired.
   Keep the API key out of prompts and repository configuration. Use HTTPS
   when sending credentials across an untrusted network. The script runs on the
   assistant's machine and needs network access to the configured instance.

4. In Claude Code, register the local server from the configured environment.

   ```sh
   claude mcp add --transport stdio --scope user printstash -- uv run --script /absolute/path/to/printstash_mcp.py
   ```

   In Codex, add the following to your user `config.toml`.

   ```toml
   [mcp_servers.printstash]
   command = "uv"
   args = ["run", "--script", "/absolute/path/to/printstash_mcp.py"]
   env_vars = ["PRINTSTASH_URL", "PRINTSTASH_USERNAME", "PRINTSTASH_API_KEY", "PRINTSTASH_EXPORT_DIR"]
   ```

   Replace the script path with its full location. If the client cannot find
   `uv`, use the executable's absolute path. Restart the client to load the
   server with the configured environment.

## Use the tools

| Task | Example |
| --- | --- |
| Reuse a design | “Find my router bracket and download the STEP. Save the new version as a separate design.” |
| Organize several models | “Find untagged mounts in Workshop. Show me which models you would move to Network before applying the move.” |
| Link printable alternatives | “Upload the reinforced bracket and group it with the original as alternatives.” |
| Find a functional match | “Find tube holders with an X extent from 24 to 26 mm. Show why each result matched.” |
| Compare shapes | “Find models with geometry similar to this bracket.” |
| Create a multipart project | “Upload the base, lid, and two clips as a project with an assembly guide.” |

Files download into `PRINTSTASH_EXPORT_DIR`. The MCP verifies the original bytes
and preserves any file already at the destination. Uploads run as PrintStash
Jobs. The assistant checks each Job, gets the Model link, and writes the
description and tags once PrintStash has created the Model. When the Job reuses
a Model, the assistant can return its link and preserve the existing metadata.

Bulk moves and tag edits preview up to 50 Models per operation. Review the
preview before confirming. Its ID is single-use, expires after ten minutes, and
belongs to the current MCP process. Applying a preview uses the versions of the
Models that were shown, so concurrent edits are reported as conflicts.

Variants are choices for one part in a Multipart Model. Each choice keeps its
own Model and files. Projects use separate named parts with quantities and a
Markdown assembly guide. Wait for the individual file uploads to complete before
creating the grouping. The grouping and its guide are saved together.

Function search uses PrintStash's hybrid search when AI Search is ready, with
lexical search available otherwise. Dimension filters refer to the outside
bounding box of the latest measured mesh. A hole diameter or a fit tolerance
must be checked from design metadata or the CAD file. Geometric comparison uses
the optional [Similar Models](similar-models.md) analysis and a reference Model.

Search results are paginated. For basic Model search, PrintStash uses relevance
when text is supplied with the default newest sort. Individual edits use the
current Model ETag. Passing a tags list replaces the existing list, and an empty
list clears it.
