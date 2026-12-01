# PrintStash MCP for Claude Code and Codex

The local MCP server connects your coding assistant to a running PrintStash
instance. It can search Models and collections, upload exported STL, 3MF, OBJ,
STEP and STP files, and edit Model names, descriptions, collections and tags.
It uses your PrintStash account's existing collection permissions.

## Set up the connection

1. Install [uv](https://docs.astral.sh/uv/) on the machine running the
   assistant. Clone the PrintStash repository or copy
   [the MCP script](../scripts/printstash_mcp.py) to that machine.
2. Create a named API key for the assistant in your PrintStash account settings.
   This version uses an API key to establish a session.
3. Set the following variables in the environment that launches the assistant.

   | Variable | Value |
   | --- | --- |
   | `PRINTSTASH_URL` | Base URL of your instance, for example `https://printstash.example.com` |
   | `PRINTSTASH_USERNAME` | The PrintStash username that owns the API key |
   | `PRINTSTASH_API_KEY` | The named API key from step 2 |
   | `PRINTSTASH_EXPORT_DIR` | Absolute path to a directory reserved for exported 3D files |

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

- “Find router mounts in Workshop and sort them by name.”
- “Export this bracket as STL to my PrintStash export directory. Upload it
  to Workshop/Network, add the bracket tag and describe what it is for.”
- “Move model 42 to Workshop/Network and replace its tags with bracket and router.”

Uploads run as PrintStash Jobs. The assistant checks the Job, gets the Model
link, and writes the description and tags once PrintStash has created the Model.
Uploading the same file again follows the usual PrintStash versioning behavior.
If the Job reuses a Model, the assistant returns its link and skips the metadata edit. Descriptions and classification come from the assistant's
design context. Ordinary PrintStash uploads follow their existing workflow.

Tools return paginated results with a cursor. Editing a Model uses the ETag
PrintStash uses relevance for text searches with the default newest sort.
from its current detail so a concurrent edit produces a conflict. An explicit
tags list replaces the current list, and an empty list clears it.
