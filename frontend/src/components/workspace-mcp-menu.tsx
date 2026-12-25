import { Fragment, useState } from "react";
import { ChevronRight, ExternalLink, Plug } from "lucide-react";

import { DropdownMenu } from "@/components/ui/dropdown-menu";
import { uiText } from "@/lib/locale";
import {
  CHATGPT_MCP_GUIDE,
  MCP_GUIDE,
  claudeConnectorUrl,
  useMcpConnection,
} from "@/lib/mcp-setup";

const itemClass =
  "flex min-h-9 w-full items-center gap-2.5 rounded-md px-2.5 py-1 text-start text-field hover:bg-muted focus-visible:bg-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring max-md:min-h-11 pointer-coarse:min-h-11";

export function WorkspaceMcpMenu({
  userId,
  onNavigate,
}: {
  userId: number;
  onNavigate: () => void;
}) {
  const [open, setOpen] = useState(false);
  const connection = useMcpConnection(userId, open);
  const claude = connection.isSuccess ? claudeConnectorUrl(connection.data.url) : null;
  const label = uiText("Connect MCP");
  const providers = [
    {
      label: uiText("Claude"),
      hint: connection.isPending
        ? uiText("Loading MCP settings…")
        : claude
          ? uiText("Prefill with your public MCP URL")
          : uiText("Setup guide"),
      href: connection.isPending ? undefined : (claude ?? `${MCP_GUIDE}#claude-on-the-web`),
    },
    { label: uiText("ChatGPT"), hint: uiText("Manual setup"), href: CHATGPT_MCP_GUIDE },
    { label: uiText("Other AI assistants"), href: MCP_GUIDE, dividerBefore: true },
  ];

  return (
    <DropdownMenu
      open={open}
      onOpenChange={setOpen}
      aria-label={label}
      submenu
      portal
      align="start"
      className="col-span-full"
      contentClassName="w-max min-w-52 border border-border bg-popover p-1.5 text-popover-foreground shadow-xl"
      trigger={
        <button
          type="button"
          role="menuitem"
          data-menu-trigger
          aria-haspopup="menu"
          aria-expanded={open}
          className={itemClass}
          onClick={() => setOpen(!open)}
        >
          <Plug className="h-4 w-4 shrink-0 text-muted-foreground" strokeWidth={1.6} aria-hidden />
          <span className="flex-1">{label}</span>
          <ChevronRight
            className="h-4 w-4 shrink-0 text-muted-foreground rtl:rotate-180"
            aria-hidden
          />
        </button>
      }
    >
      {providers.map(({ label: name, hint, href, dividerBefore }) => (
        <Fragment key={name}>
          {dividerBefore && <div role="separator" className="mx-0.5 my-1 border-t border-border" />}
          <a
            href={href}
            role="menuitem"
            title={hint}
            aria-disabled={!href || undefined}
            target="_blank"
            rel="noopener noreferrer"
            className={`${itemClass} aria-disabled:text-muted-foreground`}
            onClick={() => {
              if (!href) return;
              setOpen(false);
              onNavigate();
            }}
          >
            <span className="min-w-0 flex-1">{name}</span>
            {href && (
              <ExternalLink
                className="h-4 w-4 shrink-0 text-muted-foreground"
                strokeWidth={1.6}
                aria-hidden
              />
            )}
          </a>
        </Fragment>
      ))}
    </DropdownMenu>
  );
}
