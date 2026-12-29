"use client";

import {
  EXPANDED_KEY,
  readExpandedPaths,
  restoredExpansions,
  useOutlinerRestoration,
} from "@/lib/use-outliner-restoration";

import { useCollectionsPane } from "@/lib/collections-pane-context";
import { OUTLINER_KEYBOARD_ROW } from "@/lib/keyboard-commands";
import { TreeCount } from "@/components/tree-count";
import { captureModelDrag, type ModelDrag } from "@/lib/model-dnd";
import { knownUiText } from "@/lib/locale";
import { uiText } from "@/lib/locale";
import { toast } from "@/lib/toast";
import { useUiLocale } from "@/lib/i18n";
import type { StartupOutcome } from "@/lib/library-startup-context";
import { useLibraryStartup } from "@/lib/library-startup-context";
import { useViewportAdmission } from "@/lib/use-viewport-admission";

import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import { createPortal } from "react-dom";
import { useRouter } from "@/lib/navigation";
import { Link } from "@/lib/link";
import { useMediaQuery } from "@/lib/use-media-query";
import { CollectionNodeRead, OutlinerModelRead, PrinterRead, TagRead } from "@/types";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { ancestorPaths } from "@/lib/collection-tree";
import {
  useCollectionLookup,
  useOutlinerCollections,
  useOutlinerEntries,
  useOutlinerSearch,
} from "@/lib/queries";
import type {
  OutlinerCollection,
  OutlinerEntry,
  OutlinerFilters,
  OutlinerParams,
} from "@/types/outliner";
import { Button, buttonVariants } from "@/components/ui/button";
import { Localized } from "@/components/ui/localized";
import { useCollectionDragAccessibility, useI18n } from "@/lib/i18n";
import {
  Box,
  ChevronRight,
  CircleAlert,
  Folder,
  FolderOpen,
  FolderPlus,
  FolderTree,
  ListTree,
  LoaderCircle,
  ChevronsUp,
  Search,
  Trash2,
  X,
} from "lucide-react";
import { MultipartSet } from "@/components/ui/multipart-set";
import { Printer3D } from "@/components/ui/printer-3d";
import {
  DndContext,
  DragEndEvent,
  DragOverlay,
  DragStartEvent,
  MouseSensor,
  pointerWithin,
  useDraggable,
  useDroppable,
  useSensor,
  useSensors,
  type UniqueIdentifier,
} from "@dnd-kit/core";

import { CollapseSetsToggle } from "@/components/collapse-sets-toggle";
import type { LibraryViewMode } from "@/features/library/url";
import "./collection-outliner.css";
export type { LibraryViewMode } from "@/features/library/url";

const LIBRARY_VIEWS: LibraryViewMode[] = ["all", "multipart"];

type DragPayload =
  | { type: "model"; model: OutlinerModelRead }
  | { type: "multipart"; multipart: OutlinerModelRead }
  | { type: "collection"; collection: CollectionNodeRead };

/** Data every collection drop target in this sidebar registers with dnd-kit. */
interface CollectionDropData {
  /** Destination collection, or null for the "Library" root. */
  collectionPath: string | null;
  collectionId: number | null;
  name: string;
}

type PendingTreeMove = { name: string; target: CollectionDropData };

const DROP_TARGET = "bg-primary-soft text-foreground ring-1 ring-inset ring-ring";

function canDropOn(source: DragPayload, target: CollectionDropData): boolean {
  if (source.type === "model") return source.model.collection !== target.collectionPath;
  if (source.type === "multipart") return source.multipart.collection !== target.collectionPath;
  const { id, parent_id, path } = source.collection;
  return (
    target.collectionId !== id &&
    target.collectionId !== parent_id &&
    !target.collectionPath?.startsWith(`${path}/`)
  );
}

/**
 * The payload of the drag in flight, or null when dnd-kit reports no active
 * data. dnd-kit types `data.current` as an open bag, so it is narrowed back
 * here — once — instead of at every read.
 */
function activeDragPayload(event: DragStartEvent | DragEndEvent): DragPayload | null {
  const data = event.active.data.current;
  if (data === undefined) return null;
  // SAFETY: the only `useDraggable` calls in this file are DraggableModelLeaf
  // and the collection row, and both build their `data` with
  // `satisfies DragPayload`, so an active drag always carries one variant.
  return data as DragPayload;
}

/**
 * The collection under the pointer, or null when the drag ended outside one of
 * this sidebar's drop targets.
 */
function collectionDropTarget(event: DragEndEvent): CollectionDropData | null {
  const data = event.over?.data.current;
  if (data === undefined || !("collectionPath" in data)) return null;
  // SAFETY: `collectionPath` is registered by exactly two `useDroppable` calls
  // in this file — a collection row and the "Library" root — and both build
  // their `data` with `satisfies CollectionDropData`.
  return data as CollectionDropData;
}

const ALL_EXPANDED_KEY = "ps-filter-all-expanded";

const compactTreeDirections = new Map([
  ["w", "ArrowUp"],
  ["a", "ArrowLeft"],
  ["s", "ArrowDown"],
  ["d", "ArrowRight"],
]);

/** Is the "Library" group expanded? Open unless this session closed it. */
function readAllModelsExpanded(): boolean {
  try {
    return sessionStorage.getItem(ALL_EXPANDED_KEY) !== "false";
  } catch {
    return true;
  }
}

function DraggableModelLeaf({
  model,
  isDraggingThisModel,
  moving,
  enabled,
  onOpen,
}: {
  model: OutlinerModelRead;
  isDraggingThisModel: boolean;
  moving: boolean;
  enabled: boolean;
  onOpen?: FilterSidebarProps["onModelOpen"];
}) {
  "use memo";
  useUiLocale();
  const router = useRouter();
  const { attributes, listeners, setNodeRef } = useDraggable({
    id: `model-${model.id}`,
    attributes: { roleDescription: uiText("dnd.draggableRole") },
    disabled: !enabled || moving,
    data: { type: "model", model } satisfies DragPayload,
  });

  return (
    <Localized>
      <div
        ref={setNodeRef}
        {...listeners}
        {...(enabled && !moving ? attributes : undefined)}
        onClick={(event) => {
          if (event.detail <= 1) onOpen?.(model, event.currentTarget);
        }}
        onDoubleClick={() => router.push(`/models/${model.id}`)}
        role="treeitem"
        aria-busy={moving || undefined}
        aria-level={(model.collection?.split("/").length ?? 0) + 1}
        tabIndex={0}
        onKeyDown={(event) => {
          if (event.key === "Enter") {
            if (onOpen) onOpen(model, event.currentTarget);
            else router.push(`/models/${model.id}`);
          }
        }}
        className={`flex min-h-8 items-center gap-2 rounded pl-7 pr-2 py-1 text-xs select-none hover:bg-muted transition-colors ${moving ? "cursor-wait" : enabled ? "cursor-grab active:cursor-grabbing" : "cursor-action"} ${
          isDraggingThisModel ? "opacity-30 pointer-events-none" : "text-muted-foreground"
        }`}
        aria-label={model.name}
        data-outliner-entry={`/models/${model.id}`}
      >
        <Box aria-hidden className="h-4 w-4 flex-shrink-0 text-muted-foreground" />
        <span className="min-w-0 truncate" title={model.name}>
          {model.name}
        </span>
      </div>
    </Localized>
  );
}

function MultipartLeaf({
  multipart,
  isDraggingThisSet,
  moving,
  enabled,
}: {
  multipart: OutlinerModelRead;
  isDraggingThisSet: boolean;
  moving: boolean;
  enabled: boolean;
}) {
  "use memo";
  const { t: uiText } = useI18n();
  const router = useRouter();
  const { attributes, listeners, setNodeRef } = useDraggable({
    id: `multipart-${multipart.id}`,
    attributes: { roleDescription: uiText("dnd.draggableRole") },
    disabled: !enabled || moving,
    data: { type: "multipart", multipart } satisfies DragPayload,
  });

  return (
    <Localized>
      <div
        ref={setNodeRef}
        {...listeners}
        {...(enabled && !moving ? attributes : undefined)}
        onDoubleClick={() => router.push(`/multipart-models/${multipart.id}`)}
        role="treeitem"
        aria-busy={moving || undefined}
        aria-level={(multipart.collection?.split("/").length ?? 0) + 1}
        tabIndex={0}
        onKeyDown={(event) => {
          if (event.key === "Enter") router.push(`/multipart-models/${multipart.id}`);
        }}
        className={`flex select-none items-center gap-2 rounded pl-7 pr-2 py-1 text-xs text-muted-foreground transition-colors hover:bg-muted ${moving ? "cursor-wait" : enabled ? "cursor-grab active:cursor-grabbing" : "cursor-action"} ${
          isDraggingThisSet ? "pointer-events-none opacity-30" : ""
        }`}
        title={uiText("{value1} · Multipart set", { value1: String(multipart.name) })}
        data-outliner-entry={`/multipart-models/${multipart.id}`}
      >
        <MultipartSet className="h-3.5 w-3.5 flex-shrink-0 text-primary" />
        <span className="truncate">{multipart.name}</span>
      </div>
    </Localized>
  );
}

function OutlinerLeaves({
  entries,
  dragging,
  pendingMoves,
  dragEnabled,
  onModelOpen,
}: {
  entries: OutlinerEntry[];
  dragging: DragPayload | null;
  pendingMoves: ReadonlyMap<UniqueIdentifier, PendingTreeMove>;
  dragEnabled: boolean;
  onModelOpen?: FilterSidebarProps["onModelOpen"];
}) {
  "use memo";
  return entries.map((entry) =>
    entry.kind === "model" ? (
      <DraggableModelLeaf
        key={`model-${entry.id}`}
        model={entry}
        moving={pendingMoves.has(`model-${entry.id}`)}
        enabled={dragEnabled}
        onOpen={onModelOpen}
        isDraggingThisModel={dragging?.type === "model" && dragging.model.id === entry.id}
      />
    ) : (
      <MultipartLeaf
        key={`multipart-${entry.id}`}
        multipart={entry}
        moving={pendingMoves.has(`multipart-${entry.id}`)}
        enabled={dragEnabled}
        isDraggingThisSet={dragging?.type === "multipart" && dragging.multipart.id === entry.id}
      />
    ),
  );
}

const TREE_MODELS_KEY = "printstash:tree-models";
const treeModelsListeners = new Set<() => void>();
function readTreeModels(): boolean {
  try {
    return localStorage.getItem(TREE_MODELS_KEY) !== "hidden";
  } catch {
    return true;
  }
}
/** Whether the outliner lists models under their folders; a per-viewer preference. */
function useTreeModelsVisible(): [boolean, (visible: boolean) => void] {
  const visible = useSyncExternalStore(
    (listener) => {
      treeModelsListeners.add(listener);
      return () => treeModelsListeners.delete(listener);
    },
    readTreeModels,
    () => true,
  );
  const setVisible = useCallback((next: boolean) => {
    try {
      if (next) localStorage.removeItem(TREE_MODELS_KEY);
      else localStorage.setItem(TREE_MODELS_KEY, "hidden");
    } catch {
      // Storage can be unavailable; the preference then lasts for this view only.
    }
    treeModelsListeners.forEach((listener) => listener());
  }, []);
  return [visible, setVisible];
}

interface TreeContext {
  /** False keeps the outliner to folders only. */
  showModels: boolean;
  dragEnabled: boolean;
  selected: string | null;
  /** `id` is the folder's identity when the caller holds it: a destination
   *  that arrives with its id resolves in one lookup instead of two. */
  onSelect: (path: string | null, id?: number | null) => void;
  onIntent?: (path: string | null) => void;
  onModelOpen?: FilterSidebarProps["onModelOpen"];
  expanded: Set<string>;
  expand: (path: string) => void;
  toggle: (path: string) => void;
  params: OutlinerParams;
  restoring: boolean;
  report: (key: string, status: StartupOutcome | null) => void;
  revealNodes: CollectionNodeRead[];
  dragging: DragPayload | null;
  pendingMoves: ReadonlyMap<UniqueIdentifier, PendingTreeMove>;
  pendingDestinations: ReadonlySet<number | null>;
  onDelete?: (id: number, recursive: boolean) => void;
}

function revealId(parentId: number | null, nodes: CollectionNodeRead[]): number | undefined {
  return parentId === null ? nodes[0]?.id : nodes.find((node) => node.parent_id === parentId)?.id;
}

interface PageState {
  isPending: boolean;
  isError: boolean;
  isFetching: boolean;
  errorUpdatedAt: number;
  isFetchNextPageError: boolean;
  isFetchingNextPage: boolean;
  hasNextPage: boolean;
  refetch: () => Promise<object>;
  fetchNextPage: () => Promise<object>;
}

function showLoadError(query: Pick<PageState, "isError" | "isPending" | "errorUpdatedAt">) {
  // An initial read goes back to pending during a retry. Keep its error and
  // action in place until the retry returns data.
  return query.isError || (query.isPending && query.errorUpdatedAt > 0);
}

/**
 * A failed tree read reads as one quiet row of the tree: the cause beside the
 * branch it belongs to, and a compact Retry that stays in place while it runs.
 */
function TreeLoadError({
  message,
  retry,
  retrying,
}: {
  message: string;
  retry: () => Promise<object>;
  retrying: boolean;
}) {
  const { t } = useI18n();
  return (
    <div
      role="alert"
      className="flex min-w-0 items-start gap-1.5 px-1 py-1.5 text-xs leading-4 text-muted-foreground"
    >
      <CircleAlert aria-hidden className="mt-px size-3.5 shrink-0 text-destructive" />
      {/* Retry follows the cause as words do, so a long cause wraps without a gap. */}
      <p className="min-w-0 flex-1">
        {message}{" "}
        <button
          type="button"
          disabled={retrying}
          onClick={() => void retry()}
          className="inline-flex items-center gap-1 rounded-sm font-medium text-foreground underline-offset-2 hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:text-muted-foreground disabled:no-underline"
        >
          {retrying && <LoaderCircle aria-hidden className="size-3 animate-spin" />}
          {t("Retry")}
        </button>
      </p>
    </div>
  );
}

function PageControls({
  query,
  label,
  loadError,
  initial,
}: {
  query: PageState;
  label: string;
  loadError: string;
  initial: boolean;
}) {
  if (showLoadError(query))
    return (
      <TreeLoadError
        message={loadError}
        retry={query.isFetchNextPageError ? query.fetchNextPage : query.refetch}
        retrying={query.isFetching}
      />
    );
  if (initial && query.isPending) return <Skeleton className="my-1 h-4 w-3/4" />;
  if (!query.hasNextPage) return null;
  return (
    <Button
      variant="ghost"
      size="sm"
      aria-disabled={query.isFetchingNextPage}
      onClick={() => {
        if (query.isFetchingNextPage) return;
        void query.fetchNextPage();
      }}
    >
      {label}
    </Button>
  );
}

function useTreeReadiness(ctx: TreeContext, key: string, status: StartupOutcome) {
  const report = ctx.report;
  useEffect(() => {
    report(key, status);
    return () => report(key, null);
  }, [report, key, status]);
}

function EntryLevel({ collectionId, ctx }: { collectionId: number | null; ctx: TreeContext }) {
  "use memo";
  const { t: uiText } = useI18n();
  const query = useOutlinerEntries(
    { ...ctx.params, collection_id: collectionId ?? undefined },
    !ctx.restoring,
  );
  useTreeReadiness(
    ctx,
    `entries:${collectionId}`,
    query.isError ? "failed" : query.isPending ? "pending" : "ready",
  );
  const entries = query.data?.pages.flatMap((page) => page.items) ?? [];
  return (
    <>
      <OutlinerLeaves
        entries={entries}
        dragging={ctx.dragging}
        pendingMoves={ctx.pendingMoves}
        dragEnabled={ctx.dragEnabled}
        onModelOpen={ctx.onModelOpen}
      />
      <PageControls
        query={query}
        initial={query.data === undefined}
        label={uiText("Show more models")}
        loadError={uiText("Could not load Models.")}
      />
    </>
  );
}

function CollectionLevel({ parentId, ctx }: { parentId: number | null; ctx: TreeContext }) {
  "use memo";
  const { t: uiText } = useI18n();
  const query = useOutlinerCollections(
    {
      ...ctx.params,
      parent_id: parentId ?? undefined,
    },
    !ctx.restoring,
  );
  const nodes = new Map<number, OutlinerCollection>();
  for (const page of query.data?.pages ?? []) {
    for (const node of page.items) nodes.set(node.id, node);
    if (page.revealed) nodes.set(page.revealed.id, page.revealed);
  }
  // Selection is independent of downloaded sibling pages. Only ask to reveal
  // a location when it is absent from the level the user already has open.
  const selectedId = revealId(parentId, ctx.revealNodes);
  const needsReveal = selectedId !== undefined && !nodes.has(selectedId);
  const reveal = useOutlinerCollections(
    { ...ctx.params, parent_id: parentId ?? undefined, reveal_id: selectedId },
    query.isSuccess && needsReveal,
  );
  useTreeReadiness(
    ctx,
    `collections:${parentId}`,
    query.isError || (needsReveal && reveal.isError)
      ? "failed"
      : query.isPending || (needsReveal && reveal.isPending)
        ? "pending"
        : "ready",
  );
  if (needsReveal) {
    for (const page of reveal.data?.pages ?? []) {
      if (page.revealed) nodes.set(page.revealed.id, page.revealed);
    }
  }
  return (
    <>
      {[...nodes.values()]
        .sort((a, b) => a.name.localeCompare(b.name))
        .map((node) => (
          <CollectionTreeRow key={node.id} node={node} ctx={ctx} stale={query.isPlaceholderData} />
        ))}
      <PageControls
        query={query}
        initial={query.data === undefined}
        label={uiText("Show more folders")}
        loadError={uiText("Could not load collections.")}
      />
      {needsReveal && showLoadError(reveal) && (
        <TreeLoadError
          message={uiText("Could not show the selected collection.")}
          retry={reveal.refetch}
          retrying={reveal.isFetching}
        />
      )}
    </>
  );
}

function SearchResults({
  text,
  ctx,
  clear,
}: {
  text: string;
  ctx: TreeContext;
  clear: () => void;
}) {
  useUiLocale();
  const router = useRouter();
  const query = useOutlinerSearch({ ...ctx.params, q: text });
  useTreeReadiness(ctx, "search", query.isError ? "failed" : query.isPending ? "pending" : "ready");
  const matches = query.data?.pages.flatMap((page) => page.items) ?? [];
  function locate(path: string | null, keyboardOpener?: HTMLButtonElement) {
    keyboardOpener
      ?.closest("aside")
      ?.querySelector<HTMLInputElement>("[data-tree-filter]")
      ?.focus({ preventScroll: true });
    ctx.onSelect(path);
    clear();
  }
  return (
    <div aria-label={uiText("Search results")}>
      {matches.map((entry) => (
        <div key={`${entry.kind}-${entry.id}`} className="py-1 min-w-0">
          <Button
            variant="ghost"
            size="sm"
            className="max-w-full justify-start"
            data-outliner-match
            onClick={(event) => {
              if (entry.kind === "collection")
                locate(entry.collection, event.detail === 0 ? event.currentTarget : undefined);
              else
                router.push(
                  entry.kind === "model" ? `/models/${entry.id}` : `/multipart-models/${entry.id}`,
                );
            }}
          >
            {entry.kind === "collection" ? (
              <Folder className="h-3 w-3 shrink-0" />
            ) : entry.kind === "model" ? (
              <Box className="h-3 w-3 shrink-0" />
            ) : (
              <MultipartSet className="h-3 w-3 shrink-0" />
            )}
            <span className="truncate">{entry.name}</span>
          </Button>
          <Button
            variant="ghost"
            size="sm"
            className="max-w-full text-muted-foreground"
            title={uiText("Open location")}
            onClick={(event) =>
              locate(entry.collection, event.detail === 0 ? event.currentTarget : undefined)
            }
          >
            <span className="truncate">{entry.collection_label ?? uiText("Library")}</span>
          </Button>
        </div>
      ))}
      {query.isSuccess && matches.length === 0 && (
        <p className="text-xs text-muted-foreground">{uiText("No results.")}</p>
      )}
      <PageControls
        query={query}
        initial={query.data === undefined}
        label={uiText("Show more results")}
        loadError={uiText("Could not load search results.")}
      />
    </div>
  );
}

function CollectionTreeRow({
  node,
  ctx,
  stale,
}: {
  node: OutlinerCollection;
  ctx: TreeContext;
  stale: boolean;
}) {
  "use memo";
  const { t: uiText } = useI18n();
  const [confirming, setConfirming] = useState(false);
  const { selected, onSelect, onIntent, expanded, expand, toggle, dragging, onDelete } = ctx;
  const dragId = `collection-drag-${node.id}`;
  const moving = ctx.pendingMoves.has(dragId);
  const receiving = ctx.pendingDestinations.has(node.id);
  const target = { collectionPath: node.path, collectionId: node.id, name: node.name };
  const canDrop = dragging !== null && canDropOn(dragging, target);

  const {
    attributes,
    listeners,
    setNodeRef: setDragRef,
    isDragging,
  } = useDraggable({
    id: dragId,
    attributes: { roleDescription: uiText("dnd.draggableRole") },
    disabled: !ctx.dragEnabled || moving,
    data: { type: "collection", collection: node } satisfies DragPayload,
  });

  const { setNodeRef: setDropRef, isOver } = useDroppable({
    id: `collection-drop-${node.id}`,
    disabled: !ctx.dragEnabled || (dragging !== null && !canDrop),
    data: target satisfies CollectionDropData,
  });

  const isOpen = expanded.has(node.path);
  const dropActive = isOver && canDrop;
  useEffect(() => {
    if (!dropActive || isOpen) return;
    const timer = setTimeout(() => expand(node.path), 500);
    return () => clearTimeout(timer);
  }, [dropActive, expand, isOpen, node.path]);
  const isSelected = selected === node.path;
  const hasNestedItems = node.visible_child_count > 0 || node.direct_entry_count > 0;
  const descCount = node.descendant_count;
  const hasContent = descCount > 0 || node.model_count > 0;

  return (
    <Localized>
      <div
        style={isDragging ? { opacity: 0.3 } : undefined}
        className={isDragging ? "pointer-events-none" : undefined}
        data-tree-node={node.path}
      >
        {confirming ? (
          <div className="my-0.5 rounded border border-destructive/30 bg-destructive/10 px-2 py-1.5">
            <p className="text-2xs font-medium text-destructive truncate mb-0.5">
              {uiText("Delete “{value1}”?", { value1: String(node.name ?? "") })}
            </p>
            {hasContent && (
              <p className="text-3xs text-muted-foreground mb-1.5 leading-snug">
                {descCount > 0 && (
                  <span>{uiText("counts.subcollections", { count: descCount })}</span>
                )}
                {descCount > 0 && node.model_count > 0 && " · "}
                {node.model_count > 0 && (
                  <span>{uiText("counts.models", { count: node.model_count })}</span>
                )}
              </p>
            )}
            <p className="text-3xs text-muted-foreground mb-1.5 leading-snug">
              {hasContent
                ? uiText(
                    "Folders can be restored from Trash. Their models and documents restore separately, to the Library root.",
                  )
                : uiText("This folder can be restored from Trash.")}
            </p>
            <div className="flex gap-1">
              <button
                type="button"
                onClick={() => setConfirming(false)}
                className="flex-1 rounded px-1.5 py-0.5 text-3xs font-medium bg-muted hover:bg-muted/70 text-muted-foreground transition-colors"
              >
                {uiText("Cancel")}
              </button>
              <button
                type="button"
                onClick={() => {
                  onDelete?.(node.id, hasContent);
                  setConfirming(false);
                }}
                className="flex-1 rounded px-1.5 py-0.5 text-3xs font-medium bg-destructive-action text-destructive-action-foreground hover:bg-destructive-action-hover transition-colors"
              >
                {uiText("Delete")}
              </button>
            </div>
          </div>
        ) : (
          <div
            ref={setDropRef}
            data-current={isSelected || undefined}
            data-drop-active={dropActive || undefined}
            className={`collection-tree-row group/row relative flex min-w-0 items-center gap-1 rounded px-2 py-1 transition-colors ${
              dropActive || receiving
                ? DROP_TARGET
                : isSelected
                  ? "text-accent-foreground bg-accent"
                  : "text-foreground hover:bg-muted"
            }`}
          >
            {hasNestedItems ? (
              <button
                type="button"
                onPointerDown={(e) => e.stopPropagation()}
                onClick={(e) => {
                  e.stopPropagation();
                  toggle(node.path);
                }}
                className="flex h-6 w-6 shrink-0 items-center justify-center rounded hover:bg-muted/80 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring"
                aria-label={`${isOpen ? uiText("Collapse") : uiText("Expand")} ${node.name}`}
                aria-expanded={isOpen}
                data-tree-toggle
              >
                <ChevronRight
                  aria-hidden
                  className={`h-4 w-4 transition-transform ${isOpen ? "rotate-90" : ""}`}
                />
              </button>
            ) : (
              <span className="inline-block w-6 flex-shrink-0" />
            )}
            <button
              ref={setDragRef}
              {...listeners}
              type="button"
              onPointerDown={(e) => e.stopPropagation()}
              // Movement, not entry: see useIntentPrefetch.
              onPointerMove={() => onIntent?.(node.path)}
              onFocus={() => onIntent?.(node.path)}
              onPointerLeave={() => onIntent?.(null)}
              onBlur={() => onIntent?.(null)}
              onClick={() => onSelect(node.path, node.id)}
              className={`flex min-h-7 flex-1 min-w-0 items-center gap-1.5 text-left text-sm font-medium truncate ${moving ? "cursor-wait" : ctx.dragEnabled ? "cursor-grab active:cursor-grabbing" : ""}`}
              aria-description={`${node.display_path} · ${uiText("counts.items", { count: node.subtree_entry_count })}`}
              data-outliner-collection={node.path}
              {...(ctx.dragEnabled && !moving ? attributes : undefined)}
              role="treeitem"
              aria-busy={moving || receiving || undefined}
              aria-selected={isSelected}
              aria-expanded={hasNestedItems ? isOpen : undefined}
              aria-level={node.path.split("/").length}
            >
              {isOpen || isSelected ? (
                <FolderOpen aria-hidden className="h-4 w-4 flex-shrink-0 text-primary" />
              ) : (
                <Folder aria-hidden className="h-4 w-4 flex-shrink-0" />
              )}
              <span className="min-w-0 truncate" title={node.display_path}>
                {node.name}
              </span>
            </button>
            {(moving || receiving) && (
              <LoaderCircle aria-hidden className="size-4 shrink-0 animate-spin" />
            )}
            {onDelete && !moving && !receiving && (
              <button
                type="button"
                onClick={() => setConfirming(true)}
                className="flex size-6 shrink-0 items-center justify-center rounded text-muted-foreground opacity-0 transition-colors hover:bg-muted hover:text-destructive focus-visible:opacity-100 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring group-hover/row:opacity-100"
                title={uiText("Delete collection")}
                aria-label={uiText("Delete collection")}
              >
                <Trash2 aria-hidden className="size-3.5" />
              </button>
            )}
            <TreeCount value={node.subtree_entry_count} stale={stale} />
          </div>
        )}
        {isOpen && hasNestedItems && !confirming && (
          <div className="collection-tree-children ml-1 border-l border-border pl-1 min-w-0">
            {node.visible_child_count > 0 && <CollectionLevel parentId={node.id} ctx={ctx} />}
            {ctx.showModels && node.direct_entry_count > 0 && (
              <EntryLevel collectionId={node.id} ctx={ctx} />
            )}
          </div>
        )}
      </div>
    </Localized>
  );
}

function DroppableAllModels({
  selected,
  onClick,
  isExpanded,
  onToggleExpand,
  count,
  hasCollections,
  ctx,
}: {
  selected: boolean;
  onClick: () => void;
  isExpanded: boolean;
  onToggleExpand: () => void;
  count: number;
  hasCollections: boolean;
  ctx: TreeContext;
}) {
  useUiLocale();
  const target = { collectionPath: null, collectionId: null, name: uiText("Library") };
  const canDrop = ctx.dragging !== null && canDropOn(ctx.dragging, target);
  const receiving = ctx.pendingDestinations.has(null);
  const { setNodeRef, isOver } = useDroppable({
    id: "collection-root",
    disabled: !ctx.dragEnabled || (ctx.dragging !== null && !canDrop),
    data: target satisfies CollectionDropData,
  });
  const dropActive = isOver && canDrop;
  return (
    <>
      <div
        ref={setNodeRef}
        className={`collection-tree-row flex min-h-8 items-center gap-1 rounded px-2 ${dropActive || receiving ? DROP_TARGET : selected ? "bg-accent text-accent-foreground" : "text-foreground hover:bg-muted"}`}
        data-drop-active={dropActive || undefined}
      >
        {(count > 0 || hasCollections) && (
          <Button
            variant="ghost"
            size="icon-sm"
            className="size-6 shrink-0"
            aria-label={isExpanded ? uiText("Collapse") : uiText("Expand")}
            aria-expanded={isExpanded}
            onClick={onToggleExpand}
            data-tree-toggle
          >
            <ChevronRight aria-hidden className={`size-4 ${isExpanded ? "rotate-90" : ""}`} />
          </Button>
        )}
        <Button
          variant="ghost"
          size="xs"
          className="min-w-0 flex-1 justify-start px-0 text-sm hover:bg-transparent"
          aria-label={target.name}
          aria-current={selected ? "page" : undefined}
          aria-busy={receiving || undefined}
          onClick={onClick}
          data-outliner-root
        >
          <FolderOpen aria-hidden className="size-4 shrink-0" />
          <span className="truncate">{target.name}</span>
        </Button>
        {receiving && <LoaderCircle aria-hidden className="mr-1 size-4 shrink-0 animate-spin" />}
      </div>
    </>
  );
}

// Module-level: dnd-kit memoizes sensors by these options' identity, so a literal
// would give every render a new drag context for each tree row.
const MOUSE_SENSOR_OPTIONS = { activationConstraint: { distance: 6 } };

export function FilterSidebarContent({
  outlinerFilters,
  onClearOutlinerFilter,
  tags,
  printers,
  selectedCollection,
  selectedCollectionId = null,
  selectedTags,
  selectedPrinterId,
  selectedPrinterPresence,
  onCollectionChange,
  onCollectionIntent,
  onModelOpen,
  onTagsChange,
  onPrinterChange,
  onPrinterPresenceChange,
  onCreateCollection,
  onMoveModel,
  onMoveMultipart,
  onMoveCollection,
  onDeleteCollection,
  loading,
  outlinerFilter,
  canViewPrinters = true,
  structuredFilters,
  filtersOpen = true,
  readinessEnabled = true,
  libraryView,
  onLibraryViewChange,
  collectionsOnly = false,
  navigationOnly = false,
  collapseVersion = 0,
}: FilterSidebarProps) {
  "use memo";
  const [treeModelsVisible] = useTreeModelsVisible();
  const { t, locale } = useI18n();
  const startup = useLibraryStartup();
  const settleStartup = startup.settle;
  const requestSecondary = startup.request;
  const { ref: filtersRef, admitted: filtersVisible } = useViewportAdmission();
  const contentRef = useRef<HTMLDivElement>(null);
  const filtersRegionRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const content = contentRef.current;
    if (!content) return;
    let focused: HTMLElement | null = null;
    function updateStops() {
      if (!content) return;
      const rows = [...content.querySelectorAll<HTMLElement>(OUTLINER_KEYBOARD_ROW)];
      const active = document.activeElement instanceof HTMLElement ? document.activeElement : null;
      const current =
        rows.find((row) => row === active) ??
        (focused?.isConnected ? focused : null) ??
        rows.find((row) => row.getAttribute("aria-selected") === "true") ??
        rows[0];
      for (const row of rows) row.tabIndex = row === current ? 0 : -1;
    }
    function focus(event: FocusEvent) {
      if (event.target instanceof HTMLElement)
        focused = event.target.closest<HTMLElement>(OUTLINER_KEYBOARD_ROW);
      updateStops();
    }
    updateStops();
    const observer = new MutationObserver(updateStops);
    observer.observe(content, { childList: true, subtree: true });
    content.addEventListener("focusin", focus);
    return () => {
      observer.disconnect();
      content.removeEventListener("focusin", focus);
    };
  }, [loading]);
  useEffect(() => {
    // Canonical URL replacement creates a new startup generation while an
    // already focused filter remains the reader's explicit priority.
    if (
      readinessEnabled &&
      filtersOpen &&
      filtersRegionRef.current?.contains(document.activeElement)
    )
      requestSecondary("filters");
  }, [readinessEnabled, filtersOpen, requestSecondary]);
  useEffect(() => {
    if (!readinessEnabled) return;
    settleStartup("tree", "pending");
    return () => settleStartup("tree", "idle");
  }, [settleStartup, readinessEnabled]);
  const outlinerQ = (outlinerFilter ?? "").trim();
  const [searchText, setSearchText] = useState(outlinerQ);
  useEffect(() => {
    const timer = setTimeout(() => setSearchText(outlinerQ), 250);
    return () => clearTimeout(timer);
  }, [outlinerQ]);
  const lookup = useCollectionLookup(selectedCollection, selectedCollectionId);
  const revealNodes =
    lookup.data?.collection.path === selectedCollection
      ? [...lookup.data.ancestors, lookup.data.collection]
      : [];
  const params: OutlinerParams = { ...outlinerFilters, view: libraryView };
  const [expanded, setExpanded] = useState<Set<string>>(() => {
    // A first visit starts at the top level: the tree loads a level only when
    // it is opened, and opening a large library whole is what #295 was.
    return restoredExpansions(
      readExpandedPaths(),
      selectedCollection ? ancestorPaths(selectedCollection) : [],
    );
  });
  const [allModelsExpanded, setAllModelsExpanded] = useState(readAllModelsExpanded);
  const levelsVisible = allModelsExpanded;
  const [collapsedAt, setCollapsedAt] = useState(collapseVersion);
  if (collapsedAt !== collapseVersion) {
    setCollapsedAt(collapseVersion);
    setExpanded(new Set());
    if (!collectionsOnly) setAllModelsExpanded(false);
  }
  const {
    restore,
    enabled: restoreEnabled,
    restoring,
  } = useOutlinerRestoration(
    params,
    selectedCollection,
    outlinerQ === "" && levelsVisible,
    expanded,
  );
  const roots = useOutlinerCollections(params, outlinerQ === "" && !restoring);
  const [levels, setLevels] = useState<ReadonlyMap<string, StartupOutcome>>(() => new Map());
  const treeLayoutReady =
    roots.data !== undefined &&
    !restoring &&
    (!levelsVisible ||
      (levels.size > 0 && [...levels.values()].every((state) => state === "ready")));
  const attachFiltersRegion = useCallback(
    (node: HTMLDivElement | null) => {
      filtersRegionRef.current = node;
      const detach = treeLayoutReady ? filtersRef(node) : undefined;
      return () => {
        detach?.();
        filtersRegionRef.current = null;
      };
    },
    [treeLayoutReady, filtersRef],
  );

  useEffect(() => {
    // A short loading placeholder can temporarily expose controls that the
    // restored tree will push below the viewport. Observe the settled layout.
    if (readinessEnabled && filtersOpen && treeLayoutReady && filtersVisible)
      requestSecondary("filters");
  }, [readinessEnabled, filtersOpen, treeLayoutReady, filtersVisible, requestSecondary]);
  const report = useCallback((key: string, status: StartupOutcome | null) => {
    setLevels((current) => {
      if (status === null ? !current.has(key) : current.get(key) === status) return current;
      const next = new Map(current);
      if (status === null) next.delete(key);
      else next.set(key, status);
      return next;
    });
  }, []);
  useEffect(() => {
    if (!readinessEnabled) return;
    const states = [...levels.values()];
    if (
      roots.isError ||
      (restoreEnabled && restore.isError) ||
      (levelsVisible && states.includes("failed"))
    )
      settleStartup("tree", "failed");
    else if (treeLayoutReady) {
      let frame = 0;
      const painted = () => {
        const drawer = contentRef.current?.closest('[role="dialog"]');
        // Restored rows in a sliding drawer are not yet usable. Observe the
        // primitive's real transition rather than duplicating its duration.
        if (
          drawer?.getAnimations &&
          (drawer.getAttribute("data-state") !== "open" ||
            drawer.getAnimations().some((animation) => animation.playState === "running"))
        ) {
          frame = requestAnimationFrame(painted);
          return;
        }
        settleStartup("tree", "ready");
      };
      frame = requestAnimationFrame(painted);
      return () => cancelAnimationFrame(frame);
    } else settleStartup("tree", "pending");
  }, [
    readinessEnabled,
    levelsVisible,
    treeLayoutReady,
    roots.isError,
    restoreEnabled,
    restore.isError,
    levels,
    settleStartup,
  ]);
  const [tagFilter, setTagFilter] = useState("");
  const [showAllTags, setShowAllTags] = useState(false);
  const [printerExpanded, setPrinterExpanded] = useState(false);
  const [dragging, setDragging] = useState<DragPayload | null>(null);
  const [pendingMoves, setPendingMoves] = useState<ReadonlyMap<UniqueIdentifier, PendingTreeMove>>(
    () => new Map(),
  );
  const pendingDestinations = new Set(
    [...pendingMoves.values()].map(({ target }) => target.collectionId),
  );

  const accessibility = useCollectionDragAccessibility();
  const sensors = useSensors(useSensor(MouseSensor, MOUSE_SENSOR_OPTIONS));

  const sortedTags = useMemo(
    () =>
      [...tags].sort(
        (a, b) =>
          b.model_count +
          (b.multipart_model_count ?? 0) -
          (a.model_count + (a.multipart_model_count ?? 0)),
      ),
    [tags],
  );
  const filteredTags = useMemo(() => {
    if (!tagFilter.trim()) return sortedTags;
    const q = tagFilter.toLowerCase();
    return sortedTags.filter((t) => t.name.toLowerCase().includes(q));
  }, [sortedTags, tagFilter]);
  const visibleTags = showAllTags ? filteredTags : filteredTags.slice(0, 10);
  const hiddenCount = filteredTags.length - 10;

  useEffect(() => {
    try {
      sessionStorage.setItem(EXPANDED_KEY, JSON.stringify([...expanded]));
    } catch {}
  }, [expanded]);

  useEffect(() => {
    try {
      sessionStorage.setItem(ALL_EXPANDED_KEY, JSON.stringify(allModelsExpanded));
    } catch {}
  }, [allModelsExpanded]);

  // Selecting a nested collection reveals it: open its ancestors as the
  // selection changes, rather than re-syncing from an effect.
  const [revealedSelection, setRevealedSelection] = useState(selectedCollection);
  if (revealedSelection !== selectedCollection) {
    setRevealedSelection(selectedCollection);
    if (selectedCollection) {
      const ancestors = ancestorPaths(selectedCollection);
      setExpanded((prev) => new Set([...prev, ...ancestors]));
    }
  }

  // Opening the current collection reveals one useful level, without walking
  // the whole tree or undoing a subsequent explicit collapse by the reader.
  const [autoRevealedSelection, setAutoRevealedSelection] = useState<string | null>(null);
  const collection = lookup.data?.collection;
  if (autoRevealedSelection !== selectedCollection) {
    if (selectedCollection === null) {
      setAutoRevealedSelection(null);
    } else if (collectionsOnly && collection?.path === selectedCollection) {
      setAutoRevealedSelection(selectedCollection);
      if (collection.child_count > 0) {
        setExpanded((previous) => new Set([...previous, selectedCollection]));
      }
    }
  }

  function toggleTag(slug: string) {
    if (selectedTags.includes(slug)) onTagsChange(selectedTags.filter((t) => t !== slug));
    else onTagsChange([...selectedTags, slug]);
  }

  function toggleExpanded(path: string) {
    setExpanded((prev) => {
      const next = new Set(prev);
      if (next.has(path)) next.delete(path);
      else next.add(path);
      return next;
    });
  }
  const expand = useCallback((path: string) => {
    setExpanded((previous) => (previous.has(path) ? previous : new Set([...previous, path])));
  }, []);

  const modelDrag = useRef<ModelDrag | null>(null);
  function handleDragStart(event: DragStartEvent) {
    const payload = activeDragPayload(event);
    modelDrag.current = payload?.type === "model" ? captureModelDrag(payload.model) : null;
    setDragging(payload);
  }

  async function handleDragEnd(event: DragEndEvent) {
    setDragging(null);
    const payload = dragging ?? activeDragPayload(event);
    const source = modelDrag.current;
    modelDrag.current = null;
    const target = collectionDropTarget(event);
    const dragId = event.active.id;
    if (!payload || !target || !canDropOn(payload, target) || pendingMoves.has(dragId)) return;
    if (payload.type === "model" && (!source || source.collection === target.collectionPath))
      return;

    const name =
      payload.type === "model"
        ? payload.model.name
        : payload.type === "multipart"
          ? payload.multipart.name
          : payload.collection.name;
    setPendingMoves((previous) => new Map(previous).set(dragId, { name, target }));
    if (target.collectionPath) expand(target.collectionPath);
    else setAllModelsExpanded(true);
    try {
      if (payload.type === "model" && source) await onMoveModel?.(source, target.collectionPath);
      else if (payload.type === "multipart")
        await onMoveMultipart?.(payload.multipart, target.collectionId);
      else if (payload.type === "collection")
        await onMoveCollection?.(payload.collection.id, target.collectionId);
    } catch (error) {
      toast.error(error);
    }
    setPendingMoves((previous) => {
      const next = new Map(previous);
      next.delete(dragId);
      return next;
    });
  }

  const treeContext: TreeContext = {
    showModels: treeModelsVisible,
    dragEnabled: !navigationOnly,
    selected: selectedCollection,
    onSelect: onCollectionChange,
    onIntent: onCollectionIntent,
    onModelOpen,
    expanded,
    expand,
    toggle: toggleExpanded,
    params,
    restoring,
    report,
    revealNodes,
    dragging,
    pendingMoves,
    pendingDestinations,
    onDelete: onDeleteCollection,
  };

  if (loading) {
    return (
      <div className="py-4 px-3 space-y-6">
        <Skeleton className="h-5 w-20" />
        <Skeleton className="h-36 w-full" />
        <Skeleton className="h-5 w-14" />
        <Skeleton className="h-28 w-full" />
      </div>
    );
  }

  const statusColor = (s: string) =>
    s === "printing"
      ? "bg-primary"
      : s === "ready"
        ? "bg-success"
        : s === "paused"
          ? "bg-warning"
          : s === "error"
            ? "bg-destructive"
            : "bg-muted-foreground";

  const statusLabel = (status: string) =>
    knownUiText(status.charAt(0).toUpperCase() + status.slice(1), locale);

  const statusTextColor = (s: string) =>
    s === "printing"
      ? "text-primary"
      : s === "error"
        ? "text-destructive"
        : s === "ready"
          ? "text-success"
          : s === "paused"
            ? "text-warning"
            : "text-muted-foreground";

  return (
    <Localized>
      <DndContext
        accessibility={accessibility}
        sensors={navigationOnly ? [] : sensors}
        collisionDetection={pointerWithin}
        onDragStart={handleDragStart}
        onDragEnd={(event) => void handleDragEnd(event)}
        onDragCancel={() => {
          modelDrag.current = null;
          setDragging(null);
        }}
      >
        <div
          ref={contentRef}
          className={`min-h-0 flex-1 overflow-auto space-y-6 ${collectionsOnly ? "px-1.5 pb-3" : "py-2 px-2"}`}
          onKeyDown={(event) => {
            if (
              event.defaultPrevented ||
              event.nativeEvent.isComposing ||
              event.ctrlKey ||
              event.metaKey ||
              event.altKey
            )
              return;
            const target = event.target instanceof HTMLElement ? event.target : null;
            const row = target?.closest<HTMLElement>(OUTLINER_KEYBOARD_ROW);
            if (!row || !contentRef.current) return;
            const key = compactTreeDirections.get(event.key.toLowerCase()) ?? event.key;
            const matches = row.hasAttribute("data-outliner-match");
            const rows = Array.from(
              contentRef.current.querySelectorAll<HTMLElement>(
                matches ? "[data-outliner-match]" : OUTLINER_KEYBOARD_ROW,
              ),
            );
            const index = rows.indexOf(row);
            const node = row.closest<HTMLElement>("[data-tree-node]");
            const root = rows.find((entry) => entry.hasAttribute("data-outliner-root"));
            const toggle = row.parentElement?.querySelector<HTMLButtonElement>(
              ":scope > [data-tree-toggle]",
            );
            let next: HTMLElement | undefined | null;
            if (key === "ArrowDown") next = rows[Math.min(index + 1, rows.length - 1)];
            else if (key === "ArrowUp") {
              next =
                index === 0 && matches
                  ? row.closest("aside")?.querySelector<HTMLElement>("[data-tree-filter]")
                  : rows[Math.max(index - 1, 0)];
            } else if (key === "Home") next = rows[0];
            else if (key === "End") next = rows.at(-1);
            else if (key === "ArrowRight") {
              if (toggle?.getAttribute("aria-expanded") === "false") toggle.click();
              else if (
                row === root ||
                (row.dataset.outlinerCollection && node?.contains(rows[index + 1] ?? null))
              )
                next = rows[index + 1];
            } else if (key === "ArrowLeft") {
              if (toggle?.getAttribute("aria-expanded") === "true") toggle.click();
              else if (row !== root) {
                const parent = row.dataset.outlinerCollection
                  ? node?.parentElement?.closest("[data-tree-node]")
                  : node;
                next = parent?.querySelector<HTMLElement>("[data-outliner-collection]") ?? root;
              }
            } else if (
              key === "F2" &&
              !navigationOnly &&
              row.dataset.outlinerCollection === selectedCollection
            ) {
              window.dispatchEvent(
                new CustomEvent("printstash:rename-collection", { detail: selectedCollection }),
              );
            } else return;
            event.preventDefault();
            event.stopPropagation();
            next?.focus();
          }}
        >
          {!collectionsOnly && (
            <section>
              <h3 className="mb-2 pl-2 text-xs font-bold uppercase tracking-wider text-muted-foreground">
                {t("libraryView.title")}
              </h3>
              <div className="space-y-0.5">
                {LIBRARY_VIEWS.map((view) => (
                  <button
                    key={view}
                    type="button"
                    aria-pressed={libraryView === view}
                    onClick={() => onLibraryViewChange(view)}
                    className={`w-full rounded px-2 py-1.5 text-left text-sm font-medium transition-colors ${
                      libraryView === view
                        ? "bg-accent text-accent-foreground"
                        : "text-foreground hover:bg-muted"
                    }`}
                  >
                    {view === "all" ? t("libraryView.all") : t("libraryView.multipart")}
                  </button>
                ))}
              </div>
            </section>
          )}

          {/* Collections */}
          <section>
            {!collectionsOnly && (
              <div className="flex items-center justify-between mb-2 pl-2 pr-1">
                <h3 className="text-xs font-bold text-muted-foreground uppercase tracking-wider">
                  {t("Library")}
                </h3>
                <button
                  onClick={onCreateCollection}
                  className="p-0.5 text-muted-foreground hover:text-foreground hover:bg-muted rounded transition-colors"
                  title={t("Create Collection")}
                >
                  <svg
                    className="w-3.5 h-3.5"
                    fill="none"
                    stroke="currentColor"
                    viewBox="0 0 24 24"
                  >
                    <path
                      d="M12 4v16m8-8H4"
                      strokeLinecap="round"
                      strokeLinejoin="round"
                      strokeWidth="2.5"
                    />
                  </svg>
                </button>
              </div>
            )}
            <div className="overflow-x-auto -mx-3 px-3">
              <div
                className="min-w-0 space-y-0.5 pr-2"
                role={outlinerQ === "" ? "tree" : undefined}
                aria-label={t("Library")}
              >
                <DroppableAllModels
                  selected={selectedCollection === null}
                  onClick={() => {
                    if (outlinerQ) onClearOutlinerFilter?.();
                    onCollectionChange(null);
                  }}
                  isExpanded={allModelsExpanded}
                  onToggleExpand={() => setAllModelsExpanded((value) => !value)}
                  count={roots.data?.pages[0]?.parent_direct_entry_count ?? 0}
                  hasCollections={roots.data?.pages.some((page) => page.items.length > 0) ?? false}
                  ctx={treeContext}
                />
                {outlinerQ !== "" ? (
                  searchText !== outlinerQ ? (
                    <Skeleton className="h-5 w-full" />
                  ) : (
                    <SearchResults
                      text={searchText}
                      ctx={treeContext}
                      clear={() => onClearOutlinerFilter?.()}
                    />
                  )
                ) : (
                  <>
                    {restoreEnabled && showLoadError(restore) && (
                      <TreeLoadError
                        message={t("Could not restore the collection tree.")}
                        retry={restore.refetch}
                        retrying={restore.isFetching}
                      />
                    )}
                    {!levelsVisible && showLoadError(roots) && (
                      <TreeLoadError
                        message={t("Could not load collections.")}
                        retry={roots.refetch}
                        retrying={roots.isFetching}
                      />
                    )}
                    {levelsVisible && (
                      <div className="collection-tree-root ml-1 border-l border-border pl-1 min-w-0">
                        <CollectionLevel parentId={null} ctx={treeContext} />
                        {treeModelsVisible &&
                          (roots.data?.pages[0]?.parent_direct_entry_count ?? 0) > 0 && (
                            <EntryLevel collectionId={null} ctx={treeContext} />
                          )}
                      </div>
                    )}
                  </>
                )}
              </div>
            </div>
          </section>

          {filtersOpen && (
            <div
              ref={attachFiltersRegion}
              onFocusCapture={() => requestSecondary("filters")}
              onPointerDownCapture={() => requestSecondary("filters")}
              className="space-y-6"
              aria-label={t("Filters")}
              role="region"
            >
              {/* Printer */}
              {canViewPrinters && (
                <section>
                  <h3 className="text-xs font-bold text-muted-foreground uppercase tracking-wider mb-2 pl-2">
                    {t("Printer")}
                  </h3>
                  <div className="space-y-0.5">
                    <button
                      type="button"
                      onClick={() => {
                        onPrinterChange(null);
                      }}
                      className={`w-full flex items-center px-2 py-1.5 text-sm rounded font-medium group transition-colors ${
                        selectedPrinterId === null && selectedPrinterPresence === null
                          ? "text-accent-foreground bg-accent"
                          : "text-foreground hover:bg-muted"
                      }`}
                    >
                      <svg
                        className="h-4 w-4 mr-2 text-primary"
                        fill="none"
                        stroke="currentColor"
                        viewBox="0 0 24 24"
                      >
                        <path
                          d="M19 11H5m14 0a2 2 0 012 2v6a2 2 0 01-2 2H5a2 2 0 01-2-2v-6a2 2 0 012-2m14 0V9a2 2 0 00-2-2M5 11V9a2 2 0 012-2m0 0V5a2 2 0 012-2h6a2 2 0 012 2v2M7 7h10"
                          strokeLinecap="round"
                          strokeLinejoin="round"
                          strokeWidth="2"
                        />
                      </svg>
                      {t("Any location")}
                    </button>
                    <div className="space-y-0.5">
                      <button
                        type="button"
                        onClick={() => {
                          onPrinterPresenceChange("any");
                          setPrinterExpanded(!printerExpanded);
                        }}
                        className={`w-full flex items-center px-2 py-1.5 text-sm rounded font-medium group transition-colors ${
                          selectedPrinterPresence === "any"
                            ? "text-accent-foreground bg-accent"
                            : "text-foreground hover:bg-muted"
                        }`}
                      >
                        <ChevronRight
                          className={`h-4 w-4 mr-1 text-muted-foreground transition-transform ${printerExpanded ? "rotate-90" : ""}`}
                        />
                        <svg
                          className="h-4 w-4 mr-2 text-primary"
                          fill="none"
                          stroke="currentColor"
                          viewBox="0 0 24 24"
                        >
                          <path
                            d="M9 3v2m6-2v2M9 19v2m6-2v2M5 9H3m2 6H3m18-6h-2m2 6h-2M7 19h10a2 2 0 002-2V7a2 2 0 00-2-2H7a2 2 0 00-2 2v10a2 2 0 002 2zM9 9h6v6H9V9z"
                            strokeLinecap="round"
                            strokeLinejoin="round"
                            strokeWidth="2"
                          />
                        </svg>
                        <span className="font-medium">{t("On a printer")}</span>
                      </button>
                      {printerExpanded && (
                        <div className="ml-4 border-l border-border">
                          {printers.length === 0 ? (
                            <p className="pl-4 py-1 text-2xs text-muted-foreground font-mono">
                              {t("No printers configured")}
                            </p>
                          ) : (
                            printers.map((printer) => (
                              <button
                                key={printer.id}
                                type="button"
                                onClick={() => {
                                  onPrinterChange(printer.id);
                                }}
                                className={`w-full flex items-center justify-between px-2 py-1.5 text-sm transition-colors rounded group pl-4 ${
                                  selectedPrinterId === printer.id
                                    ? "text-accent-foreground bg-accent"
                                    : "text-foreground hover:bg-muted"
                                }`}
                              >
                                <span className="flex items-center">
                                  <span
                                    className={`w-1.5 h-1.5 rounded-full ${statusColor(printer.status)} mr-2`}
                                  />
                                  {printer.name}
                                </span>
                                <span
                                  className={`text-3xs font-medium ${statusTextColor(printer.status)}`}
                                >
                                  {statusLabel(printer.status)}
                                </span>
                              </button>
                            ))
                          )}
                        </div>
                      )}
                    </div>
                    <button
                      type="button"
                      onClick={() => {
                        onPrinterPresenceChange("none");
                      }}
                      className={`w-full flex items-center px-2 py-1.5 text-sm rounded font-medium group transition-colors ${
                        selectedPrinterPresence === "none"
                          ? "text-accent-foreground bg-accent"
                          : "text-foreground hover:bg-muted"
                      }`}
                    >
                      <Folder className="h-4 w-4 mr-2 text-primary" />
                      {t("Not on a printer")}
                    </button>
                  </div>
                </section>
              )}

              {/* Tags */}
              {structuredFilters}

              {/* Tags */}
              {tags.length > 0 && (
                <section>
                  <h3 className="text-xs font-bold text-muted-foreground uppercase tracking-wider mb-2 pl-2">
                    {t("Tags")}
                  </h3>
                  <div className="relative mb-2">
                    <Search className="absolute left-2 top-1/2 -translate-y-1/2 h-3 w-3 text-muted-foreground" />
                    <Input
                      type="text"
                      placeholder={t("Filter tags...")}
                      value={tagFilter}
                      onChange={(e) => {
                        setTagFilter(e.target.value);
                        setShowAllTags(false);
                      }}
                      className="pl-7 pr-2 font-mono"
                    />
                    {tagFilter && (
                      <button
                        type="button"
                        onClick={() => setTagFilter("")}
                        className="absolute right-2 top-1/2 -translate-y-1/2 text-muted-foreground hover:text-foreground"
                      >
                        <X className="h-3 w-3" />
                      </button>
                    )}
                  </div>
                  {filteredTags.length === 0 ? (
                    <p className="text-3xs text-muted-foreground font-mono px-1 py-2">
                      {t("No matching tags.")}
                    </p>
                  ) : (
                    <div className="flex flex-wrap gap-1.5">
                      {visibleTags.map((t) => {
                        const active = selectedTags.includes(t.slug);
                        return (
                          <button
                            type="button"
                            key={t.id}
                            onClick={() => toggleTag(t.slug)}
                            className={`flex items-center gap-1 px-2 py-1 rounded font-mono text-2xs tracking-wider border transition-colors ${
                              active
                                ? "border-primary bg-accent text-accent-foreground"
                                : "border-border text-muted-foreground hover:border-border hover:bg-muted"
                            }`}
                          >
                            {t.name}
                            <span className="opacity-60">
                              {t.model_count + (t.multipart_model_count ?? 0)}
                            </span>
                            {active && <X className="h-3 w-3 ml-0.5" />}
                          </button>
                        );
                      })}
                    </div>
                  )}
                  {!tagFilter && hiddenCount > 0 && (
                    <button
                      type="button"
                      onClick={() => setShowAllTags(!showAllTags)}
                      className="mt-2 w-full text-center font-mono text-3xs text-muted-foreground hover:text-foreground transition-colors py-1"
                    >
                      {showAllTags
                        ? t("Show fewer")
                        : t("Show all {value1} tags", { value1: String(filteredTags.length) })}
                    </button>
                  )}
                </section>
              )}
            </div>
          )}
        </div>
        <div
          role="status"
          className={
            pendingMoves.size > 0
              ? "shrink-0 space-y-1 border-t border-border px-3 py-2 text-xs text-muted-foreground"
              : "sr-only"
          }
        >
          {[...pendingMoves.entries()].map(([id, { name, target }]) => (
            <p key={id} className="break-words">
              {t("Moving {value1} to {value2}…", { value1: name, value2: target.name })}
            </p>
          ))}
        </div>
        {createPortal(
          <DragOverlay dropAnimation={null} className="pointer-events-none">
            {dragging && (
              <div
                aria-hidden
                className="flex w-fit max-w-64 translate-x-3 translate-y-8 items-center gap-2 rounded-md border border-ring bg-popover px-2.5 py-1.5 text-sm text-popover-foreground shadow-lg"
              >
                {dragging.type === "collection" ? (
                  <Folder className="size-4 shrink-0" />
                ) : dragging.type === "multipart" ? (
                  <MultipartSet className="size-4 shrink-0" />
                ) : (
                  <Box className="size-4 shrink-0" />
                )}
                <span className="truncate">
                  {dragging.type === "collection"
                    ? dragging.collection.name
                    : dragging.type === "multipart"
                      ? dragging.multipart.name
                      : dragging.model.name}
                </span>
              </div>
            )}
          </DragOverlay>,
          document.body,
        )}
      </DndContext>
    </Localized>
  );
}

export interface FilterSidebarProps {
  /** The global pane uses the reference's collections-only composition. */
  collectionsOnly?: boolean;
  /** Other screens may navigate the tree without borrowing a Library editing scope. */
  navigationOnly?: boolean;
  collapseVersion?: number;
  outlinerFilters: OutlinerFilters;
  onClearOutlinerFilter?: () => void;
  tags: TagRead[];
  printers: PrinterRead[];
  selectedCollection: string | null;
  selectedCollectionId?: number | null;
  selectedTags: string[];
  selectedPrinterId: number | null;
  selectedPrinterPresence: "any" | "none" | null;
  onCollectionChange: (path: string | null, id?: number | null) => void;
  /** Hover/focus on a folder: the parent may warm that folder's data. */
  onCollectionIntent?: (path: string | null) => void;
  onModelOpen?: (model: OutlinerModelRead, opener: HTMLElement) => void;
  onTagsChange: (tags: string[]) => void;
  onPrinterChange: (printerId: number | null) => void;
  onPrinterPresenceChange: (presence: "any" | "none" | null) => void;
  onCreateCollection: () => void;
  onMoveModel?: (source: ModelDrag, targetCollection: string | null) => void | Promise<void>;
  onMoveMultipart?: (
    multipart: OutlinerModelRead,
    targetCollectionId: number | null,
  ) => void | Promise<void>;
  onMoveCollection?: (collectionId: number, newParentId: number | null) => void | Promise<void>;
  onDeleteCollection?: (id: number, recursive: boolean) => void;
  canViewPrinters?: boolean;
  canManageLibrary?: boolean;
  /** Library actions kept outside the independently scrolling outliner. */
  quickAccess?: React.ReactNode;
  readyFilter?: React.ReactNode;
  loading?: boolean;
  outlinerFilter?: string;
  structuredFilters?: React.ReactNode;
  filtersOpen?: boolean;
  readinessEnabled?: boolean;
  libraryView: LibraryViewMode;
  onLibraryViewChange: (view: LibraryViewMode) => void;
}

export function FilterSidebar(props: FilterSidebarProps) {
  useUiLocale();
  const desktop = useMediaQuery("(min-width: 768px)");
  const [outlinerFilter, setOutlinerFilter] = useState("");
  const [collapseVersion, setCollapseVersion] = useState(0);
  const [treeModelsVisible, setTreeModelsVisible] = useTreeModelsVisible();
  const shellPane = useCollectionsPane();
  const pane = props.collectionsOnly ? shellPane : null;
  const [localWidth, setLocalWidth] = useState(() => {
    try {
      return parseInt(localStorage.getItem("ps-sidebar-width") ?? "256", 10);
    } catch {
      return 256;
    }
  });

  const header = useRef<HTMLDivElement>(null);
  const [measuredWidth, setMeasuredWidth] = useState<number | null>(null);
  useLayoutEffect(() => {
    const element = header.current;
    if (!element) return;
    const measure = () => {
      const style = getComputedStyle(element);
      const inner = Array.from(element.children).reduce(
        (width, child) => width + child.getBoundingClientRect().width,
        0,
      );
      const padding = parseFloat(style.paddingLeft) + parseFloat(style.paddingRight);
      const gap = parseFloat(style.columnGap);
      const width = Math.ceil(inner + padding + gap);
      if (Number.isFinite(width) && width > 0) setMeasuredWidth(width);
    };
    measure();
    const observer = new ResizeObserver(measure);
    for (const child of element.children) observer.observe(child);
    return () => observer.disconnect();
  }, [desktop, props.collectionsOnly]);

  const preferredWidth = pane?.width ?? localWidth;
  const maximumWidth = pane?.maximumWidth ?? 520;
  const minimumWidth = props.collectionsOnly ? (measuredWidth ?? preferredWidth) : 180;
  const sidebarWidth = Math.max(minimumWidth, preferredWidth);
  const setSidebarWidth = pane?.setWidth ?? setLocalWidth;
  useLayoutEffect(() => {
    if (desktop && pane && measuredWidth !== null && pane.width < measuredWidth) {
      pane.setWidth(measuredWidth);
    }
  }, [desktop, measuredWidth, pane]);
  useEffect(() => {
    if (pane) return;
    try {
      localStorage.setItem("ps-sidebar-width", String(sidebarWidth));
    } catch {}
  }, [sidebarWidth, pane]);

  function handleResizeStart(e: React.MouseEvent) {
    e.preventDefault();
    const startX = e.clientX;
    const startWidth = sidebarWidth;
    const onMove = (ev: MouseEvent) => {
      setSidebarWidth(
        Math.min(maximumWidth, Math.max(minimumWidth, startWidth + ev.clientX - startX)),
      );
    };
    const onUp = () => {
      document.removeEventListener("mousemove", onMove);
      document.removeEventListener("mouseup", onUp);
      document.body.style.cursor = "";
      document.body.style.userSelect = "";
    };
    document.body.style.cursor = "col-resize";
    document.body.style.userSelect = "none";
    document.addEventListener("mousemove", onMove);
    document.addEventListener("mouseup", onUp);
  }

  if (!desktop) return null;

  return (
    <Localized>
      <aside
        aria-label={props.collectionsOnly ? uiText("Library") : undefined}
        style={{ width: sidebarWidth }}
        className={`${props.collectionsOnly ? "collections-sidebar " : ""}${pane ? "" : "bg-sidebar border-r border-border "} flex min-h-0 flex-col shrink-0 hidden md:flex relative`}
      >
        {props.collectionsOnly && (
          <div
            ref={header}
            className="flex h-12 w-full shrink-0 items-center justify-between gap-2 pl-4 pr-2"
          >
            <h2 className="shrink-0 whitespace-nowrap font-mono text-2xs font-medium uppercase tracking-[.06em] text-muted-foreground">
              {uiText("Library")}
            </h2>
            <div className="flex shrink-0 items-center">
              <Button
                variant="ghost"
                size="icon"
                className="w-7"
                aria-label={uiText("New collection")}
                onClick={props.onCreateCollection}
              >
                <FolderPlus className="h-4 w-4" strokeWidth={1.6} />
              </Button>
              <Button
                variant="ghost"
                size="icon"
                className="w-7"
                aria-label={uiText(
                  treeModelsVisible ? "Hide models in tree" : "Show models in tree",
                )}
                title={uiText(treeModelsVisible ? "Hide models in tree" : "Show models in tree")}
                aria-pressed={!treeModelsVisible}
                onClick={() => setTreeModelsVisible(!treeModelsVisible)}
              >
                {treeModelsVisible ? (
                  <FolderTree className="h-4 w-4" strokeWidth={1.6} />
                ) : (
                  <ListTree className="h-4 w-4" strokeWidth={1.6} />
                )}
              </Button>
              <CollapseSetsToggle view={props.libraryView} onChange={props.onLibraryViewChange} />
              <Button
                variant="ghost"
                size="icon"
                className="w-7"
                aria-label={uiText("Collapse")}
                onClick={() => setCollapseVersion((version) => version + 1)}
              >
                <ChevronsUp className="h-4 w-4" strokeWidth={1.6} />
              </Button>
            </div>
          </div>
        )}
        <div
          className={
            props.collectionsOnly ? "mx-2.5 mb-2" : "p-2 border-b border-border bg-sidebar"
          }
        >
          <div className="relative">
            <span className="absolute inset-y-0 left-0 pl-2 flex items-center text-muted-foreground">
              <Search className="h-3.5 w-3.5" />
            </span>
            <Input
              data-tree-filter
              aria-label={
                props.collectionsOnly ? uiText("Filter collections") : uiText("Filter outliner...")
              }
              className={`pl-7 pr-6 ${props.collectionsOnly ? "h-8 text-xs" : ""}`}
              placeholder={
                props.collectionsOnly ? uiText("Filter collections") : uiText("Filter outliner...")
              }
              type="text"
              value={outlinerFilter}
              onChange={(e) => setOutlinerFilter(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Escape") setOutlinerFilter("");
                if (
                  e.nativeEvent.isComposing ||
                  e.ctrlKey ||
                  e.metaKey ||
                  e.altKey ||
                  e.shiftKey ||
                  (e.key !== "ArrowDown" && e.key !== "ArrowUp")
                )
                  return;
                const rows = e.currentTarget
                  .closest("aside")
                  ?.querySelectorAll<HTMLElement>(
                    outlinerFilter.trim() ? "[data-outliner-match]" : OUTLINER_KEYBOARD_ROW,
                  );
                const next = rows?.[e.key === "ArrowDown" ? 0 : rows.length - 1];
                if (!next) return;
                e.preventDefault();
                next.focus();
              }}
            />
            {outlinerFilter && (
              <button
                type="button"
                onClick={() => setOutlinerFilter("")}
                className="absolute inset-y-0 right-2 flex items-center text-muted-foreground hover:text-foreground"
              >
                <X className="h-3 w-3" />
              </button>
            )}
          </div>
        </div>
        {props.readyFilter}
        <FilterSidebarContent
          {...props}
          collapseVersion={collapseVersion}
          outlinerFilter={outlinerFilter}
          onClearOutlinerFilter={() => setOutlinerFilter("")}
        />
        {!props.collectionsOnly && (
          <nav
            aria-label={uiText("nav.quickAccess")}
            className="shrink-0 border-t border-border bg-sidebar p-2"
          >
            <h3 className="mb-1 px-2 text-xs font-bold uppercase tracking-wider text-muted-foreground">
              {uiText("nav.quickAccess")}
            </h3>
            <div className="space-y-0.5">
              {props.quickAccess}
              {props.canViewPrinters && (
                <Link
                  href="/printers"
                  className={buttonVariants({
                    variant: "ghost",
                    size: "sm",
                    className: "w-full justify-start",
                  })}
                >
                  <Printer3D className="h-4 w-4 shrink-0" />
                  {uiText("nav.printers")}
                </Link>
              )}
              {props.canManageLibrary && (
                <Link
                  href="/settings?section=trash"
                  className={buttonVariants({
                    variant: "ghost",
                    size: "sm",
                    className: "w-full justify-start",
                  })}
                >
                  <Trash2 className="h-4 w-4 shrink-0" />
                  {uiText("settings.trash")}
                </Link>
              )}
            </div>
          </nav>
        )}
        {/* Resize handle */}
        <div
          role="separator"
          aria-label={uiText("Resize collections sidebar")}
          aria-orientation="vertical"
          aria-valuemin={minimumWidth}
          aria-valuemax={maximumWidth}
          aria-valuenow={sidebarWidth}
          tabIndex={0}
          onMouseDown={handleResizeStart}
          onKeyDown={(event) => {
            let width: number;
            if (event.key === "ArrowLeft") width = sidebarWidth - 16;
            else if (event.key === "ArrowRight") width = sidebarWidth + 16;
            else if (event.key === "Home") width = minimumWidth;
            else if (event.key === "End") width = maximumWidth;
            else return;
            event.preventDefault();
            setSidebarWidth(Math.min(maximumWidth, Math.max(minimumWidth, width)));
          }}
          className="absolute right-0 top-0 bottom-0 w-1.5 cursor-col-resize hover:bg-primary/50 transition-colors z-dropdown focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        />
      </aside>
    </Localized>
  );
}
