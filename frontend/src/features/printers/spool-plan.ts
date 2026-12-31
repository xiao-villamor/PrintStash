/**
 * The spool plan an operator confirms when queueing a print.
 *
 * Rows come from the G-code's declared tools. A repeat uses the same
 * whole-print or per-tool plan as the verified previous attempt.
 * Only a matching inventory target proves
 * that a prior selection can carry over. Spool IDs alone are history hints.
 */
import { uiText } from "@/lib/locale";
import type {
  CompatibilityRead,
  PlannedSpoolRead,
  PlannedSpoolWrite,
  PrintJobSpoolsRead,
  SpoolRead,
} from "@/types";

export interface SpoolPlanRow {
  /** `null` is one spool for the whole print. */
  toolIndex: number | null;
  materialType: string | null;
  colorHex: string | null;
}

export type SpoolPlanNotice =
  /** The previous spool is not in the current inventory, or is another spool now. */
  (
    | { kind: "unavailable"; spoolId: number; spoolName: string | null }
    | { kind: "previous"; spoolId: number; spoolName: string | null }
    | { kind: "selection_changed"; spoolName: string }
  ) & { requiresDecision?: true };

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

/** Snapshot exactly what the operator chose before another inventory read can arrive. */
export type SpoolChoice = Omit<PlannedSpoolWrite, "tool_index" | "spool_name"> & {
  spool_name: string;
  spool_selection_target?: string;
};

export function chooseSpool(spool: SpoolRead): SpoolChoice {
  const choice: SpoolChoice = {
    spool_id: spool.id,
    spool_name: Array.from(spoolLabel(spool)).slice(0, 256).join(""),
    spool_filament_id: spool.filament_id,
  };
  if (spool.selection_target) choice.spool_selection_target = spool.selection_target;
  return choice;
}

export function currentSpool(
  choice: SpoolChoice,
  inventory: readonly SpoolRead[],
): SpoolRead | undefined {
  return inventory.find(
    (spool) =>
      spool.id === choice.spool_id &&
      spool.filament_id === choice.spool_filament_id &&
      (spool.selection_target ?? undefined) === choice.spool_selection_target,
  );
}

export function spoolPlanTarget(
  choices: readonly SpoolChoice[],
): { kind: "none" } | { kind: "mixed" } | { kind: "bound"; target: string } {
  const targets = new Set(choices.map((choice) => choice.spool_selection_target));
  if (targets.size > 1) return { kind: "mixed" };
  const [target] = targets;
  return target ? { kind: "bound", target } : { kind: "none" };
}

/** The plan rows a revision's declared tools call for. */
export function planRows(
  requirements: CompatibilityRead["requirements"],
  verifiedPlan?: readonly PlannedSpoolRead[],
): SpoolPlanRow[] {
  const previousTool = verifiedPlan?.[0]?.tool_index;
  if (previousTool === null || (previousTool === undefined && requirements.length <= 1)) {
    const only = requirements.length === 1 ? requirements[0] : undefined;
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
  previous: Pick<PlannedSpoolRead, "spool_id" | "spool_name" | "spool_filament_id">,
  target: string | null | undefined,
): SpoolPlanEntry {
  const spool = sameSpool(inventory, previous);
  if (!spool)
    return {
      spoolId: null,
      notice: { kind: "unavailable", spoolId: previous.spool_id, spoolName: previous.spool_name },
    };
  if (!target || target !== spool.selection_target)
    return {
      spoolId: null,
      notice: {
        kind: "previous",
        spoolId: previous.spool_id,
        spoolName: previous.spool_name,
      },
    };
  return {
    spoolId: spool.id,
    notice: null,
  };
}

/**
 * The selection a repeat starts from, per row.
 *
 * A previous per-tool plan fills its tools; a whole-print plan fills a
 * whole-print row. Printer reports carry no selection proof.
 */
export function prefillPlan(
  rows: readonly SpoolPlanRow[],
  previous: Pick<PrintJobSpoolsRead, "planned" | "selection_target">,
  inventory: readonly SpoolRead[],
): ReadonlyMap<string, SpoolPlanEntry> {
  const entries = new Map<string, SpoolPlanEntry>();
  for (const row of rows) {
    const planned = previous.planned.find((entry) => entry.tool_index === row.toolIndex);
    entries.set(
      rowKey(row),
      planned
        ? offered(inventory, planned, previous.selection_target)
        : { spoolId: null, notice: null },
    );
  }
  return entries;
}

/** The plan to submit, preserving the label and identity captured at selection. */
export function planToSubmit(
  rows: readonly SpoolPlanRow[],
  selection: Readonly<Record<string, SpoolChoice | null>>,
): PlannedSpoolWrite[] {
  return rows.flatMap((row) => {
    const spool = selection[rowKey(row)];
    return spool
      ? [
          {
            tool_index: row.toolIndex,
            spool_id: spool.spool_id,
            spool_name: spool.spool_name,
            spool_filament_id: spool.spool_filament_id,
          },
        ]
      : [];
  });
}
