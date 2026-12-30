/** Shared ZIP/library selection UI; callers own browsing, permissions and pagination. */
import { useState, type ReactNode } from "react";
import { Check, ChevronRight, Folder, Search } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { cn } from "@/lib/utils";
import { folderMove, FOLDER_MOVE_CLASS, type FolderMove } from "@/lib/folder-transition";

export function SelectionBrowserSearch({
  query,
  onQueryChange,
  searchLabel,
}: {
  query: string;
  onQueryChange: (query: string) => void;
  searchLabel: string;
}) {
  return (
    <div className="relative">
      <Search
        className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground"
        aria-hidden
      />
      <Input
        autoFocus
        className="pl-9"
        aria-label={searchLabel}
        placeholder={searchLabel}
        value={query}
        onKeyDown={(event) => {
          if (event.key === "Enter") event.preventDefault();
        }}
        maxLength={128}
        onChange={(event) => onQueryChange(event.target.value)}
      />
    </div>
  );
}

export function SelectionBrowserActions({
  selectLabel,
  clearLabel,
  onSelectAll,
  onClear,
  selectDisabled,
  clearDisabled,
}: {
  selectLabel: string;
  clearLabel: string;
  onSelectAll: () => void;
  onClear: () => void;
  selectDisabled: boolean;
  clearDisabled: boolean;
}) {
  return (
    <div className="flex flex-wrap items-center gap-1">
      <Button
        type="button"
        variant="outline"
        size="sm"
        disabled={selectDisabled}
        onClick={onSelectAll}
      >
        {selectLabel}
      </Button>
      <Button type="button" variant="ghost" size="sm" disabled={clearDisabled} onClick={onClear}>
        {clearLabel}
      </Button>
    </div>
  );
}

export function SelectionBrowserBreadcrumbs({
  label,
  items,
  count,
}: {
  label: string;
  count?: ReactNode;
  items: Array<{ key: string; label: string; current: boolean; onClick: () => void }>;
}) {
  return (
    <nav
      aria-label={label}
      className="flex h-9 min-w-0 shrink-0 items-center gap-1 overflow-x-auto text-sm"
    >
      {items.map((item, index) => (
        <span key={item.key} className="flex min-w-0 shrink-0 items-center gap-1">
          {index > 0 && (
            <ChevronRight className="h-4 w-4 shrink-0 text-muted-foreground" aria-hidden />
          )}
          <Button
            type="button"
            variant="ghost"
            size="sm"
            className="max-w-64 justify-start text-left"
            title={item.label}
            onClick={item.onClick}
            aria-current={item.current ? "page" : undefined}
          >
            <span className="truncate">{item.label}</span>
          </Button>
        </span>
      ))}
      {count && <span className="shrink-0 text-muted-foreground">{count}</span>}
    </nav>
  );
}

/** A stable scroll area: wait for a complete page, then move its contents as one group. */
export function SelectionBrowserViewport({
  path,
  pageKey,
  loading = false,
  loadingLabel,
  className,
  children,
}: {
  path: string;
  pageKey: string;
  loading?: boolean;
  loadingLabel?: string;
  className?: string;
  children: ReactNode;
}) {
  const [location, setLocation] = useState<{ path: string; move: FolderMove }>({
    path,
    move: "jump",
  });
  if (location.path !== path) {
    setLocation({ path, move: folderMove(location.path, path) });
  }
  return (
    <div
      data-selection-viewport
      aria-busy={loading}
      className={cn(
        "h-72 min-h-0 min-w-0 shrink overflow-y-auto overflow-x-hidden overscroll-contain pr-1",
        className,
      )}
    >
      {loading ? (
        <div className="fade-in flex h-full min-h-28 items-center justify-center">
          <p role="status" className="text-sm text-muted-foreground">
            {loadingLabel}
          </p>
        </div>
      ) : (
        <div key={pageKey} className={FOLDER_MOVE_CLASS[location.move]}>
          {children}
        </div>
      )}
    </div>
  );
}

function SelectionMark({ selected }: { selected: boolean }) {
  return (
    <span
      className={cn(
        "flex h-6 w-6 shrink-0 items-center justify-center rounded border border-input",
        selected ? "bg-accent text-accent-foreground" : "bg-card",
      )}
      aria-hidden
    >
      {selected && <Check className="h-4 w-4" />}
    </span>
  );
}

export function SelectionFolderCard({
  name,
  path,
  openLabel,
  onOpen,
  summary,
  icon,
  selection,
}: {
  name: string;
  path: string;
  openLabel: string;
  onOpen: () => void;
  summary: ReactNode;
  /** Replaces the folder icon, for a folder that is something else (an archive). */
  icon?: ReactNode;
  selection?: {
    selected: boolean;
    partial: boolean;
    label: string;
    disabled?: boolean;
    pending?: boolean;
    onToggle: () => void;
  };
}) {
  return (
    <div
      className={cn(
        "flex h-28 flex-col justify-between gap-2 rounded-lg border border-border p-3",
        selection?.selected
          ? "bg-accent text-accent-foreground"
          : selection?.partial
            ? "bg-accent/50 text-accent-foreground"
            : "bg-card text-card-foreground",
      )}
    >
      <div className="flex min-w-0 items-start gap-2">
        <Button
          type="button"
          variant="ghost"
          className="h-auto min-w-0 flex-1 justify-start gap-2 whitespace-normal p-0 text-left hover:bg-transparent"
          aria-label={openLabel}
          title={path}
          onClick={onOpen}
        >
          {icon ?? <Folder className="h-5 w-5 shrink-0 text-muted-foreground" aria-hidden />}
          <span className="line-clamp-2 break-words text-sm font-medium">{name}</span>
        </Button>
        {selection && (
          <Button
            type="button"
            variant="ghost"
            size="icon"
            className="-mt-2 w-7 shrink-0"
            disabled={selection.disabled}
            aria-busy={selection.pending}
            aria-pressed={selection.selected}
            aria-label={selection.label}
            onClick={selection.onToggle}
          >
            <SelectionMark selected={selection.selected} />
          </Button>
        )}
      </div>
      <p className="text-xs text-muted-foreground">{summary}</p>
    </div>
  );
}

export function SelectionItemCard({
  name,
  label,
  title,
  icon,
  picture,
  summary,
  selected,
  disabled,
  onToggle,
}: {
  name: string;
  label: string;
  title: string;
  icon?: ReactNode;
  picture?: ReactNode;
  summary?: ReactNode;
  selected: boolean;
  disabled?: boolean;
  onToggle: () => void;
}) {
  const mark = <SelectionMark selected={selected} />;
  return (
    <button
      type="button"
      aria-pressed={selected}
      aria-label={label}
      disabled={disabled}
      onClick={onToggle}
      className={cn(
        "flex h-full w-full gap-3 rounded-lg border border-border text-left transition-transform duration-press active:scale-[0.99] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:cursor-disabled disabled:opacity-50",
        picture ? "min-h-19 items-center p-2" : "min-h-28 p-3",
        selected
          ? "bg-accent text-accent-foreground"
          : "bg-card text-card-foreground hover:bg-muted",
      )}
    >
      {picture && (
        <span className="h-14.5 w-19.5 shrink-0 overflow-hidden rounded-md bg-muted">
          {picture}
        </span>
      )}
      <span
        className={cn(
          "flex min-w-0 flex-1 flex-col",
          picture ? "gap-0.5" : "h-full justify-between gap-2",
        )}
      >
        {icon && (
          <span className="flex w-full items-start justify-between gap-2">
            {icon}
            {mark}
          </span>
        )}
        <span
          className={cn("line-clamp-2 break-words text-sm font-medium", picture && "leading-snug")}
          title={title}
        >
          {name}
        </span>
        {summary && <span className="truncate text-xs text-muted-foreground">{summary}</span>}
      </span>
      {!icon && mark}
    </button>
  );
}
