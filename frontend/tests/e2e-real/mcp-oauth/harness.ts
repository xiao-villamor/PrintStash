/** Shared constants for the MCP OAuth production-replica suite and its config. */
export const MCP_ADMIN = { username: "mcp-owner", password: "McpOwnerPassword123" };
// The loopback OAuth client listens here. The suite runs serially, one listener at a time.
export const MCP_CALLBACK_PORT = Number(process.env.PLAYWRIGHT_MCP_CALLBACK_PORT ?? 3452);
