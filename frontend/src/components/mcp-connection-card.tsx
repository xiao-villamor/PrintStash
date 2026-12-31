import { ArrowUpRight } from "lucide-react";
import { SettingsCard, SettingsEmptyRow } from "@/components/settings-card";
import { CopyField, CopyMessageRow } from "@/components/settings/copy-field";
import { McpAccessRow, McpAddressButton } from "@/components/settings/mcp-access-row";
import { Button } from "@/components/ui/button";
import { ErrorState } from "@/components/ui/error-state";
import { userMessage } from "@/lib/errors";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import {
  CHATGPT_MCP_GUIDE,
  MCP_GUIDE,
  claudeConnectorUrl,
  isCloudMcpAddress,
  useMcpConnection,
} from "@/lib/mcp-setup";

function AssistantRow({
  name,
  detail,
  link,
}: {
  name: string;
  detail: string;
  link?: { href: string; label: string };
}) {
  return (
    <div className="settings-list-row">
      <div>
        <p className="text-sm font-medium">{name}</p>
        <p className="text-field text-muted-foreground">{detail}</p>
      </div>
      {link && (
        <div>
          <Button asChild variant="outline" size="sm">
            <a
              href={link.href}
              target="_blank"
              rel="noopener noreferrer"
              aria-label={`${link.label}: ${name}`}
            >
              {link.label}
              <ArrowUpRight className="size-4 text-muted-foreground" aria-hidden />
            </a>
          </Button>
        </div>
      )}
    </div>
  );
}

function ConnectionRows({ url, admin }: { url: string; admin: boolean }) {
  const claude = claudeConnectorUrl(url);
  return (
    <>
      <CopyField
        label={uiText("Server address")}
        detail={uiText("Paste it in any assistant that supports MCP.")}
        value={url}
        copyLabel={uiText("Copy MCP URL")}
        failed={uiText("Could not copy MCP URL.")}
        action={admin && <McpAddressButton />}
      />
      <AssistantRow
        name="Claude"
        detail={
          claude
            ? uiText("Opens Claude with the address filled in.")
            : uiText("Claude web requires a public HTTPS endpoint on port 443.")
        }
        link={claude ? { href: claude, label: uiText("Add to Claude") } : undefined}
      />
      <AssistantRow
        name="ChatGPT"
        detail={uiText("Needs an address ChatGPT can reach, or a secure tunnel.")}
        link={{ href: CHATGPT_MCP_GUIDE, label: uiText("Setup guide") }}
      />
      {isCloudMcpAddress(url) && (
        <CopyMessageRow
          label={uiText("mcp.muse.name")}
          detail={uiText("mcp.muse.detail")}
          value={uiText("mcp.muse.message", { url })}
          copyLabel={uiText("mcp.muse.copy")}
          failed={uiText("Could not copy.")}
        />
      )}
      <AssistantRow
        name={uiText("Claude Code and Codex")}
        detail={uiText("Connect from a computer that can reach this PrintStash.")}
        link={{ href: MCP_GUIDE, label: uiText("Setup guide") }}
      />
    </>
  );
}

/** Whether assistants can connect, where they do it, and how each one is set up. */
export function McpConnectionCard({ userId, admin }: { userId: number; admin: boolean }) {
  useUiLocale();
  const connection = useMcpConnection(userId);
  const url = connection.data?.url;

  return (
    <SettingsCard
      id="mcp"
      title={uiText("AI assistants")}
      description={uiText(
        "Let an assistant search and work with your library over MCP, with the access you have.",
      )}
    >
      {admin && <McpAccessRow />}
      {connection.isPending ? (
        <p role="status" className="py-4 text-sm text-muted-foreground">
          {uiText("Loading MCP settings…")}
        </p>
      ) : connection.isError ? (
        <ErrorState
          layout="inline"
          className="my-4"
          title={uiText("Could not load MCP settings.")}
          message={userMessage(connection.error)}
          onRetry={() => void connection.refetch()}
          retrying={connection.isFetching}
        />
      ) : url ? (
        <ConnectionRows url={url} admin={admin} />
      ) : (
        !admin && (
          <SettingsEmptyRow>
            {uiText("Assistants are turned off. Your PrintStash administrator can turn them on.")}
          </SettingsEmptyRow>
        )
      )}
    </SettingsCard>
  );
}
