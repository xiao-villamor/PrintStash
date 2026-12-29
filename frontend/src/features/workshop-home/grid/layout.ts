/**
 * Home's widget grid as plain data: twelve columns of fixed-height rows, each
 * widget a rectangle. Every change returns a whole new layout in which no two
 * cells overlap and nothing floats above an empty row, which is the only
 * shape the server accepts.
 */
import type { HomeWidget, Placement } from "@/lib/api/home";

export const COLUMNS = 12;
/** The gap between rows and columns, in pixels. */
export const GAP = 16;
/** A row on a narrow screen, where widgets stack and no column sets the scale. */
export const ROW = 72;
/**
 * A row's height as a share of a column's width. Rows follow the columns, so
 * a widget keeps its shape, and shows the same content, on every monitor; a
 * larger screen draws the same Home larger. At 1920 px a row is 72 px.
 */
const ROW_PER_COLUMN = 0.535;

export function rowHeight(gridWidth: number): number {
  const column = (gridWidth - GAP * (COLUMNS - 1)) / COLUMNS;
  // Two rows must still fit a heading and one row of readings at laptop widths.
  return Math.max(ROW, Math.round(column * ROW_PER_COLUMN));
}
/** The server refuses a widget that starts below this row. */
const MAX_ROWS = 96;
const MAX_WIDGET_ROWS = 24;

type Size = { w: number; h: number };

/** The smallest cell in which each widget still reads; mirrors the server's `MIN_SIZE`. */
export const MIN_SIZE = {
  recent_models: { w: 4, h: 4 },
  continue: { w: 3, h: 1 },
  attention: { w: 3, h: 2 },
  library_figures: { w: 3, h: 2 },
  collections: { w: 3, h: 3 },
  heaviest_models: { w: 3, h: 3 },
  inbox: { w: 3, h: 2 },
  printers: { w: 6, h: 3 },
  storage: { w: 3, h: 3 },
  print_month: { w: 6, h: 2 },
  utilization: { w: 6, h: 3 },
  most_printed: { w: 3, h: 3 },
  printer_activity: { w: 3, h: 3 },
  spools: { w: 3, h: 3 },
  clock: { w: 2, h: 2 },
  system_load: { w: 3, h: 3 },
  ready_to_print: { w: 3, h: 3 },
} satisfies Record<HomeWidget, Size>;

/** The cell a widget takes when it is added. */
export const ADDED_SIZE = {
  recent_models: { w: 8, h: 7 },
  continue: { w: 4, h: 1 },
  attention: { w: 4, h: 3 },
  library_figures: { w: 4, h: 3 },
  collections: { w: 4, h: 3 },
  heaviest_models: { w: 4, h: 3 },
  inbox: { w: 4, h: 3 },
  printers: { w: 8, h: 4 },
  storage: { w: 4, h: 3 },
  print_month: { w: 12, h: 2 },
  utilization: { w: 8, h: 4 },
  most_printed: { w: 4, h: 3 },
  printer_activity: { w: 4, h: 3 },
  spools: { w: 4, h: 4 },
  clock: { w: 3, h: 2 },
  system_load: { w: 4, h: 3 },
  ready_to_print: { w: 4, h: 4 },
} satisfies Record<HomeWidget, Size>;

function clamp(value: number, least: number, most: number) {
  return Math.min(Math.max(value, least), most);
}

function overlaps(a: Placement, b: Placement) {
  return a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;
}

/** Reading order: top to bottom, then left to right. */
export function inReadingOrder(items: readonly Placement[]): Placement[] {
  return [...items].sort((a, b) => a.y - b.y || a.x - b.x);
}

/** Lift every widget as far up as it goes without touching one placed before it. */
export function compact(items: readonly Placement[]): Placement[] {
  const placed: Placement[] = [];
  for (const item of inReadingOrder(items)) {
    let y = item.y;
    while (y > 0 && !placed.some((other) => overlaps({ ...item, y: y - 1 }, other))) y -= 1;
    placed.push({ ...item, y });
  }
  return placed;
}

/** Keep `pinned` where it was put and push whatever it lands on further down. */
function settle(items: readonly Placement[], pinned: Placement): Placement[] {
  const fixed: Placement[] = [pinned];
  for (const item of inReadingOrder(items.filter((one) => one.widget !== pinned.widget))) {
    let y = item.y;
    for (;;) {
      const below = fixed.filter((other) => overlaps({ ...item, y }, other));
      if (below.length === 0) break;
      y = Math.max(...below.map((other) => other.y + other.h));
    }
    fixed.push({ ...item, y });
  }
  return compact(fixed);
}

function find(items: readonly Placement[], widget: HomeWidget): Placement {
  const item = items.find((one) => one.widget === widget);
  if (!item) throw new Error(`${widget} is not on Home`);
  return item;
}

function sharedArea(a: Placement, b: Placement) {
  const w = Math.min(a.x + a.w, b.x + b.w) - Math.max(a.x, b.x);
  const h = Math.min(a.y + a.h, b.y + b.h) - Math.max(a.y, b.y);
  return w > 0 && h > 0 ? w * h : 0;
}

/**
 * Put a widget at a cell. Held mostly over one other widget, the two trade
 * places when each fits where the other was; otherwise whatever it lands on
 * moves down to make room.
 */
export function moveTo(
  items: readonly Placement[],
  widget: HomeWidget,
  x: number,
  y: number,
): Placement[] {
  const item = find(items, widget);
  const moved = { ...item, x: clamp(x, 0, COLUMNS - item.w), y: clamp(y, 0, MAX_ROWS - 1) };
  const hit = items.filter((other) => other.widget !== widget && overlaps(moved, other));
  const [other] = hit;
  if (
    hit.length === 1 &&
    other &&
    sharedArea(moved, other) * 2 >= Math.min(moved.w * moved.h, other.w * other.h)
  ) {
    const taken = { ...item, x: clamp(other.x, 0, COLUMNS - item.w), y: other.y };
    const given = { ...other, x: clamp(item.x, 0, COLUMNS - other.w), y: item.y };
    const rest = items.filter((one) => one.widget !== widget && one.widget !== other.widget);
    if (
      !overlaps(taken, given) &&
      !rest.some((one) => overlaps(taken, one) || overlaps(given, one))
    ) {
      return compact([...rest, taken, given]);
    }
  }
  return settle(items, moved);
}

export function resizeTo(
  items: readonly Placement[],
  widget: HomeWidget,
  w: number,
  h: number,
): Placement[] {
  const item = find(items, widget);
  const least = MIN_SIZE[widget];
  return settle(items, {
    ...item,
    w: clamp(w, least.w, COLUMNS - item.x),
    h: clamp(h, least.h, MAX_WIDGET_ROWS),
  });
}

/** The first free cell from the top left that holds the widget's added size. */
export function addWidget(items: readonly Placement[], widget: HomeWidget): Placement[] {
  const { w, h } = ADDED_SIZE[widget];
  for (let y = 0; y < MAX_ROWS; y += 1) {
    for (let x = 0; x + w <= COLUMNS; x += 1) {
      const cell = { widget, x, y, w, h };
      if (!items.some((other) => overlaps(cell, other))) return [...items, cell];
    }
  }
  throw new Error("Home has no room left");
}

export function removeWidget(items: readonly Placement[], widget: HomeWidget): Placement[] {
  return compact(items.filter((item) => item.widget !== widget));
}

/** The row below the last widget, where the grid ends. */
export function bottom(items: readonly Placement[]): number {
  return Math.max(0, ...items.map((item) => item.y + item.h));
}
