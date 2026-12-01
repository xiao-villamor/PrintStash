import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Copy, ExternalLink } from "lucide-react";

import { SettingsCard } from "@/components/settings-card";
import { SETTINGS_BUTTON, SETTINGS_BUTTON_PRIMARY } from "@/components/settings-controls";
import { Button } from "@/components/ui/button";
import { copyText } from "@/lib/clipboard";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import {
  CHATGPT_MCP_SETUP,
  claudeMcpSetupUrl,
  mcpConnectionQuery,
  MCP_SETUP_GUIDE,
} from "@/lib/mcp-connection";

export function McpConnectionCard({ userId }: { userId: number }) {
  useUiLocale();
  const [copyStatus, setCopyStatus] = useState<"copied" | "failed" | null>(null);
  const connection = useQuery(mcpConnectionQuery(userId));
  const url = connection.data?.url;
  const claudeWeb = claudeMcpSetupUrl(url);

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
                  href={claudeWeb}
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
              <div>
                <p>{uiText("Claude Code and Codex")}</p>
                <p className="settings-row-hint">
                  {uiText("Connect from a workstation that can reach PrintStash.")}
                </p>
              </div>
              <a
                href={MCP_SETUP_GUIDE}
                target="_blank"
                rel="noopener noreferrer"
                className={`${SETTINGS_BUTTON} justify-self-end`}
              >
                <ExternalLink aria-hidden="true" />
                {uiText("Setup guide")}
              </a>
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
                <p>{uiText("ChatGPT")}</p>
                <p className="settings-row-hint">
                  {uiText("ChatGPT needs a reachable URL or a Secure MCP Tunnel.")}
                </p>
              </div>
              <a
                href={CHATGPT_MCP_SETUP}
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
