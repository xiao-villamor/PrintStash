"use client";

import type { LibraryEntry } from "@/features/library/navigation-state";
import { writeFailure } from "@/lib/errors";
import { formatCardDuration, formatNumber } from "@/lib/format";
import { uiText } from "@/lib/locale";
import { useUiLocale } from "@/lib/i18n";

import { LibraryItemLink } from "@/features/library/navigation";
import { displayModelName } from "@/lib/display-name";
import {
  memo,
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { ModelListItem, FileRevisionStatus } from "@/types";
import { ScanSearch, ArrowUpRight, Maximize2, PanelRight, Star, Tags } from "lucide-react";
import { cardDimensions } from "@/features/library/card-detail";
import { useCardRevision } from "@/features/library/card-revisions";
import { CardContextFooter, ModelCardRevision } from "@/components/model-card-revision";
import { DropdownMenu } from "@/components/ui/dropdown-menu";
import { LibraryCardSelection } from "@/components/library-card-selection";
import { Button } from "@/components/ui/button";
import { useLibraryStar } from "@/features/library/mutations";
import { toast } from "@/lib/toast";
import { ModelPreviewControls, ModelPreviewFrame } from "@/components/model-preview";
import { useRegenerateModelPreviews } from "@/features/library/model-previews";
import { keepOffCard } from "@/lib/card-overlay";
import { useModelPreviewCard } from "@/lib/use-model-preview-card";
import { Localized } from "@/components/ui/localized";
import "./library-items.css";
import { useDraggable } from "@dnd-kit/core";
import type { GalleryDragSource } from "@/components/model-gallery-drag";

import {
  CARD_METRIC_STORAGE_KEY,
  cardMetricsInDisplayOrder,
  CardMetricId,
  readCardMetrics,
} from "@/lib/card-metrics";

const REVISION_CONFIG = {
  known_good: {
    get label() {
      return uiText("Known Good");
    },
    classes: "text-success",
  },
  needs_test: {
    get label() {
      return uiText("Needs Test");
    },
    classes: "text-warning",
  },
  failed: {
    get label() {
      return uiText("revision.failed");
    },
    classes: "text-destructive",
  },
  archived: {
    get label() {
      return uiText("Archived");
    },
    classes: "text-muted-foreground",
  },
} satisfies Record<FileRevisionStatus, { label: string; classes: string }>;

const METRIC_CONFIG = {
  layer_height: {
    get abbr() {
      return uiText("LYR");
    },
    getValue: (m) =>
      m.print_summary?.layer_height_mm != null
        ? `${formatNumber(m.print_summary.layer_height_mm, { minimumFractionDigits: 2, maximumFractionDigits: 2 })} mm`
        : "—",
  },
  print_time: {
    get abbr() {
      return uiText("TIME");
    },
    getValue: (m) =>
      m.print_summary?.estimated_time_s != null
        ? formatCardDuration(m.print_summary.estimated_time_s)
        : "—",
  },
  filament_weight: {
    get abbr() {
      return uiText("WGT");
    },
    getValue: (m) =>
      m.print_summary?.filament_weight_g != null
        ? `${formatNumber(m.print_summary.filament_weight_g, { maximumFractionDigits: 1 })} g`
        : "—",
  },
  material: {
    get abbr() {
      return uiText("MAT");
    },
    getValue: (m) => m.print_summary?.material_type ?? "—",
  },
  slicer: {
    get abbr() {
      return uiText("SLR");
    },
    getValue: (m) => m.print_summary?.slicer_name ?? "—",
  },
  file_count: {
    get abbr() {
      return uiText("FILES");
    },
    getValue: (m) => `${m.file_count}`,
  },
} satisfies Record<CardMetricId, { abbr: string; getValue: (model: ModelListItem) => string }>;

function MetricCell({ id, model }: { id: CardMetricId; model: ModelListItem }) {
  useUiLocale();
  const cfg = METRIC_CONFIG[id];
  const value = cfg.getValue(model);
  if (value === "—") return null;
  return (
    <span title={`${cfg.abbr}: ${value}`} aria-label={`${cfg.abbr}: ${value}`}>
      {value}
    </span>
  );
}

function CardFacts({ model, favorites = false }: { model: ModelListItem; favorites?: boolean }) {
  useUiLocale();
  const [metrics, setMetrics] = useState(readCardMetrics);
  useEffect(() => {
    function onStorage(e: StorageEvent) {
      if (e.key === CARD_METRIC_STORAGE_KEY) setMetrics(readCardMetrics());
    }
    window.addEventListener("storage", onStorage);
    return () => window.removeEventListener("storage", onStorage);
  }, []);

  if (favorites)
    return (
      <div className="library-card-facts flex flex-wrap gap-x-1.5 gap-y-1 px-3 pt-2 font-mono text-xs text-foreground">
        {metrics.map((id) => (
          <MetricCell key={id} id={id} model={model} />
        ))}
      </div>
    );
  const ps = model.print_summary;
  const factMetrics = cardMetricsInDisplayOrder(metrics);
  return (
    <div className="library-card-facts">
      {factMetrics.map((id) => (
        <MetricCell key={id} id={id} model={model} />
      ))}
      {ps?.material_type && !metrics.includes("material") && (
        <span className="library-card-material">{ps.material_type}</span>
      )}
      {!ps && <span className="text-muted-foreground">{uiText("Not recorded")}</span>}
    </div>
  );
}

type FooterProps = {
  model: ModelListItem;
  collectionLabel?: string | null;
  onIntent?: (id: number | null) => void;
};

const ModelCardFooter = memo(function ModelCardFooter({
  model,
  collectionLabel,
  onIntent,
}: FooterProps) {
  useUiLocale();
  const dimensions = cardDimensions(model.bounding_box);
  if (model.gcode_file_count > 0) {
    return (
      <RevisionSummary
        model={model}
        collectionLabel={collectionLabel}
        dimensions={dimensions}
        onIntent={onIntent}
      />
    );
  }
  return (
    <CardContextFooter model={model} collectionLabel={collectionLabel} dimensions={dimensions} />
  );
});

function RevisionSummary({
  model,
  collectionLabel,
  dimensions,
  onIntent,
}: FooterProps & { dimensions: string | null }) {
  const { ref, revision } = useCardRevision(model.id);
  // Admit the whole card when its top enters view, even if its footer is clipped.
  const observeCard = useCallback(
    (node: HTMLDivElement | null) => ref(node?.closest("article") ?? null),
    [ref],
  );
  return (
    <ModelCardRevision
      summaryRef={observeCard}
      model={model}
      shown={revision}
      onIntent={onIntent}
      status={model.recommended_revision_status}
      statusLabel={model.recommended_revision_label}
      dimensions={dimensions}
      collectionLabel={collectionLabel}
    >
      <CardFacts model={model} />
    </ModelCardRevision>
  );
}

function ModelCardInner({
  model,
  origin,
  arriving = false,
  collectionLabel,
  selectable = false,
  selected = false,
  onToggleSelect,
  draggable = false,
  dragging,
  dragRef,
  dragListeners,
  setDragPreviewReset,
  onEditTags,
  onIntent,
  favorites = false,
  onInspect,
  inspected = false,
  footer,
}: {
  model: ModelListItem;
  origin?: LibraryEntry;
  /** Turned up in the open view since it was last read: ease in once. */
  arriving?: boolean;
  collectionLabel?: string | null;
  selectable?: boolean;
  selected?: boolean;
  onToggleSelect?: (id: number, range?: boolean) => void;
  draggable?: boolean;
  dragging: boolean;
  dragRef: (element: HTMLElement | null) => void;
  dragListeners: ReturnType<typeof useDraggable>["listeners"];
  setDragPreviewReset: (reset: (() => void) | null) => void;
  onEditTags?: (model: ModelListItem) => void;
  onIntent?: (id: number | null) => void;
  favorites?: boolean;
  onInspect?: (id: number, opener: HTMLElement) => void;
  inspected?: boolean;
  footer?: ReactNode;
}) {
  useUiLocale();
  const starMutation = useLibraryStar();
  const starred =
    starMutation.isPending && starMutation.variables
      ? starMutation.variables.starred
      : model.starred;
  const starBusy = starMutation.isPending;
  const [previewAdmission, preview] = useModelPreviewCard(model.thumbnail_url, model.previews);
  useLayoutEffect(() => {
    setDragPreviewReset(preview.clearHover);
    return () => setDragPreviewReset(null);
  }, [setDragPreviewReset, preview.clearHover]);
  const regeneratePreviews = useRegenerateModelPreviews();
  const menuOpener = useRef<HTMLAnchorElement>(null);
  const [menuOpen, setMenuOpen] = useState(false);
  // Mount the menu on first use and keep it through exit and focus return.
  const [menu, setMenu] = useState<{
    anchor: HTMLElement;
    point: { x: number; y: number } | null;
  } | null>(null);
  function openMenu(anchor: HTMLElement, point: { x: number; y: number } | null) {
    menuOpener.current = anchor.querySelector<HTMLAnchorElement>("[data-menu-trigger]");
    setMenu({ anchor, point });
    setMenuOpen(true);
  }

  const canEditTags = model.effective_role === "edit" || model.effective_role === "admin";
  // A plain click already opens the page when no inspector takes it.
  const opensPage = Boolean(onInspect) && !selectable;

  async function recreatePreviews() {
    try {
      await regeneratePreviews(model.id);
    } catch (error) {
      toast.error(error);
    }
  }

  async function toggleStar() {
    if (starBusy) return;
    try {
      await starMutation.mutateAsync({ kind: "model", id: model.id, starred: !starred });
    } catch (error) {
      toast.error(writeFailure(error));
    }
  }

  return (
    <Localized>
      <article
        ref={dragRef}
        onContextMenu={(event) => {
          event.preventDefault();
          const { currentTarget, clientX: x, clientY: y } = event;
          openMenu(currentTarget, x || y ? { x, y } : null);
        }}
        onKeyDown={(event) => {
          if (event.key === "ContextMenu" || (event.shiftKey && event.key === "F10")) {
            event.preventDefault();
            openMenu(event.currentTarget, null);
          }
        }}
        data-favorites={favorites || undefined}
        data-selected={selected || undefined}
        data-inspected={inspected || undefined}
        data-dragging={dragging || undefined}
        className={`${origin ? "" : "animate-card-in"} ${arriving ? "animate-card-arrive" : ""} library-model-card group group/selection-card relative flex h-full flex-col min-w-0 bg-card border transition-[color,background-color,border-color,opacity,scale] duration-press ease-out active:scale-[0.99] motion-reduce:active:scale-100 overflow-hidden ${
          draggable ? "cursor-grab active:cursor-grabbing" : ""
        } ${dragging ? "opacity-40" : ""} ${
          selected ? "border-border-strong bg-accent text-accent-foreground" : "border-border"
        }`}
      >
        {onToggleSelect && (
          <LibraryCardSelection
            className="library-model-card-selection"
            selecting={selectable}
            checked={selected}
            onChange={() => onToggleSelect(model.id)}
            label={uiText("Select {value1}", { value1: String(model.name) })}
          />
        )}
        <LibraryItemLink
          {...dragListeners}
          origin={origin}
          href={`/models/${model.id}`}
          aria-label={model.name}
          draggable={false}
          data-menu-trigger
          className="flex min-w-0 flex-col overflow-hidden focus-visible:outline-none"
          // Movement, not entry: see useIntentPrefetch.
          onPointerMove={() => !selectable && onIntent?.(model.id)}
          onFocus={() => !selectable && onIntent?.(model.id)}
          onPointerLeave={() => onIntent?.(null)}
          onBlur={() => onIntent?.(null)}
          onClick={(e) => {
            if (selectable) {
              e.preventDefault();
              onToggleSelect?.(model.id, e.shiftKey);
            } else if (
              onInspect &&
              e.button === 0 &&
              !e.metaKey &&
              !e.ctrlKey &&
              !e.shiftKey &&
              !e.altKey
            ) {
              e.preventDefault();
              onInspect(model.id, e.currentTarget);
            }
          }}
        >
          <ModelPreviewFrame
            name={model.name}
            state={preview}
            admission={previewAdmission}
            favorites={favorites}
          />

          {favorites ? (
            <div className="library-card-content flex flex-1 flex-col">
              {/* Title + revision */}
              <div className="px-3 pt-4 pb-2 flex min-w-0 items-start justify-between gap-2">
                <h3
                  title={model.name}
                  className="min-w-0 break-words text-sm font-semibold text-foreground tracking-tight line-clamp-2 leading-snug [&:lang(ja)]:tracking-normal"
                >
                  {displayModelName(model.name)}
                </h3>
              </div>

              {Boolean(model.similarity?.open_candidates) && (
                <p className="flex items-center gap-1 px-3 pb-2 text-xs text-primary">
                  <ScanSearch className="h-3.5 w-3.5" aria-hidden="true" />
                  {uiText("similarity.openCount", {
                    count: model.similarity?.open_candidates ?? 0,
                  })}
                </p>
              )}
              <div className="mx-3 mt-1 flex min-h-8 flex-wrap items-center gap-1.5 border-t border-border pt-2 text-xs">
                {model.recommended_revision_label ? (
                  <>
                    <span className="font-mono font-semibold [&:lang(ja)]:font-sans">
                      {model.recommended_revision_label}
                    </span>
                    <span className="text-muted-foreground">★ {uiText("Recommended")}</span>
                  </>
                ) : (
                  <span className="text-muted-foreground">
                    {model.recommended_revision_status
                      ? REVISION_CONFIG[model.recommended_revision_status].label
                      : uiText("library.noRevisionStatus")}
                  </span>
                )}
              </div>
              <CardFacts model={model} favorites />
            </div>
          ) : (
            <div className="library-card-content library-card-standard">
              <h3 title={model.name}>
                <span>{displayModelName(model.name)}</span>
              </h3>
              {Boolean(model.similarity?.open_candidates) && (
                <p className="flex items-center gap-1 text-xs text-primary">
                  <ScanSearch className="h-3.5 w-3.5" aria-hidden="true" />
                  {uiText("similarity.openCount", {
                    count: model.similarity?.open_candidates ?? 0,
                  })}
                </p>
              )}
            </div>
          )}
        </LibraryItemLink>
        {!selectable && (
          <ModelPreviewControls name={model.name} state={preview} onRecreate={recreatePreviews}>
            {opensPage && (
              <Button
                variant="outline"
                size="icon-sm"
                className="library-card-open-page library-preview-reveal pointer-events-auto dark:bg-card/75 dark:hover:bg-card/90 dark:focus-visible:bg-card/90"
                asChild
              >
                <LibraryItemLink
                  {...keepOffCard}
                  origin={origin}
                  href={`/models/${model.id}`}
                  onPointerEnter={preview.enter}
                  onPointerMove={() => onIntent?.(model.id)}
                  onPointerLeave={(event) => {
                    preview.leave(event);
                    onIntent?.(null);
                  }}
                  onFocus={() => onIntent?.(model.id)}
                  onBlur={() => onIntent?.(null)}
                  trackPosition={false}
                  aria-label={uiText("Open full page")}
                  title={uiText("Open the full model page")}
                >
                  <Maximize2 className="h-3 w-3" aria-hidden />
                </LibraryItemLink>
              </Button>
            )}
          </ModelPreviewControls>
        )}
        {!favorites &&
          (footer ?? (
            <ModelCardFooter model={model} collectionLabel={collectionLabel} onIntent={onIntent} />
          ))}
        {favorites && (
          <div className="flex items-center justify-between gap-2 px-3 pb-3 pt-1">
            <Button variant="outline" size="xs" asChild>
              <LibraryItemLink origin={origin} href={`/models/${model.id}`} trackPosition={false}>
                {uiText("Open")}
              </LibraryItemLink>
            </Button>
            <Button
              variant="ghost"
              size="xs"
              disabled={starBusy}
              onClick={() => void toggleStar()}
              aria-label={uiText("Remove {value1} from favorites", { value1: model.name })}
            >
              {uiText("Remove favorite")}
            </Button>
          </div>
        )}
      </article>
      {menu && (
        <DropdownMenu
          open={menuOpen}
          onOpenChange={setMenuOpen}
          portal
          align="start"
          anchorPoint={menu.point}
          anchorElement={menu.anchor}
          returnFocusRef={menuOpener}
          className="contents"
          aria-label={uiText("Model actions")}
          contentClassName="w-60 border border-border bg-popover p-1 text-popover-foreground shadow-lg"
          trigger={null}
        >
          <p
            title={model.name}
            className="truncate px-3 py-2 text-xs font-medium text-muted-foreground"
          >
            {model.name}
          </p>
          <LibraryItemLink
            origin={origin}
            href={`/models/${model.id}`}
            trackPosition={false}
            role="menuitem"
            className="library-card-menu-item"
            onClick={() => setMenuOpen(false)}
          >
            <ArrowUpRight className="h-4 w-4 text-muted-foreground" aria-hidden />
            {uiText("Open page")}
          </LibraryItemLink>
          {onInspect && !selectable && (
            <button
              type="button"
              role="menuitem"
              className="library-card-menu-item"
              onClick={() => {
                setMenuOpen(false);
                if (menuOpener.current) onInspect(model.id, menuOpener.current);
              }}
            >
              <PanelRight className="h-4 w-4 text-muted-foreground" aria-hidden />
              {uiText("Model details")}
            </button>
          )}
          <div role="separator" className="my-1 border-t border-border" />
          <button
            type="button"
            role="menuitem"
            disabled={starBusy}
            aria-label={
              starred
                ? uiText("Remove {value1} from favorites", { value1: model.name })
                : uiText("Add {value1} to favorites", { value1: model.name })
            }
            onClick={() => {
              setMenuOpen(false);
              menuOpener.current?.focus();
              void toggleStar();
            }}
            className="library-card-menu-item"
          >
            <Star
              className={`h-4 w-4 text-muted-foreground ${starred ? "fill-current" : ""}`}
              aria-hidden
            />
            {uiText(starred ? "library.menu.removeFavorite" : "library.menu.addFavorite")}
          </button>
          {!selectable && canEditTags && onEditTags && (
            <button
              type="button"
              role="menuitem"
              aria-label={
                model.tags.length > 0
                  ? uiText("Edit tags for {value1}", { value1: model.name })
                  : uiText("Add tags to {value1}", { value1: model.name })
              }
              onClick={() => {
                setMenuOpen(false);
                menuOpener.current?.focus();
                onEditTags(model);
              }}
              className="library-card-menu-item"
            >
              <Tags className="h-4 w-4 text-muted-foreground" aria-hidden />
              {uiText(model.tags.length ? "Edit tags" : "Add tags")}
            </button>
          )}
        </DropdownMenu>
      )}
    </Localized>
  );
}

const ModelCardMemo = memo(ModelCardInner);

// A grid re-renders its items whenever the browser's state moves (a page
// arrives, a freshness check settles). Only a card whose own props change
// renders again; the rest keep their elements while the grid scrolls.
export const ModelCard = memo(function ModelCard({
  model,
  origin,
  arriving,
  collectionLabel,
  selectable,
  selected,
  onToggleSelect,
  draggable,
  onEditTags,
  onIntent,
  favorites = false,
  onInspect,
  inspected = false,
  footer,
}: {
  model: ModelListItem;
  origin?: LibraryEntry;
  arriving?: boolean;
  collectionLabel?: string | null;
  selectable?: boolean;
  selected?: boolean;
  onToggleSelect?: (id: number, range?: boolean) => void;
  draggable?: boolean;
  onEditTags?: (model: ModelListItem) => void;
  /** A sustained pointer or focus on the card, or `null` once it leaves. */
  onIntent?: (id: number | null) => void;
  favorites?: boolean;
  onInspect?: (id: number, opener: HTMLElement) => void;
  inspected?: boolean;
  footer?: ReactNode;
}) {
  useUiLocale();
  const dragPreviewReset = useRef<(() => void) | null>(null);
  const setDragPreviewReset = useCallback((reset: (() => void) | null) => {
    dragPreviewReset.current = reset;
  }, []);
  // Drag context updates may reach every registered Model. Keep the card
  // contents memoized so only the source changes when a drag starts.
  const { isDragging, setNodeRef, listeners } = useDraggable({
    id: `gallery-model:${model.id}`,
    disabled: !draggable,
    data: { model, clearHover: () => dragPreviewReset.current?.() } satisfies GalleryDragSource,
  });

  return (
    <Localized>
      <ModelCardMemo
        origin={origin}
        arriving={arriving}
        model={model}
        collectionLabel={collectionLabel}
        selectable={selectable}
        selected={selected}
        onToggleSelect={onToggleSelect}
        draggable={draggable}
        dragging={isDragging}
        dragRef={setNodeRef}
        dragListeners={listeners}
        setDragPreviewReset={setDragPreviewReset}
        onEditTags={onEditTags}
        onIntent={onIntent}
        favorites={favorites}
        onInspect={onInspect}
        inspected={inspected}
        footer={footer}
      />
    </Localized>
  );
});
