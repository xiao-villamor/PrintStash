import type { PreparePrintRead } from "@/types/printers";

export function loadedSpoolWeightWarnings(setup: PreparePrintRead | undefined) {
  const spools = new Map<
    number,
    { label: string; labels: Set<string>; remaining: number | null; usage: number | null }
  >();

  for (const { requirement, match } of setup?.tools ?? []) {
    const slot = match.slot;
    if (match.state !== "matched" || slot?.spool_id == null) continue;

    const spool = spools.get(slot.spool_id) ?? {
      label: [slot.spool_name, slot.material, `#${slot.spool_id}`].filter(Boolean).join(" · "),
      labels: new Set<string>(),
      remaining: slot.remaining_weight_g,
      usage: 0,
    };
    spool.labels.add(slot.label);
    const weight = requirement.weight_g;
    spool.usage =
      spool.usage !== null && weight != null && Number.isFinite(weight) && weight > 0
        ? spool.usage + weight
        : null;
    if (spool.remaining !== slot.remaining_weight_g) spool.remaining = null;
    spools.set(slot.spool_id, spool);
  }

  return [...spools.entries()].flatMap(([id, spool]) => {
    const usage = spool.usage;
    const remaining =
      spool.remaining !== null && Number.isFinite(spool.remaining) && spool.remaining >= 0
        ? spool.remaining
        : null;
    const missing =
      usage !== null && remaining !== null ? Math.round((usage - remaining) * 1e4) / 1e4 : null;
    return missing === null || missing > 0
      ? [{ id, label: [...spool.labels, spool.label].join(" · "), usage, remaining, missing }]
      : [];
  });
}
