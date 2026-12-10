"use client";

import { uiText } from "@/lib/locale";
import { useUiLocale } from "@/lib/i18n";
import { useLibraryStartup } from "@/lib/library-startup-context";
import { useNavigationShell } from "@/lib/navigation-shell";
import { useCollectionsPane } from "@/lib/collections-pane-context";

import { useEffect, useMemo, useRef, useState } from "react";
import {
  Bookmark,
  BookmarkPlus,
  Check,
  ChevronDown,
  Copy,
  Pencil,
  RefreshCw,
  Search,
  Trash2,
} from "lucide-react";
import type { SavedViewRead } from "@/types";
import { Button } from "@/components/ui/button";
import { DropdownMenu } from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import { Modal } from "@/components/ui/modal";
import { ConfirmModal } from "@/components/ui/confirm-modal";
import { Localized } from "@/components/ui/localized";
import { cn } from "@/lib/utils";

const RECENT_KEY = "ps-recent-saved-views";

/**
 * Decode the persisted recent-view list. Anything that is not an integer id
 * (hand-edited storage, a payload from an older schema) is discarded rather
 * than trusted, so the rest of the component only ever sees view ids.
 */
function parseRecentIds(raw: string | null): number[] {
  if (raw === null) return [];
  try {
    const parsed = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    return parsed.filter((id) => Number.isInteger(id));
  } catch {
    return [];
  }
}

function readRecent(): number[] {
  if (!("localStorage" in globalThis)) return [];
  return parseRecentIds(localStorage.getItem(RECENT_KEY));
}

export function SavedViewSelector({
  views,
  activeId,
  modified = false,
  readState = { status: "ready" },
  onSelect,
  onCreate,
  onUpdate,
  onRename,
  onDuplicate,
  onDelete,
  align = "end",
  triggerClassName,
  triggerRole,
  triggerSize = "xs",
  triggerVariant = "outline",
  railTrigger = false,
}: {
  views: SavedViewRead[];
  activeId: number | null;
  modified?: boolean;
  readState?: { status: "ready" | "loading" } | { status: "error"; retry: () => void };
  onSelect: (view: SavedViewRead) => void;
  onCreate: () => void;
  onUpdate: (view: SavedViewRead) => Promise<void>;
  onRename: (view: SavedViewRead, name: string) => Promise<void>;
  onDuplicate: (view: SavedViewRead) => Promise<void>;
  onDelete: (view: SavedViewRead) => Promise<void>;
  align?: "start" | "end";
  triggerClassName?: string;
  triggerRole?: "menuitem";
  triggerSize?: "xs" | "sm";
  triggerVariant?: "outline" | "ghost";
  railTrigger?: boolean;
}) {
  const locale = useUiLocale();
  const { request: requestStartup } = useLibraryStartup();
  const pane = useCollectionsPane();
  const railExpanded = railTrigger && pane?.open && pane.mode === "views";
  const { savedViewsRequest, consumeSavedViewsRequest, setSavedViewsOpen } = useNavigationShell();
  const [localOpen, setLocalOpen] = useState(false);
  const sidebarAnchor =
    railExpanded && savedViewsRequest?.kind === "sidebar" ? savedViewsRequest.anchor : null;
  const open = localOpen || (railTrigger && savedViewsRequest?.kind === "rail") || !!sidebarAnchor;
  const compactActions = sidebarAnchor !== null && readState.status === "ready" && !views.length;
  useEffect(() => {
    if (!railTrigger || !savedViewsRequest) return;
    if (savedViewsRequest.kind === "sidebar" && !railExpanded) {
      consumeSavedViewsRequest();
      return;
    }
    requestStartup("saved-views");
  }, [railTrigger, savedViewsRequest, railExpanded, consumeSavedViewsRequest, requestStartup]);
  useEffect(() => {
    if (!railTrigger) return;
    return () => consumeSavedViewsRequest();
  }, [railTrigger, consumeSavedViewsRequest]);
  useEffect(() => {
    if (!railTrigger) return;
    setSavedViewsOpen(open);
    return () => setSavedViewsOpen(false);
  }, [railTrigger, open, setSavedViewsOpen]);
  const [query, setQuery] = useState("");
  const [recentIds, setRecentIds] = useState<number[]>(readRecent);
  const [editing, setEditing] = useState<SavedViewRead | null>(null);
  const [deleting, setDeleting] = useState<SavedViewRead | null>(null);
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const nameInput = useRef<HTMLInputElement>(null);
  useEffect(() => {
    if (editing) {
      nameInput.current?.focus();
      nameInput.current?.select();
    }
  }, [editing]);
  const draftRevision = useRef(0);
  const confirmationRevision = useRef(0);
  const filtered = useMemo(() => {
    const needle = query.trim().toLocaleLowerCase(locale);
    const matches = needle
      ? views.filter((view) => view.name.toLocaleLowerCase(locale).includes(needle))
      : views;
    return [...matches].sort((a, b) => {
      const aRecent = recentIds.indexOf(a.id);
      const bRecent = recentIds.indexOf(b.id);
      if (aRecent >= 0 || bRecent >= 0)
        return (aRecent < 0 ? 99 : aRecent) - (bRecent < 0 ? 99 : bRecent);
      return a.name.localeCompare(b.name, locale);
    });
  }, [locale, query, recentIds, views]);
  const active = views.find((view) => view.id === activeId);

  function setMenuOpen(next: boolean) {
    if (next) requestStartup("saved-views");
    setLocalOpen(next);
    if (!next) {
      if (railTrigger) consumeSavedViewsRequest();
      setQuery("");
    }
  }

  function choose(view: SavedViewRead) {
    const next = [view.id, ...recentIds.filter((id) => id !== view.id)].slice(0, 5);
    setRecentIds(next);
    localStorage.setItem(RECENT_KEY, JSON.stringify(next));
    onSelect(view);
    setMenuOpen(false);
  }

  async function run(action: () => Promise<void>) {
    setBusy(true);
    try {
      await action();
    } catch {
      // The command owner reports the error; retain the current form for retry.
    } finally {
      setBusy(false);
    }
  }

  return (
    <Localized>
      <>
        <DropdownMenu
          portal
          align={sidebarAnchor ? "end" : align}
          anchorElement={sidebarAnchor}
          animate={!sidebarAnchor}
          open={open}
          onOpenChange={setMenuOpen}
          role="dialog"
          aria-label={uiText("Saved views")}
          contentClassName={cn(
            compactActions ? "w-52" : "w-72",
            "rounded-md border border-border bg-popover text-popover-foreground shadow-lg",
          )}
          trigger={
            <Button
              type="button"
              size={triggerSize}
              variant={triggerVariant}
              data-menu-trigger
              role={triggerRole}
              aria-haspopup={railTrigger && pane ? undefined : "dialog"}
              aria-label={railTrigger ? uiText("Saved views") : undefined}
              title={railTrigger ? uiText("Saved views") : undefined}
              aria-expanded={railExpanded || open}
              aria-controls={railTrigger && pane ? "collections-pane" : undefined}
              onClick={() => {
                if (railTrigger && pane) {
                  if (railExpanded) pane.toggle();
                  else pane.showSavedViews();
                } else setMenuOpen(!open);
              }}
              className={cn(
                "max-w-56",
                (open || railExpanded) && "bg-accent text-accent-foreground",
                railTrigger &&
                  (open || railExpanded) &&
                  "relative before:absolute before:-left-1.5 before:bottom-[9px] before:top-[9px] before:w-[3px] before:bg-primary",
                triggerClassName,
              )}
            >
              <Bookmark
                className={cn("shrink-0", railTrigger ? "h-5 w-5" : "h-4 w-4")}
                strokeWidth={railTrigger ? 1.6 : undefined}
                aria-hidden
              />
              <span className={railTrigger ? "sr-only" : "truncate"}>
                {active?.name ?? uiText("Saved views")}
              </span>
              {!railTrigger && active && modified && (
                <span className="text-warning" aria-label={uiText("Modified saved view")}>
                  •
                </span>
              )}
              {!railTrigger && views.length > 0 && (
                <span className="text-muted-foreground">{views.length}</span>
              )}
              {!railTrigger && (
                <ChevronDown
                  aria-hidden
                  className={cn("ml-auto h-3.5 w-3.5 shrink-0", open && "rotate-180")}
                />
              )}
            </Button>
          }
        >
          {!compactActions && (
            <div className="border-b border-border p-2">
              <div className="relative">
                <Search className="pointer-events-none absolute left-2.5 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
                <Input
                  autoFocus
                  value={query}
                  onChange={(event) => setQuery(event.target.value)}
                  placeholder={uiText("Find a saved view...")}
                  aria-label={uiText("Find a saved view")}
                  className="h-9 pl-8 focus-visible:ring-1 focus-visible:ring-offset-0"
                />
              </div>
            </div>
          )}
          {!compactActions && (
            <div className="max-h-64 overflow-y-auto p-1">
              {readState.status === "loading" && (
                <p role="status" className="px-3 py-6 text-center text-sm text-muted-foreground">
                  {uiText("savedView.loading")}
                </p>
              )}
              {readState.status === "error" && (
                <div role="alert" className="space-y-2 px-3 py-3 text-sm">
                  <p>{uiText("savedView.loadError")}</p>
                  <Button size="sm" variant="outline" onClick={readState.retry}>
                    {uiText("savedView.retry")}
                  </Button>
                </div>
              )}
              {filtered.length ? (
                filtered.map((view, index) => (
                  <div
                    key={view.id}
                    className="group flex items-center rounded hover:bg-popover-hover"
                  >
                    <button
                      type="button"
                      onClick={() => choose(view)}
                      className="flex min-w-0 flex-1 items-center gap-2 rounded px-2.5 py-2 text-left text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                    >
                      <span className="min-w-0 flex-1 truncate">{view.name}</span>
                      {!query && index < recentIds.length && recentIds.includes(view.id) && (
                        <span className="font-mono text-3xs text-muted-foreground">
                          {uiText("Recent")}
                        </span>
                      )}
                      {view.id === activeId && <Check className="h-4 w-4 text-primary" />}
                    </button>
                    <div className="flex pr-1 opacity-70 group-hover:opacity-100">
                      <button
                        type="button"
                        title={uiText("Update with current filters")}
                        aria-label={uiText("Update {value1}", { value1: String(view.name) })}
                        onClick={() => void run(() => onUpdate(view))}
                        className="rounded p-1.5 text-muted-foreground hover:bg-muted hover:text-foreground"
                      >
                        <RefreshCw className="h-3.5 w-3.5" />
                      </button>
                      <button
                        type="button"
                        title={uiText("Rename")}
                        aria-label={uiText("Rename {value1}", { value1: String(view.name) })}
                        onClick={() => {
                          draftRevision.current += 1;
                          setEditing(view);
                          setName(view.name);
                          setMenuOpen(false);
                        }}
                        className="rounded p-1.5 text-muted-foreground hover:bg-muted hover:text-foreground"
                      >
                        <Pencil className="h-3.5 w-3.5" />
                      </button>
                      <button
                        type="button"
                        title={uiText("Duplicate")}
                        aria-label={uiText("Duplicate {value1}", { value1: String(view.name) })}
                        onClick={() => void run(() => onDuplicate(view))}
                        className="rounded p-1.5 text-muted-foreground hover:bg-muted hover:text-foreground"
                      >
                        <Copy className="h-3.5 w-3.5" />
                      </button>
                      <button
                        type="button"
                        title={uiText("Delete")}
                        aria-label={uiText("Delete {value1}", { value1: String(view.name) })}
                        onClick={() => {
                          confirmationRevision.current += 1;
                          setDeleting(view);
                          setMenuOpen(false);
                        }}
                        className="rounded p-1.5 text-destructive hover:bg-destructive/10"
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                      </button>
                    </div>
                  </div>
                ))
              ) : readState.status === "ready" ? (
                <p className="px-3 py-6 text-center text-sm text-muted-foreground">
                  {views.length ? uiText("No matching views") : uiText("No saved views yet")}
                </p>
              ) : null}
            </div>
          )}
          <div className={cn("p-1", !compactActions && "border-t border-border")}>
            <button
              key={compactActions ? "compact" : "full"}
              type="button"
              autoFocus={compactActions}
              disabled={readState.status !== "ready"}
              onClick={() => {
                setMenuOpen(false);
                onCreate();
              }}
              className="flex w-full items-center gap-2 rounded px-2.5 py-2 text-left text-sm font-medium text-foreground transition-colors hover:bg-popover-hover focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
            >
              <BookmarkPlus className="h-4 w-4 text-muted-foreground" />
              {uiText(" Save current view")}
            </button>
          </div>
        </DropdownMenu>
        <Modal
          open={!!editing}
          onClose={() => {
            draftRevision.current += 1;
            setEditing(null);
          }}
          title={uiText("Rename saved view")}
          className="max-w-sm"
        >
          <form
            onSubmit={(event) => {
              event.preventDefault();
              if (editing && name.trim())
                void run(async () => {
                  const revision = draftRevision.current;
                  await onRename(editing, name.trim());
                  if (revision === draftRevision.current) setEditing(null);
                });
            }}
            className="space-y-4"
          >
            <label className="block space-y-1.5">
              <span className="text-sm font-medium text-foreground">{uiText("View name")}</span>
              <Input
                ref={nameInput}
                value={name}
                onChange={(event) => {
                  draftRevision.current += 1;
                  setName(event.target.value);
                }}
                maxLength={128}
              />
            </label>
            <div className="flex justify-end gap-2">
              <Button
                type="button"
                variant="outline"
                onClick={() => {
                  draftRevision.current += 1;
                  setEditing(null);
                }}
              >
                {uiText("Cancel")}
              </Button>
              <Button type="submit" loading={busy} disabled={!name.trim()}>
                {uiText("Rename")}
              </Button>
            </div>
          </form>
        </Modal>
        <ConfirmModal
          open={!!deleting}
          onClose={() => {
            confirmationRevision.current += 1;
            setDeleting(null);
          }}
          onConfirm={() =>
            deleting &&
            void run(async () => {
              const revision = confirmationRevision.current;
              await onDelete(deleting);
              if (revision === confirmationRevision.current) setDeleting(null);
            })
          }
          title={uiText("Delete saved view?")}
          description={
            deleting
              ? uiText("“{value1}” will be removed. Models are not affected.", {
                  value1: String(deleting.name),
                })
              : ""
          }
          confirmLabel={uiText("Delete")}
          busy={busy}
        />
      </>
    </Localized>
  );
}
