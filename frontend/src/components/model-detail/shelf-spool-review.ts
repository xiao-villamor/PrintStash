import type { PreparePrintRead } from "@/types/printers";
import type { SpoolRead } from "@/types/spoolman";

import { loadedSpoolBalances } from "./loaded-spool-weight";
import { assignShelfSpools, type SpoolCost } from "./shelf-spool-assignment";
import { colorDistance, filamentHex, isCloseColor } from "./shelf-spool-match";

type Tool = PreparePrintRead["tools"][number];
type Status = "loaded" | "shelf" | "missing" | "unverified";
type LoadedProblem = "material" | "color" | "weight" | "unknown" | null;

interface Candidate {
  spool: SpoolRead;
  distance: number;
  balance: number | null;
}

function weight(value: number | null | undefined, minimum = 0) {
  return value != null && Number.isFinite(value) && value >= minimum ? value : null;
}

function distanceFor(tools: readonly Tool[], color: string | null) {
  let worst = 0;
  for (const { requirement } of tools) {
    const distance = colorDistance(requirement.color_hex, color);
    if (distance === null) return null;
    worst = Math.max(worst, distance);
  }
  return worst;
}

function compareCandidates(a: Candidate, b: Candidate) {
  const tier = ({ balance }: Candidate) => (balance === null ? 2 : balance < 0 ? 1 : 0);
  return (
    tier(a) - tier(b) ||
    a.distance - b.distance ||
    Math.abs(a.balance ?? 0) - Math.abs(b.balance ?? 0) ||
    a.spool.id - b.spool.id
  );
}

export function buildShelfReview(setup: PreparePrintRead, spools: readonly SpoolRead[] | null) {
  const balances = new Map(loadedSpoolBalances(setup).map((balance) => [balance.id, balance]));
  const occupied = new Set(
    setup.slots.flatMap((slot) => (slot.spool_id === null ? [] : [slot.spool_id])),
  );
  for (const id of balances.keys()) occupied.add(id);
  const inventory = new Map((spools ?? []).map((spool) => [spool.id, spool]));
  const stock = [...inventory.values()].filter(
    (spool) => !spool.archived && !occupied.has(spool.id),
  );
  const grouped = new Set<number>();
  const rows = setup.tools.flatMap((tool) => {
    const loaded = tool.match.slot;
    const id = loaded?.spool_id;
    const shared = tool.match.state === "matched" && id != null ? balances.get(id) : undefined;
    if (shared) {
      if (grouped.has(shared.id)) return [];
      grouped.add(shared.id);
    }
    const tools = shared?.tools ?? [tool];
    const needed = shared ? shared.usage : weight(tool.requirement.weight_g, Number.MIN_VALUE);
    const known =
      needed !== null &&
      tools.every(
        ({ requirement }) => filamentHex(requirement.color_hex) && requirement.material_type.trim(),
      );
    const loadedColor =
      id != null && inventory.get(id)?.is_multicolor ? null : (loaded?.color_hex ?? null);
    const loadedDistance = distanceFor(tools, loadedColor);
    let loadedProblem: LoadedProblem = "unknown";
    if (tool.match.state === "material_mismatch") loadedProblem = "material";
    if (shared) {
      if (loadedDistance !== null && !isCloseColor(loadedDistance)) loadedProblem = "color";
      else if (shared.missing !== null && shared.missing > 0) loadedProblem = "weight";
      else if (known && isCloseColor(loadedDistance) && shared.missing !== null)
        loadedProblem = null;
    }

    const possible: Candidate[] = [];
    if (known && needed !== null && loadedProblem !== null) {
      for (const spool of stock) {
        if (
          spool.is_multicolor ||
          spool.material?.trim().toLowerCase() !==
            tool.requirement.material_type.trim().toLowerCase()
        )
          continue;
        const distance = distanceFor(tools, spool.color_hex);
        if (!isCloseColor(distance)) continue;
        const remaining = weight(spool.remaining_weight);
        const balance = remaining === null ? null : Math.round((remaining - needed) * 1e4) / 1e4;
        possible.push({ spool, distance, balance });
      }
    }
    const groups = new Map<string, Candidate[]>();
    for (const candidate of possible.sort(compareCandidates)) {
      const { spool } = candidate;
      const key = spool.filament_id == null ? `spool:${spool.id}` : `filament:${spool.filament_id}`;
      const group = groups.get(key) ?? [];
      group.push(candidate);
      groups.set(key, group);
    }
    return [
      {
        tools,
        needed,
        known,
        loaded,
        loadedColor,
        loadedDistance,
        loadedProblem,
        loadedShortBy: shared?.missing ?? null,
        possible,
        groups: [...groups.values()],
      },
    ];
  });

  const ids = assignShelfSpools(
    rows.map(({ possible }) => {
      const costs = new Map<number, SpoolCost>();
      for (const { spool, distance, balance } of possible) {
        if (balance !== null && balance >= 0)
          costs.set(spool.id, [
            distance === 0 ? 0 : 1,
            Math.round(distance * 1e9),
            Math.round(balance * 1e4),
          ]);
      }
      return costs;
    }),
  );
  const assignments = new Map<number, number[]>();
  const counts = { loaded: 0, shelf: 0, missing: 0, unverified: 0 } satisfies Record<
    Status,
    number
  >;
  const results = rows.map(({ possible, known, ...row }, index) => {
    const recommended = possible.find(({ spool }) => spool.id === ids[index]) ?? null;
    let status: Status;
    if (row.loadedProblem === null) status = "loaded";
    else if (recommended) status = "shelf";
    else if (!known || spools === null || possible.some(({ balance }) => balance === null))
      status = "unverified";
    else status = "missing";
    if (recommended)
      assignments.set(
        recommended.spool.id,
        row.tools.map(({ requirement }) => requirement.tool_index),
      );
    counts[status]++;
    return { ...row, status, recommended };
  });
  return { rows: results, counts, assignments };
}

export type ShelfReview = ReturnType<typeof buildShelfReview>;
