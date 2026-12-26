/**
 * Home's twelve-column grid. While it is edited, a widget is picked up
 * anywhere on its card and follows the pointer; the cell it would land in is
 * outlined, and the widgets it pushes slide out of the way. Its right edge,
 * bottom edge and corner resize it a cell at a time. Arrow keys on the grip
 * move it, and on the corner resize it.
 */
import { GripHorizontal, X } from "lucide-react";
import {
  useLayoutEffect,
  useRef,
  useState,
  type KeyboardEvent,
  type PointerEvent,
  type RefObject,
} from "react";
import type { HomeWidget, Placement } from "@/lib/api/home";
import { useI18n } from "@/lib/i18n";
import { cn } from "@/lib/utils";
import { WIDGETS } from "../widgets/registry";
import { COLUMNS, GAP, ROW, bottom, inReadingOrder, moveTo, resizeTo, rowHeight } from "./layout";
import type { HomeEditor } from "../use-home-editor";

/** Empty rows kept under the last widget while editing, so a widget can be dropped below it. */
const SPARE_ROWS = 4;
/** How far the pointer travels before a press becomes a drag, so a click never nudges a widget. */
const DRAG_SLOP = 4;

type Grip = "move" | "width" | "height" | "corner";

interface Held {
  widget: HomeWidget;
  grip: Grip;
  /** Where the widget stood when it was picked up; a moving widget stays drawn from there. */
  from: Placement;
}

function cellStyle(item: Placement) {
  return {
    gridColumn: `${item.x + 1} / span ${item.w}`,
    gridRow: `${item.y + 1} / span ${item.h}`,
  };
}

/** Reading panels grow with their labels. Lists use the saved height to choose whole rows. */
function stackedStyle(item: Placement) {
  const height = item.h * ROW + (item.h - 1) * GAP;
  switch (item.widget) {
    case "utilization":
      // Stacked rows put the printer name above the day's values. Let small
      // fleets read as one table while bounding a long fleet on the dashboard.
      return { minHeight: height, maxHeight: "100svh" };
    case "print_month":
    case "system_load":
    case "storage":
      return { minHeight: height };
    default:
      return { height };
  }
}

function samePlacements(a: readonly Placement[], b: readonly Placement[]) {
  return (
    a.length === b.length &&
    a.every((one) => {
      const other = b.find((item) => item.widget === one.widget);
      return (
        other && other.x === one.x && other.y === one.y && other.w === one.w && other.h === one.h
      );
    })
  );
}

/**
 * Slide every widget whose cell changed from where it was drawn to its new
 * cell. The offset starts from its visible position, so a widget already
 * sliding, or one just dropped from under the pointer, turns toward its new
 * cell without a jump. Only transform moves; the grid itself lays out once.
 */
function useSlide(gridRef: RefObject<HTMLDivElement | null>, skip: HomeWidget | null) {
  const drawn = useRef(
    new Map<string, { left: number; top: number; column: string; row: string }>(),
  );
  useLayoutEffect(() => {
    const still = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const present = new Set<string>();
    const grid = gridRef.current;
    if (!grid) return;
    for (const element of grid.querySelectorAll<HTMLElement>(":scope > [data-widget]")) {
      const widget = element.dataset.widget ?? "";
      present.add(widget);
      const now = {
        left: element.offsetLeft,
        top: element.offsetTop,
        column: element.style.gridColumn,
        row: element.style.gridRow,
      };
      const before = drawn.current.get(widget);
      drawn.current.set(widget, now);
      if (widget === skip || !before) continue;
      if (before.column === now.column && before.row === now.row && !element.style.transform)
        continue;
      const current = getComputedStyle(element).transform;
      const shift = new DOMMatrixReadOnly(current === "none" ? undefined : current);
      const dx = before.left + shift.e - now.left;
      const dy = before.top + shift.f - now.top;
      element.style.transition = "none";
      element.style.transform = still ? "" : `translate(${dx}px, ${dy}px)`;
      // Commit the offset before releasing it, so the cell's transition runs from there.
      void element.offsetWidth;
      element.style.transition = "";
      element.style.transform = "";
    }
    for (const widget of drawn.current.keys()) {
      if (!present.has(widget)) drawn.current.delete(widget);
    }
  });
}

export function WidgetGrid({ editor }: { editor: HomeEditor }) {
  const { t } = useI18n();
  const gridRef = useRef<HTMLDivElement>(null);
  const [held, setHeld] = useState<Held | null>(null);
  const [row, setRow] = useState(ROW);
  const [compact, setCompact] = useState(false);
  useLayoutEffect(() => {
    const grid = gridRef.current;
    if (!grid) return;
    const measure = () => {
      // The collections pane can leave even a laptop too narrow for twelve columns.
      const width = grid.clientWidth;
      setCompact(width > 0 && width < 1152);
      setRow(rowHeight(width));
    };
    measure();
    const resized = new ResizeObserver(measure);
    resized.observe(grid);
    return () => resized.disconnect();
  }, []);
  const { shown: items } = editor;
  const editing = editor.wide && editor.editing;
  const stacked = !editor.wide || (compact && !editing);
  const saved = editor.layout.data?.widgets ?? [];
  const rows = Math.max(bottom(items), held ? bottom([held.from]) : 0) + (editing ? SPARE_ROWS : 0);
  const name = (widget: HomeWidget) => t(WIDGETS[widget].title);
  useSlide(gridRef, held?.grip === "move" ? held.widget : null);

  const describe = (next: Placement[], widget: HomeWidget, moved: boolean) => {
    const item = next.find((one) => one.widget === widget);
    if (!item) return;
    editor.announce(
      moved
        ? t("workshop.grid.moved", { name: name(widget), column: item.x + 1, row: item.y + 1 })
        : t("workshop.grid.resized", { name: name(widget), columns: item.w, rows: item.h }),
    );
  };

  /** Follow the pointer from the press, in pixels for the card and in whole cells for the layout. */
  const pickUp = (event: PointerEvent<HTMLElement>, widget: HomeWidget, grip: Grip) => {
    const grid = gridRef.current;
    const card = grid?.querySelector<HTMLElement>(`:scope > [data-widget="${widget}"]`);
    const start = items;
    const from = start.find((one) => one.widget === widget);
    if (!grid || !card || !from || event.button !== 0) return;
    event.preventDefault();
    event.stopPropagation();
    const target = event.currentTarget;
    target.setPointerCapture(event.pointerId);
    const column = (grid.getBoundingClientRect().width + GAP) / COLUMNS;
    const step = row + GAP;
    const origin = { x: event.clientX, y: event.clientY };
    let lifted = false;
    let next = start;
    const follow = (move: globalThis.PointerEvent) => {
      const dx = move.clientX - origin.x;
      const dy = move.clientY - origin.y;
      if (!lifted) {
        if (Math.hypot(dx, dy) < DRAG_SLOP) return;
        lifted = true;
        setHeld({ widget, grip, from });
      }
      let placed: Placement[];
      if (grip === "move") {
        card.style.transform = `translate(${dx}px, ${dy}px)`;
        placed = moveTo(
          start,
          widget,
          from.x + Math.round(dx / column),
          from.y + Math.round(dy / step),
        );
      } else {
        const dw = grip === "height" ? 0 : Math.round(dx / column);
        const dh = grip === "width" ? 0 : Math.round(dy / step);
        placed = resizeTo(start, widget, from.w + dw, from.h + dh);
      }
      if (samePlacements(placed, next)) return;
      next = placed;
      editor.change(placed);
    };
    const drop = () => {
      target.removeEventListener("pointermove", follow);
      target.removeEventListener("pointerup", drop);
      target.removeEventListener("pointercancel", drop);
      if (!lifted) return;
      setHeld(null);
      if (next !== start) describe(next, widget, grip === "move");
    };
    target.addEventListener("pointermove", follow);
    target.addEventListener("pointerup", drop);
    target.addEventListener("pointercancel", drop);
  };

  /** Arrows move a widget one cell; with Shift, or on the corner, they resize it. */
  const step = (event: KeyboardEvent<HTMLElement>, widget: HomeWidget, resizing: boolean) => {
    const delta = {
      ArrowLeft: [-1, 0],
      ArrowRight: [1, 0],
      ArrowUp: [0, -1],
      ArrowDown: [0, 1],
    }[event.key];
    const item = items.find((one) => one.widget === widget);
    if (!delta || !item) return;
    event.preventDefault();
    const [dx, dy] = delta;
    const resize = resizing || event.shiftKey;
    const next = resize
      ? resizeTo(items, widget, item.w + dx, item.h + dy)
      : moveTo(items, widget, item.x + dx, item.y + dy);
    editor.change(next);
    describe(next, widget, !resize);
  };

  const target = held && items.find((one) => one.widget === held.widget);

  return (
    <div
      ref={gridRef}
      role={editing ? "group" : undefined}
      aria-label={editing ? t("workshop.grid.editing") : undefined}
      className={cn("relative", stacked ? "flex flex-wrap" : "grid grid-cols-12")}
      style={{ gap: GAP, gridTemplateRows: stacked ? undefined : `repeat(${rows}, ${row}px)` }}
    >
      {target && held.grip === "move" && (
        <div
          aria-hidden
          className="rounded-lg border-2 border-dashed border-primary bg-primary/10"
          style={cellStyle(target)}
        />
      )}
      {(stacked ? inReadingOrder(items) : items).map((item) => {
        const { Component } = WIDGETS[item.widget];
        const title = name(item.widget);
        const mine = held?.widget === item.widget;
        const moving = mine && held.grip === "move";
        // A widget placed in this edit enters; the ones already there never replay.
        const fresh = editing && !saved.some((one) => one.widget === item.widget);
        return (
          <div
            key={item.widget}
            data-widget={stacked ? undefined : item.widget}
            className={cn(
              "group/cell relative min-h-0 min-w-0",
              stacked && "grow basis-full",
              stacked && item.w < 6 && "@min-[40rem]/page:basis-[45%]",
              !moving && "transition-transform duration-fast ease-in-out",
              mine && "z-20",
              fresh && "animate-panel-in",
            )}
            style={stacked ? stackedStyle(item) : cellStyle(moving ? held.from : item)}
          >
            <div
              inert={editing}
              className={cn("h-full rounded-lg", editing && "select-none", mine && "shadow-2xl")}
            >
              <Component />
            </div>
            {editing && (
              <div
                className={cn(
                  "absolute inset-0 touch-none rounded-lg border-2 transition-colors duration-press",
                  mine
                    ? "border-primary"
                    : "cursor-grab border-dashed border-border-strong hover:border-solid hover:border-primary/70",
                  moving && "cursor-grabbing",
                )}
                onPointerDown={(event) => pickUp(event, item.widget, "move")}
              >
                <button
                  type="button"
                  aria-label={t("workshop.grid.move", { name: title })}
                  aria-describedby="home-grid-keys"
                  className="absolute start-1/2 -top-3 flex h-6 -translate-x-1/2 items-center rounded-full border border-border-strong bg-card px-3 text-muted-foreground shadow-sm transition-colors duration-press group-hover/cell:border-primary group-hover/cell:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                  onKeyDown={(event) => step(event, item.widget, false)}
                >
                  <GripHorizontal className="size-4" aria-hidden />
                </button>
                <button
                  type="button"
                  aria-label={t("workshop.grid.remove", { name: title })}
                  className="absolute -end-2 -top-2 grid size-6 place-items-center rounded-full border border-border bg-card text-muted-foreground shadow-sm transition-colors duration-press hover:border-destructive hover:bg-destructive hover:text-destructive-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                  onPointerDown={(event) => event.stopPropagation()}
                  onClick={() => {
                    editor.remove(item.widget);
                    editor.announce(t("workshop.grid.removed", { name: title }));
                  }}
                >
                  <X className="size-3.5" aria-hidden />
                </button>
                <span
                  aria-hidden
                  className="absolute -end-1.5 top-1/2 flex h-14 w-3 -translate-y-1/2 cursor-ew-resize items-center justify-center"
                  onPointerDown={(event) => pickUp(event, item.widget, "width")}
                >
                  <span className="h-10 w-1 rounded-full bg-primary opacity-0 transition-opacity duration-press group-hover/cell:opacity-100" />
                </span>
                <span
                  aria-hidden
                  className="absolute start-1/2 -bottom-1.5 flex h-3 w-14 -translate-x-1/2 cursor-ns-resize items-center justify-center"
                  onPointerDown={(event) => pickUp(event, item.widget, "height")}
                >
                  <span className="h-1 w-10 rounded-full bg-primary opacity-0 transition-opacity duration-press group-hover/cell:opacity-100" />
                </span>
                <button
                  type="button"
                  aria-label={t("workshop.grid.resize", { name: title })}
                  aria-describedby="home-grid-keys"
                  className="absolute -end-1.5 -bottom-1.5 size-4 cursor-nwse-resize rounded-full border-2 border-primary bg-card shadow-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                  onPointerDown={(event) => pickUp(event, item.widget, "corner")}
                  onKeyDown={(event) => step(event, item.widget, true)}
                />
              </div>
            )}
          </div>
        );
      })}
      {editing && (
        <p id="home-grid-keys" className="sr-only">
          {t("workshop.grid.keys")}
        </p>
      )}
    </div>
  );
}
