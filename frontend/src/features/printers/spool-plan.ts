/**
 * The spool plan an operator confirms when queueing a print.
 *
 * Rows come from the G-code's declared tools: one row per tool, or a single
 * whole-print row when the revision declares at most one. A repeat starts
 * from the previous attempt's plan, matched against the current Spoolman
 * inventory: a spool is only offered again when the inventory still holds the
 * same spool of the same filament. IDs from another catalogue, or a spool that
 * was archived or used up, are flagged and left unselected rather than
 * silently mapped to an unrelated spool.
 */
import { uiText } from "@/lib/locale";
import type {
  CompatibilityRead,
  MaterialSlotRead,
  PlannedSpoolRead,
  PlannedSpoolWrite,
  PrintJobSpoolsRead,
  SpoolRead,
} from "@/types";

/** Spoolman's own provider name in Moonraker history. */
export const SPOOLMAN_PROVIDER = "spoolman";

export interface SpoolPlanRow {
  /** `null` is one spool for the whole print. */
  toolIndex: number | null;
  materialType: string | null;
  colorHex: string | null;
}

export type SpoolPlanNotice =
  /** The previous spool is not in the current inventory, or is another spool now. */
  | { kind: "unavailable"; spoolId: number; spoolName: string | null }
  /** The target printer reports its loaded spools and this one is not among them. */
  | { kind: "not_loaded"; spoolId: number }
  /** No previous plan: offered from the spool the printer reported for the run. */
  | { kind: "from_report"; spoolId: number };

export interface SpoolPlanEntry {
  spoolId: number | null;
  notice: SpoolPlanNotice | null;
}

/** Row identity inside one plan. */
export function rowKey(row: Pick<SpoolPlanRow, "toolIndex">): string {
  return row.toolIndex === null ? "print" : `tool-${row.toolIndex}`;
}

export function spoolLabel(spool: Pick<SpoolRead, "id" | "name" | "filament_name">): string {
  return (
    spool.filament_name || spool.name || uiText("Spool {value1}", { value1: String(spool.id) })
  );
}

/** The plan rows a revision's declared tools call for. */
export function planRows(requirements: CompatibilityRead["requirements"]): SpoolPlanRow[] {
  if (requirements.length <= 1) {
    const [only] = requirements;
    return [
      {
        toolIndex: null,
        materialType: only?.material_type ?? null,
        colorHex: only?.color_hex ?? null,
      },
    ];
  }
  return [...requirements]
    .sort((left, right) => left.tool_index - right.tool_index)
    .map((requirement) => ({
      toolIndex: requirement.tool_index,
      materialType: requirement.material_type,
      colorHex: requirement.color_hex,
    }));
}

/** Spools a printer currently reports as loaded, or `null` when it reports none. */
export function loadedSpoolIds(slots: readonly MaterialSlotRead[]): ReadonlySet<number> | null {
  const loaded = slots.flatMap((slot) =>
    slot.state === "loaded" && !slot.stale && slot.spool_id !== null ? [slot.spool_id] : [],
  );
  return loaded.length > 0 ? new Set(loaded) : null;
}

function sameSpool(
  inventory: readonly SpoolRead[],
  previous: Pick<PlannedSpoolRead, "spool_id" | "spool_filament_id">,
): SpoolRead | undefined {
  const spool = inventory.find((candidate) => candidate.id === previous.spool_id);
  if (!spool) return undefined;
  // The same ID on a different filament is a different catalogue or a reused ID.
  if (
    previous.spool_filament_id !== null &&
    spool.filament_id !== null &&
    spool.filament_id !== previous.spool_filament_id
  )
    return undefined;
  return spool;
}

function offered(
  inventory: readonly SpoolRead[],
  loaded: ReadonlySet<number> | null,
  previous: Pick<PlannedSpoolRead, "spool_id" | "spool_name" | "spool_filament_id">,
  fromReport: boolean,
): SpoolPlanEntry {
  const spool = sameSpool(inventory, previous);
  if (!spool)
    return {
      spoolId: null,
      notice: { kind: "unavailable", spoolId: previous.spool_id, spoolName: previous.spool_name },
    };
  if (loaded !== null && !loaded.has(spool.id))
    return { spoolId: spool.id, notice: { kind: "not_loaded", spoolId: spool.id } };
  return {
    spoolId: spool.id,
    notice: fromReport ? { kind: "from_report", spoolId: spool.id } : null,
  };
}

/**
 * The selection a repeat starts from, per row.
 *
 * A previous per-tool plan fills its tools; a whole-print plan fills a
 * whole-print row. With no plan, a single-row revision whose run reported
 * exactly one Spoolman spool offers that spool. A flat report never fills
 * several tools: it does not say which tool used which spool.
 */
export function prefillPlan(
  rows: readonly SpoolPlanRow[],
  previous: PrintJobSpoolsRead,
  inventory: readonly SpoolRead[],
  loaded: ReadonlySet<number> | null,
): ReadonlyMap<string, SpoolPlanEntry> {
  const entries = new Map<string, SpoolPlanEntry>();
  for (const row of rows) {
    const planned = previous.planned.find((entry) => entry.tool_index === row.toolIndex);
    entries.set(
      rowKey(row),
      planned ? offered(inventory, loaded, planned, false) : { spoolId: null, notice: null },
    );
  }
  const reported = new Map(
    previous.reported
      .filter((entry) => entry.provider === SPOOLMAN_PROVIDER)
      .map((entry) => [entry.spool_id, entry]),
  );
  const [only] = rows;
  if (previous.planned.length === 0 && rows.length === 1 && only && reported.size === 1) {
    const [report] = reported.values();
    if (report) entries.set(rowKey(only), offered(inventory, loaded, report, true));
  }
  return entries;
}

/** The plan to submit: each row that has a spool, labelled from the inventory. */
export function planToSubmit(
  rows: readonly SpoolPlanRow[],
  selection: Readonly<Record<string, number | null>>,
  inventory: readonly SpoolRead[],
): PlannedSpoolWrite[] {
  return rows.flatMap((row) => {
    const spoolId = selection[rowKey(row)] ?? null;
    const spool = spoolId === null ? undefined : inventory.find((item) => item.id === spoolId);
    return spool
      ? [
          {
            tool_index: row.toolIndex,
            spool_id: spool.id,
            spool_name: spoolLabel(spool),
            spool_filament_id: spool.filament_id,
          },
        ]
      : [];
  });
}
