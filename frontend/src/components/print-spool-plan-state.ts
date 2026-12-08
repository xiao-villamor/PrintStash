import { useState } from "react";
import { uiText } from "@/lib/locale";
import type { MaterialSlotRead, SpoolRead } from "@/types";
import type {
  PlannedSpoolSelection,
  PrintSpoolHistory,
  PrintSpoolSnapshot,
} from "@/types/print-spools";

export function printSpoolLabel(spool: Pick<PrintSpoolSnapshot, "spool_id" | "name">) {
  const number = uiText("Spool {value1}", { value1: String(spool.spool_id) });
  return spool.name ? `${spool.name} · ${number}` : number;
}

interface SpoolPlanInput {
  scope: string;
  spools: readonly SpoolRead[];
  slots: readonly MaterialSlotRead[];
  catalogKey?: string | null;
  previous?: PrintSpoolHistory;
  toolKeys?: readonly string[];
}

export function usePrintSpoolPlan({
  scope,
  spools,
  slots,
  catalogKey,
  previous,
  toolKeys,
}: SpoolPlanInput) {
  const choicesScope = `${scope}:${catalogKey ?? ""}`;
  const [draft, setDraft] = useState<{ scope: string; choices: Map<string, number | null> }>();
  const choices = draft?.scope === choicesScope ? draft.choices : undefined;
  const history = [...(previous?.reported_spools ?? []), ...(previous?.planned_spools ?? [])];
  const knownTools = history.flatMap((row) => (row.tool_key ? [row.tool_key] : []));
  const tools = [...new Set([...(toolKeys ?? []), ...knownTools, ...(choices?.keys() ?? [])])];
  if (tools.length === 0) tools.push("T0");
  const inventory = new Map(
    spools.filter((spool) => !spool.archived).map((spool) => [spool.id, spool]),
  );
  const selections = new Map<string, PlannedSpoolSelection>();
  const locations = new Map<string, string>();
  const unmatchedTools = new Set<string>();
  for (const tool of tools) {
    const reported = (previous?.reported_spools ?? []).filter((row) => row.tool_key === tool);
    const selected = previous?.planned_spools ?? [];
    const single = tools.length === 1 && history.length === 1 ? history[0] : undefined;
    const suggestion =
      reported.length > 1
        ? undefined
        : (reported[0] ?? selected.find((spool) => spool.tool_key === tool) ?? single);
    const suggestedId =
      catalogKey && suggestion?.catalog_key === catalogKey ? suggestion.spool_id : null;
    if (suggestion && (suggestedId == null || !inventory.has(suggestedId)))
      unmatchedTools.add(tool);
    const id = choices?.has(tool) ? choices.get(tool) : suggestedId;
    const spool = id == null ? undefined : inventory.get(id);
    if (!spool) continue;
    const loaded = slots.filter(
      (slot) => !slot.stale && slot.state === "loaded" && slot.spool_id === spool.id,
    );
    const slot = loaded.length === 1 ? loaded[0] : undefined;
    const location = slot?.label || spool.location;
    if (location) locations.set(tool, location);
    selections.set(tool, {
      tool_key: tool,
      spool_id: spool.id,
      slot_key: slot?.slot_key,
      name: spool.filament_name || spool.name,
      material: spool.material,
      color_hex: spool.color_hex,
    });
  }

  function choose(tool: string, spoolId: number | null) {
    setDraft((current) => ({
      scope: choicesScope,
      choices: new Map(current?.scope === choicesScope ? current.choices : undefined).set(
        tool,
        spoolId,
      ),
    }));
  }

  function addTool() {
    let index = 0;
    while (tools.includes(`T${index}`)) index++;
    choose(`T${index}`, null);
  }

  return { tools, selections, choose, addTool, previous, inventory, unmatchedTools, locations };
}
