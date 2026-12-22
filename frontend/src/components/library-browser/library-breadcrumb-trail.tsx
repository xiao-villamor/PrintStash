import { useState } from "react";
import { Folder, History } from "lucide-react";
import { CollectionBreadcrumbs } from "@/components/collection-breadcrumbs";
import { LibraryBreadcrumbs } from "@/components/collections-pane";
import { Button } from "@/components/ui/button";
import { DropdownMenu } from "@/components/ui/dropdown-menu";
import { useRecentFolders } from "@/features/library/collection-navigation";
import { uiText } from "@/lib/locale";
import type { LibraryAddress } from "./use-library-address";
import type { LibraryDestination } from "./use-library-destination";
import type { LibraryNavigation } from "./use-library-navigation";
import type { LibraryResult } from "./use-library-result";

function RecentFolders({
  address,
  recent,
  open,
  setOpen,
  onOpen,
}: {
  address: LibraryAddress;
  recent: ReturnType<typeof useRecentFolders>;
  open: boolean;
  setOpen: (open: boolean) => void;
  onOpen: LibraryNavigation["openCollection"];
}) {
  if (!recent.hasFolders && !open) return null;
  const elsewhere = recent.folders.filter((folder) =>
    address.collectionId === null
      ? folder.path !== address.collection
      : folder.id !== address.collectionId,
  );
  return (
    <DropdownMenu
      className="ml-2 shrink-0 border-l border-border pl-2"
      open={open}
      onOpenChange={setOpen}
      align="start"
      trigger={
        <Button
          type="button"
          variant="ghost"
          size="sm"
          data-menu-trigger
          aria-haspopup="menu"
          aria-expanded={open}
          aria-label={uiText("Recent")}
          onClick={() => setOpen(!open)}
          className="h-7 gap-1.5 px-2 text-xs font-normal text-muted-foreground"
        >
          <History className="h-3.5 w-3.5" aria-hidden />
          <span className="hidden @xl/trail:inline">{uiText("Recent")}</span>
        </Button>
      }
      contentClassName="w-64 max-w-[calc(100vw-2rem)] border border-border bg-popover p-1 text-popover-foreground shadow-lg"
    >
      <p className="px-2.5 py-1.5 font-mono text-3xs uppercase tracking-wider text-muted-foreground">
        {uiText("Recent folders")}
      </p>
      {recent.pending && (
        <p role="status" className="px-2.5 py-2 text-xs text-muted-foreground">
          {uiText("Loading…")}
        </p>
      )}
      {!recent.pending && recent.unavailable && (
        <div className="flex items-center justify-between gap-2 px-2.5 py-2 text-xs">
          <span role="status">{uiText("Unavailable")}</span>
          {recent.canRetry && (
            <Button type="button" variant="ghost" size="xs" onClick={recent.retry}>
              {uiText("Retry")}
            </Button>
          )}
        </div>
      )}
      {elsewhere.map((folder) => (
        <button
          key={folder.id ?? folder.path}
          title={folder.label}
          role="menuitem"
          type="button"
          onClick={() => {
            onOpen(folder.path, folder.id);
            setOpen(false);
          }}
          className="flex w-full items-center gap-2 rounded px-2.5 py-2 text-left text-xs transition-colors hover:bg-popover-hover focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        >
          <Folder className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />
          <span className="min-w-0 truncate">{folder.label}</span>
        </button>
      ))}
      <button
        type="button"
        role="menuitem"
        onClick={() => {
          recent.clear();
          setOpen(false);
        }}
        className="mt-1 w-full border-t border-border px-2.5 py-2 text-left text-xs text-muted-foreground transition-colors hover:bg-popover-hover hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
      >
        {uiText("Clear recent folders")}
      </button>
    </DropdownMenu>
  );
}

/**
 * The way to the displayed folder, and back to the ones visited before. Visits
 * are recorded as lookups confirm them, even while the shell offers no host.
 */
export function LibraryBreadcrumbTrail({
  address,
  destination,
  result,
  verifiedId,
  onOpen,
}: {
  address: LibraryAddress;
  destination: LibraryDestination;
  result: LibraryResult;
  verifiedId: number | null;
  onOpen: LibraryNavigation["openCollection"];
}) {
  const [open, setOpen] = useState(false);
  const recent = useRecentFolders(destination.visit, open, verifiedId);
  return (
    <LibraryBreadcrumbs>
      <CollectionBreadcrumbs items={result.snapshot?.breadcrumbs ?? []} onNavigate={onOpen}>
        <RecentFolders
          address={address}
          recent={recent}
          open={open}
          setOpen={setOpen}
          onOpen={onOpen}
        />
      </CollectionBreadcrumbs>
    </LibraryBreadcrumbs>
  );
}
