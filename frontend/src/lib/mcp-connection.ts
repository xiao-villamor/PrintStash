import { queryOptions } from "@tanstack/react-query";
import { getMcpConnection } from "@/lib/api/config";

export const MCP_SETUP_GUIDE = "https://github.com/xiao-villamor/PrintStash/blob/main/docs/mcp.md";
export const CHATGPT_MCP_SETUP = "https://developers.openai.com/api/docs/guides/custom-mcp-server";

export const mcpConnectionQuery = (userId: number) =>
  queryOptions({
    queryKey: ["settings", "mcp", userId],
    queryFn: ({ signal }) => getMcpConnection({ signal }),
    retry: false,
  });

export function claudeMcpSetupUrl(url: string | null | undefined): string | null {
  if (!url) return null;
  const endpoint = new URL(url);
  const host = endpoint.hostname.replace(/\.$/, "");
  const privateHost =
    host === "localhost" ||
    host.endsWith(".localhost") ||
    host.endsWith(".local") ||
    host.endsWith(".home.arpa") ||
    /^(?:(?:10|127)\.\d+|169\.254|192\.168|172\.(?:1[6-9]|2\d|3[01]))\.\d+\.\d+$/.test(host) ||
    /^\[(?:::1\]|f[cd][0-9a-f]{2}:|fe[89ab][0-9a-f]:)/.test(host);
  if (endpoint.protocol !== "https:" || endpoint.port || privateHost) return null;

  const connector = new URL("https://claude.ai/customize/connectors");
  connector.search = new URLSearchParams({
    modal: "add-custom-connector",
    connectorName: "PrintStash",
    connectorUrl: url,
  }).toString();
  return connector.href;
}
