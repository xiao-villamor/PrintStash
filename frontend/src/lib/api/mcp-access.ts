import { getJson, jsonHeaders, requestApi, type GetJsonOptions } from "@/lib/api/request";
import type { EditingBase } from "@/types/editing";
import { requireEditingBase, requireEditingReceipt } from "./editing";

export interface McpAccessRead extends EditingBase {
  enabled: boolean;
  /** The saved MCP URL, kept while assistants are turned off; `null` before one is chosen. */
  address: string | null;
}

export type McpAccessChoice = { enabled: true; address: string } | { enabled: false };

export const mcpAccessApi = {
  read: (options?: GetJsonOptions) => getJson<McpAccessRead>("/api/v1/config/mcp/access", options),
  save: async (choice: McpAccessChoice, options: GetJsonOptions & { base: EditingBase }) => {
    const { base } = options;
    requireEditingBase(base);
    const row = await requestApi<McpAccessRead>("/api/v1/config/mcp/access", {
      method: "PUT",
      headers: {
        ...jsonHeaders(),
        "If-Match": `"vault-config-e${base.edit_epoch}-v${base.edit_version}"`,
        "X-PrintStash-Edit-Contract": "conditional-v1",
      },
      body: JSON.stringify(choice),
      signal: options.signal,
    });
    requireEditingReceipt(row, base);
    return row;
  },
};
