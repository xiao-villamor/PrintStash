import { formatNumber } from "@/lib/format";
import type { PreparePrintRead } from "@/types/printers";

export function formatSpoolWeight(weight: number) {
  return formatNumber(weight, { style: "unit", unit: "gram", maximumFractionDigits: 4 });
}

export function loadedSpoolBalances(setup: PreparePrintRead | undefined) {
  const spools = new Map<
    number,
    {
      label: string;
      labels: Set<string>;
      remaining: number | null;
      usage: number | null;
      tools: PreparePrintRead["tools"];
    }
  >();

  for (const tool of setup?.tools ?? []) {
    const { requirement, match } = tool;
    const slot = match.slot;
    if (match.state !== "matched" || slot?.spool_id == null) continue;

    const spool = spools.get(slot.spool_id) ?? {
      label: [slot.spool_name, slot.material, `#${slot.spool_id}`].filter(Boolean).join(" · "),
      labels: new Set<string>(),
      remaining: slot.remaining_weight_g,
      usage: 0,
      tools: [],
    };
    spool.labels.add(slot.label);
    spool.tools.push(tool);
    const weight = requirement.weight_g;
    spool.usage =
      spool.usage !== null && weight != null && Number.isFinite(weight) && weight > 0
        ? spool.usage + weight
        : null;
    if (spool.remaining !== slot.remaining_weight_g) spool.remaining = null;
    spools.set(slot.spool_id, spool);
  }

  return [...spools.entries()].map(([id, spool]) => {
    const usage = spool.usage;
    const remaining =
      spool.remaining !== null && Number.isFinite(spool.remaining) && spool.remaining >= 0
        ? spool.remaining
        : null;
    const missing =
      usage !== null && remaining !== null ? Math.round((usage - remaining) * 1e4) / 1e4 : null;
    return {
      id,
      label: [...spool.labels, spool.label].join(" · "),
      usage,
      remaining,
      missing,
      tools: spool.tools,
    };
  });
}

export function loadedSpoolWeightWarnings(setup: PreparePrintRead | undefined) {
  return loadedSpoolBalances(setup).flatMap(({ id, label, usage, remaining, missing }) =>
    missing === null || missing > 0 ? [{ id, label, usage, remaining, missing }] : [],
  );
}
