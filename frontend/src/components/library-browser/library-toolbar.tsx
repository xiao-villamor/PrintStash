import { startTransition, type ReactNode } from "react";
import {
  Check,
  FolderTree,
  ListChecks,
  MoreHorizontal,
  Plus,
  ScanSearch,
  Share2,
} from "lucide-react";
import { LibraryFilterControl } from "@/components/library-filter-control";
import { LibraryStatusFilters } from "@/components/library-status-filters";
import { Button } from "@/components/ui/button";
import { DropdownMenu } from "@/components/ui/dropdown-menu";
import { Link } from "@/lib/link";
import { useI18n } from "@/lib/i18n";
import { translateUiText, uiText } from "@/lib/locale";
import type { ModelSort } from "@/types";
import type { LibraryFolderLayout } from "./library-folder-layout";
import type { LibraryAddress } from "./use-library-address";
import type {
  LibraryCatalogs,
  LibraryFacets,
  useLibraryStatusCounts,
} from "./use-library-filter-options";
import type { LibrarySelection } from "./use-library-selection";
import type { ToolbarMenu } from "./use-toolbar-menu";

const SORT_OPTIONS: { value: ModelSort; label: string }[] = [
  {
    value: "relevance",
    get label() {
      return uiText("aiSearch.relevance");
    },
  },
  {
    value: "date-desc",
    get label() {
      return uiText("Newest");
    },
  },
  {
    value: "date-asc",
    get label() {
      return uiText("Oldest");
    },
  },
  {
    value: "name-asc",
    get label() {
      return uiText("Name A–Z");
    },
  },
  {
    value: "name-desc",
    get label() {
      return uiText("Name Z–A");
    },
  },
  {
    value: "success-desc",
    get label() {
      return uiText("Best success rate");
    },
  },
  {
    value: "printed-desc",
    get label() {
      return uiText("Recently printed");
    },
  },
  {
    value: "duration-asc",
    get label() {
      return uiText("Shortest print");
    },
  },
  {
    value: "filament-asc",
    get label() {
      return uiText("Least filament");
    },
  },
  {
    value: "cost-asc",
    get label() {
      return uiText("Lowest cost");
    },
  },
];

/** The filter picker; its catalogs are read when it first opens. */
export function LibraryFilterButton({
  address,
  catalogs,
  facets,
  activeCount,
  onReset,
}: {
  address: LibraryAddress;
  catalogs: LibraryCatalogs;
  facets: LibraryFacets;
  activeCount: number;
  onReset: () => void;
}) {
  const { enabled, tags, tagsQuery, printers } = catalogs;
  return (
    <LibraryFilterControl
      className="shrink-0"
      activeCount={activeCount}
      onOpen={() => {
        if (!enabled) startTransition(catalogs.request);
      }}
      filters={address.filters}
      facets={facets.data}
      tags={tags}
      printers={printers}
      canViewPrinters={address.canViewPrinters}
      loading={!enabled || facets.isLoading || tagsQuery.isLoading}
      error={facets.isError || tagsQuery.isError}
      onRetry={() => {
        void facets.refetch();
        void tagsQuery.refetch();
      }}
      onChange={address.setStructured}
      onReset={onReset}
    />
  );
}

/** Similar Models, documents and, beside Models, a new multipart set. */
export function LibraryMoreActions({
  address,
  menu: { setOpen },
  canCreate,
  onNewMultipart,
  onShare,
}: {
  address: LibraryAddress;
  menu: ToolbarMenu;
  canCreate: boolean;
  onNewMultipart: () => void;
  /** Shares the open folder; absent where there is none this account may share. */
  onShare?: () => void;
}) {
  const { t } = useI18n();
  return (
    <>
      {onShare && (
        <Button
          variant="ghost"
          role="menuitem"
          className="w-full justify-start"
          onClick={() => {
            setOpen(false);
            onShare();
          }}
        >
          <Share2 className="h-4 w-4" aria-hidden />
          {uiText("sharing.shareCollection")}
        </Button>
      )}
      <Button variant="ghost" role="menuitem" className="w-full justify-start" asChild>
        <Link href="/library/similar" onClick={() => setOpen(false)}>
          <ScanSearch className="h-4 w-4" aria-hidden />
          {t("similarity.title")}
        </Link>
      </Button>
      <Button
        variant="ghost"
        role="menuitem"
        className="w-full justify-start"
        onClick={() => {
          setOpen(false);
          address.setParam("v", "docs");
        }}
      >
        {t("vault.documents")}
      </Button>
      {address.section === "models" && (
        <Button
          variant="ghost"
          role="menuitem"
          className="w-full justify-start"
          disabled={!canCreate}
          onClick={() => {
            setOpen(false);
            onNewMultipart();
          }}
        >
          <Plus className="h-4 w-4" aria-hidden />
          {t("multipart.new")}
        </Button>
      )}
    </>
  );
}

/** The toolbar of a folder whose content is only folders. */
export function CollectionOverviewToolbar({
  menu: { open, setOpen, toggleFrom },
  moreActions,
  filters,
  selection,
}: {
  menu: ToolbarMenu;
  moreActions: ReactNode;
  filters: ReactNode;
  selection: LibrarySelection | null;
}) {
  const { t } = useI18n();
  return (
    <div className="collection-overview-toolbar flex flex-wrap items-center justify-between gap-4">
      <div className="min-w-0">
        <h2 className="text-base font-semibold">{uiText("library.collectionOverview.title")}</h2>
        <p className="mt-1 text-sm text-muted-foreground">
          {uiText("library.collectionOverview.help")}
        </p>
      </div>
      <div className="collection-overview-actions flex flex-wrap items-center gap-2">
        {filters}
        {selection && (
          <div
            role="group"
            aria-label={t("vault.libraryTools")}
            className="flex shrink-0 items-center"
          >
            <Button
              variant="ghost"
              size="xs"
              className="aria-pressed:bg-accent aria-pressed:text-accent-foreground"
              aria-pressed={selection.active}
              aria-label={uiText("Select")}
              onClick={selection.active ? selection.clear : selection.start}
            >
              <ListChecks className="h-3.5 w-3.5 shrink-0" aria-hidden />
              <span className="library-toolbar-label">{uiText("Select")}</span>
            </Button>
          </div>
        )}
        <DropdownMenu
          open={open}
          onOpenChange={setOpen}
          align="end"
          portal
          trigger={
            <Button
              variant="ghost"
              size="icon-sm"
              className="h-9 w-9"
              aria-label={t("nav.more")}
              aria-haspopup="menu"
              aria-expanded={open}
              onClick={(event) => toggleFrom(event.currentTarget)}
            >
              <MoreHorizontal className="h-4 w-4" aria-hidden />
            </Button>
          }
          contentClassName="w-64 border border-border bg-popover p-1 shadow-lg"
        >
          {moreActions}
        </DropdownMenu>
      </div>
    </div>
  );
}

/** Status, scope and filters on one side of the Models; order and more actions on the other. */
export function LibraryToolbar({
  address,
  status,
  scope,
  menu: { open, setOpen, opener, openFrom, toggleFrom },
  moreActions,
  filters,
}: {
  address: LibraryAddress;
  status: ReturnType<ReturnType<typeof useLibraryStatusCounts>> & { onIntent: () => void };
  scope: Pick<LibraryFolderLayout, "showsScopeToggle"> & {
    includesSubfolders: boolean;
    disabled: boolean;
  };
  menu: ToolbarMenu;
  moreActions: ReactNode;
  filters: ReactNode;
}) {
  const { locale, t } = useI18n();
  const ScopeIcon = scope.includesSubfolders ? Check : FolderTree;
  return (
    <DropdownMenu
      open={open}
      returnFocusRef={opener}
      onOpenChange={setOpen}
      portal
      align="end"
      contentClassName="w-64 border border-border bg-popover p-1 text-popover-foreground shadow-lg"
      trigger={
        <div
          onContextMenu={(event) => {
            event.preventDefault();
            openFrom(document.activeElement);
          }}
          onKeyDown={(event) => {
            if (event.shiftKey && event.key === "F10") {
              event.preventDefault();
              openFrom(event.target);
            }
          }}
          className="library-model-toolbar flex min-w-0 flex-wrap items-center gap-2"
        >
          <h2 className="sr-only">{t("vault.models")}</h2>
          <div className="library-toolbar-filters flex min-w-0 flex-wrap items-center gap-2">
            {address.section === "models" && (
              <LibraryStatusFilters
                value={address.structured.revision_status}
                counts={status.counts}
                total={status.total}
                onChange={(value) => address.setStructured("revision_status", value)}
                onIntent={status.onIntent}
              />
            )}
            {scope.showsScopeToggle && (
              <Button
                type="button"
                variant="outline"
                size="xs"
                aria-pressed={scope.includesSubfolders}
                aria-label={uiText("Include subfolders")}
                disabled={scope.disabled}
                onClick={() => address.setParam("scope", scope.includesSubfolders ? "here" : "all")}
                className="aria-pressed:bg-accent aria-pressed:text-accent-foreground dark:aria-pressed:bg-surface-bright dark:aria-pressed:hover:bg-surface-bright"
              >
                <ScopeIcon className="h-3.5 w-3.5 shrink-0" aria-hidden />
                <span className="library-toolbar-label">{uiText("Include subfolders")}</span>
              </Button>
            )}
            {filters}
          </div>
          <div className="library-display-controls ml-auto flex min-w-0 flex-wrap items-center gap-2">
            <select
              aria-label={uiText("Sort models")}
              className="library-toolbar-sort h-8 w-32 max-w-full px-2 text-xs text-foreground"
              value={address.sort}
              onChange={(event) => {
                const option = SORT_OPTIONS.find((item) => item.value === event.target.value);
                if (option) address.selectSort(option.value);
              }}
            >
              {SORT_OPTIONS.map((option) => (
                <option key={option.value} value={option.value}>
                  {translateUiText(locale, option.label)}
                </option>
              ))}
            </select>
            <Button
              type="button"
              variant="ghost"
              size="icon-sm"
              data-menu-trigger
              aria-haspopup="menu"
              aria-expanded={open}
              aria-label={t("nav.more")}
              onClick={(event) => toggleFrom(event.currentTarget)}
            >
              <MoreHorizontal className="h-4 w-4" aria-hidden />
            </Button>
          </div>
        </div>
      }
    >
      {moreActions}
    </DropdownMenu>
  );
}
