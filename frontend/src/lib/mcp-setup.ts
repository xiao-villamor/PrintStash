import { useQuery } from "@tanstack/react-query";

import { getMcpConnection } from "@/lib/api/config";

export const MCP_GUIDE = "https://www.printstash.org/en/docs/guides/mcp-clients/";
export const CHATGPT_MCP_GUIDE = "https://developers.openai.com/api/docs/guides/custom-mcp-server";

export const mcpConnectionKey = ["settings", "mcp"] as const;

export function useMcpConnection(userId: number, enabled = true) {
  return useQuery({
    queryKey: [...mcpConnectionKey, userId],
    queryFn: ({ signal }) => getMcpConnection({ signal }),
    enabled,
    retry: false,
  });
}

export function isCloudMcpAddress(configuredUrl: string) {
  let endpoint: URL;
  try {
    endpoint = new URL(configuredUrl);
  } catch (error) {
    if (error instanceof TypeError) return false;
    throw error;
  }
  if (
    endpoint.protocol !== "https:" ||
    endpoint.port ||
    endpoint.username ||
    endpoint.password ||
    endpoint.pathname !== "/mcp" ||
    endpoint.href !== `${endpoint.origin}/mcp`
  )
    return false;

  // Claude connects from the cloud. Exclude IP literals and local names;
  // the browser cannot determine whether a DNS name is reachable by Claude.
  const host = endpoint.hostname.replace(/\.$/, "");
  const tld = host.split(".").at(-1);
  if (
    !host.includes(".") ||
    !tld ||
    !/^[a-z]/.test(tld) ||
    ["localhost", "local", "internal", "lan", "test", "invalid"].includes(tld) ||
    host.endsWith(".home.arpa")
  )
    return false;

  return true;
}

export function claudeConnectorUrl(configuredUrl: string | null) {
  if (!configuredUrl || !isCloudMcpAddress(configuredUrl)) return null;
  const claude = new URL("https://claude.ai/customize/connectors");
  claude.search = new URLSearchParams({
    modal: "add-custom-connector",
    connectorName: "PrintStash",
    // PrintStash compares the OAuth resource to this configured string exactly.
    connectorUrl: configuredUrl,
  }).toString();
  return claude.href;
}
