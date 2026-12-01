import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Copy, ExternalLink } from "lucide-react";

import { SettingsCard } from "@/components/settings-card";
import { Button, buttonVariants } from "@/components/ui/button";
import { getMcpConnection } from "@/lib/api/config";
import { copyText } from "@/lib/clipboard";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";

export function McpConnectionCard({ userId }: { userId: number }) {
  useUiLocale();
  const [copyStatus, setCopyStatus] = useState<"copied" | "failed" | null>(null);
  const connection = useQuery({
    queryKey: ["settings", "mcp", userId],
    queryFn: ({ signal }) => getMcpConnection({ signal }),
    retry: false,
  });
  const url = connection.data?.url;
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
      description={uiText("Connect an assistant to your PrintStash library with single sign-on.")}
    >
      <div className="space-y-3 p-4">
        {connection.isPending ? (
          <p role="status" className="text-sm text-muted-foreground">
            {uiText("Loading MCP settings…")}
          </p>
        ) : connection.isError ? (
          <div className="flex items-center gap-3">
            <p role="alert" className="text-sm text-destructive">
              {uiText("Could not load MCP settings.")}
            </p>
            <Button variant="outline" onClick={() => void connection.refetch()}>
              {uiText("Retry")}
            </Button>
          </div>
        ) : !url ? (
          <p className="text-sm text-muted-foreground">
            {uiText("Remote MCP is disabled. Your PrintStash administrator can enable it.")}
          </p>
        ) : (
          <>
            <div className="flex flex-wrap items-center gap-2">
              <code className="min-w-0 break-all text-sm">{url}</code>
              <Button
                variant="outline"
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
              {copyStatus && (
                <span role="status" className="text-sm text-muted-foreground">
                  {copyStatus === "copied" ? uiText("Copied") : uiText("Could not copy MCP URL.")}
                </span>
              )}
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <a
                href={claude.href}
                target="_blank"
                rel="noopener noreferrer"
                className={buttonVariants()}
              >
                <ExternalLink aria-hidden="true" />
                {uiText("Add to Claude")}
              </a>
              <a
                href="https://developers.openai.com/api/docs/guides/custom-mcp-server"
                target="_blank"
                rel="noopener noreferrer"
                className={buttonVariants({ variant: "outline" })}
              >
                <ExternalLink aria-hidden="true" />
                {uiText("ChatGPT setup")}
              </a>
            </div>
            <p className="text-sm text-muted-foreground">
              {uiText("For ChatGPT, paste the MCP URL into Add custom MCP server.")}
            </p>
            <p className="text-sm text-muted-foreground">
              {uiText("For Codex, run these commands to add PrintStash and sign in.")}
            </p>
            <pre className="overflow-x-auto text-sm">
              <code>{codexCommands}</code>
            </pre>
          </>
        )}
      </div>
    </SettingsCard>
  );
}
