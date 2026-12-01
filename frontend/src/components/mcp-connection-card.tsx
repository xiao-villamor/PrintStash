import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Copy, ExternalLink } from "lucide-react";

import { SettingsCard } from "@/components/settings-card";
import { SETTINGS_BUTTON, SETTINGS_BUTTON_PRIMARY } from "@/components/settings-controls";
import { Button } from "@/components/ui/button";
import { getMcpConnection } from "@/lib/api/config";
import { copyText } from "@/lib/clipboard";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";

function canOfferClaudeWeb(endpoint: URL) {
  const host = endpoint.hostname.replace(/\.$/, "");
  const privateHost =
    host === "localhost" ||
    host.endsWith(".localhost") ||
    host.endsWith(".local") ||
    host.endsWith(".home.arpa") ||
    /^(?:(?:10|127)\.\d+|169\.254|192\.168|172\.(?:1[6-9]|2\d|3[01]))\.\d+\.\d+$/.test(host) ||
    /^\[(?:::1\]|f[cd][0-9a-f]{2}:|fe[89ab][0-9a-f]:)/.test(host);
  return endpoint.protocol === "https:" && !endpoint.port && !privateHost;
}

export function McpConnectionCard({ userId }: { userId: number }) {
  useUiLocale();
  const [copyStatus, setCopyStatus] = useState<"copied" | "failed" | null>(null);
  const connection = useQuery({
    queryKey: ["settings", "mcp", userId],
    queryFn: ({ signal }) => getMcpConnection({ signal }),
    retry: false,
  });
  const url = connection.data?.url;
  const claudeWeb = url ? canOfferClaudeWeb(new URL(url)) : false;
  const claudeCodeCommands = [
    `claude mcp add --transport http --scope user printstash ${url ?? ""}`,
    "claude mcp login printstash",
  ].join("\n");
  const codexCommands = [
    `codex mcp add printstash --url ${url ?? ""}`,
    "codex mcp login printstash",
  ].join("\n");
  const claude = new URL("https://claude.ai/customize/connectors");
  if (url) {
    claude.search = new URLSearchParams({
      modal: "add-custom-connector",
      connectorName: "PrintStash",
      connectorUrl: url,
    }).toString();
  }

  return (
    <SettingsCard
      id="mcp"
      title={uiText("MCP connection")}
      description={uiText("Connect an assistant with your PrintStash account.")}
    >
      <div>
        {connection.isPending ? (
          <p role="status" className="p-4 text-sm text-muted-foreground">
            {uiText("Loading MCP settings…")}
          </p>
        ) : connection.isError ? (
          <div className="flex items-center gap-3 p-4">
            <p role="alert" className="text-sm text-destructive">
              {uiText("Could not load MCP settings.")}
            </p>
            <Button variant="outline" onClick={() => void connection.refetch()}>
              {uiText("Retry")}
            </Button>
          </div>
        ) : !url ? (
          <p className="p-4 text-sm text-muted-foreground">
            {uiText("Remote MCP is disabled. Your PrintStash administrator can enable it.")}
          </p>
        ) : (
          <>
            <div className="settings-preference-row">
              <div className="min-w-0">
                <p>{uiText("MCP URL")}</p>
                <code className="settings-row-hint break-all">{url}</code>
                {copyStatus && (
                  <p role="status" className="settings-row-hint">
                    {copyStatus === "copied" ? uiText("Copied") : uiText("Could not copy MCP URL.")}
                  </p>
                )}
              </div>
              <Button
                variant="outline"
                size="sm"
                className="justify-self-end"
                onClick={() =>
                  void copyText(url).then(
                    () => setCopyStatus("copied"),
                    () => setCopyStatus("failed"),
                  )
                }
              >
                <Copy aria-hidden="true" />
                {uiText("Copy MCP URL")}
              </Button>
            </div>
            {claudeWeb && (
              <div className="settings-preference-row">
                <div>
                  <p>{uiText("Claude web")}</p>
                  <ol className="settings-row-hint list-decimal space-y-0.5 ps-4">
                    <li>{uiText("Verify the prefilled name and URL, then select Continue.")}</li>
                    <li>
                      {uiText("Keep the detected authentication settings and add the connector.")}
                    </li>
                    <li>{uiText("Select Connect and approve access in PrintStash.")}</li>
                  </ol>
                </div>
                <a
                  href={claude.href}
                  target="_blank"
                  rel="noopener noreferrer"
                  className={`${SETTINGS_BUTTON_PRIMARY} justify-self-end`}
                >
                  <ExternalLink aria-hidden="true" />
                  {uiText("Add to Claude")}
                </a>
              </div>
            )}
            <div className="settings-preference-row">
              <details className="col-span-full min-w-0">
                <summary className="w-fit cursor-pointer rounded-sm focus-visible:outline-ring">
                  {uiText("Claude Code")}
                </summary>
                <p className="settings-row-hint">
                  {uiText("Run these commands from a workstation that can reach PrintStash.")}
                </p>
                <pre className="mt-2 overflow-x-auto text-sm">
                  <code>{claudeCodeCommands}</code>
                </pre>
              </details>
            </div>
            <div className="settings-preference-row">
              <details className="col-span-full min-w-0">
                <summary className="w-fit cursor-pointer rounded-sm focus-visible:outline-ring">
                  {uiText("Codex")}
                </summary>
                <p className="settings-row-hint">
                  {uiText("Run these commands from a workstation that can reach PrintStash.")}
                </p>
                <pre className="mt-2 overflow-x-auto text-sm">
                  <code>{codexCommands}</code>
                </pre>
              </details>
            </div>
            {!claudeWeb && (
              <div className="settings-preference-row">
                <div>
                  <p>{uiText("Claude web")}</p>
                  <p className="settings-row-hint">
                    {uiText("Claude web requires a public HTTPS endpoint on port 443.")}
                  </p>
                </div>
              </div>
            )}
            <div className="settings-preference-row">
              <div>
                <p>ChatGPT</p>
                <p className="settings-row-hint">
                  {uiText("ChatGPT needs a reachable URL or a Secure MCP Tunnel.")}
                </p>
              </div>
              <a
                href="https://developers.openai.com/api/docs/guides/custom-mcp-server"
                target="_blank"
                rel="noopener noreferrer"
                className={`${SETTINGS_BUTTON} justify-self-end`}
              >
                <ExternalLink aria-hidden="true" />
                {uiText("ChatGPT setup")}
              </a>
            </div>
          </>
        )}
      </div>
    </SettingsCard>
  );
}
