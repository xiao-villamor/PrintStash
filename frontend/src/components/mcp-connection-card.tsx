import { ExternalLink } from "lucide-react";
import { SettingsCard, SettingsEmptyRow } from "@/components/settings-card";
import { CopyField } from "@/components/settings/copy-field";
import { Button } from "@/components/ui/button";
import { ErrorState } from "@/components/ui/error-state";
import { userMessage } from "@/lib/errors";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import {
  CHATGPT_MCP_GUIDE,
  MCP_GUIDE,
  claudeConnectorUrl,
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
              <ExternalLink className="size-3.5 text-muted-foreground" aria-hidden />
            </a>
          </Button>
        </div>
      )}
    </div>
  );
}

/** Where an assistant connects to this PrintStash, and how each one is set up. */
export function McpConnectionCard({ userId, admin }: { userId: number; admin: boolean }) {
  useUiLocale();
  const connection = useMcpConnection(userId);
  const url = connection.data?.url;
  const claude = url ? claudeConnectorUrl(url) : null;

  return (
    <SettingsCard
      id="mcp"
      title={uiText("AI assistants")}
      description={uiText(
        "Let an assistant search and work with your library over MCP, with the access you have.",
      )}
    >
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
      ) : !url ? (
        <SettingsEmptyRow
          action={
            <Button asChild variant="outline" size="sm">
              <a href={MCP_GUIDE} target="_blank" rel="noopener noreferrer">
                {uiText("Setup guide")}
                <ExternalLink className="size-3.5 text-muted-foreground" aria-hidden />
              </a>
            </Button>
          }
        >
          {admin
            ? uiText(
                "Assistants cannot connect yet. Set VAULT_MCP_PUBLIC_URL to your public HTTPS address ending in /mcp, then restart PrintStash.",
              )
            : uiText("Remote MCP is disabled. Your PrintStash administrator can enable it.")}
        </SettingsEmptyRow>
      ) : (
        <>
          <CopyField
            label={uiText("Server address")}
            detail={uiText("Paste it in any assistant that supports MCP.")}
            value={url}
            copyLabel={uiText("Copy MCP URL")}
            failed={uiText("Could not copy MCP URL.")}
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
          <AssistantRow
            name={uiText("Claude Code and Codex")}
            detail={uiText("Connect from a computer that can reach this PrintStash.")}
            link={{ href: MCP_GUIDE, label: uiText("Setup guide") }}
          />
        </>
      )}
    </SettingsCard>
  );
}
