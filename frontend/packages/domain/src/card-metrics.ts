export const CARD_METRIC_STORAGE_KEY = "printstash.card.metrics";

export const CARD_METRIC_OPTIONS = [
  { id: "layer_height", label: "Layer height", abbr: "LYR" },
  { id: "print_time", label: "Print time", abbr: "TIME" },
  { id: "filament_weight", label: "Filament weight", abbr: "WGT" },
  { id: "material", label: "Material", abbr: "MAT" },
  { id: "slicer", label: "Slicer", abbr: "SLR" },
  { id: "file_count", label: "File count", abbr: "FILES" },
] as const;

export type CardMetricId = (typeof CARD_METRIC_OPTIONS)[number]["id"];
export type CardMetrics = [CardMetricId, CardMetricId, CardMetricId];

export const DEFAULT_CARD_METRICS: CardMetrics = ["layer_height", "print_time", "filament_weight"];

/**
 * Match one decoded JSON entry against the known metric options. The stored
 * value is user-editable browser storage, so an entry only becomes a
 * `CardMetricId` by equalling one of the ids we ship.
 */
function toCardMetricId(entries: readonly unknown[], index: number): CardMetricId | null {
  const entry = entries[index];
  return CARD_METRIC_OPTIONS.find((option) => option.id === entry)?.id ?? null;
}

/** An unreadable selection resets all three slots. Repeated known ids are valid. */
export function parseCardMetrics(raw: string | null): CardMetrics {
  if (!raw) return [...DEFAULT_CARD_METRICS];
  let decoded: unknown;
  try {
    decoded = JSON.parse(raw);
  } catch {
    return [...DEFAULT_CARD_METRICS];
  }
  if (!Array.isArray(decoded) || decoded.length !== 3) return [...DEFAULT_CARD_METRICS];
  const entries: readonly unknown[] = decoded;
  const first = toCardMetricId(entries, 0);
  const second = toCardMetricId(entries, 1);
  const third = toCardMetricId(entries, 2);
  if (first === null || second === null || third === null) return [...DEFAULT_CARD_METRICS];
  return [first, second, third];
}

// Keep the default Library card order for preferences saved before direct editing.
export function cardMetricsInDisplayOrder(metrics: CardMetrics): CardMetrics {
  const [first, second, third] = metrics;
  return first === "layer_height" && second === "print_time" && third === "filament_weight"
    ? [second, third, first]
    : [first, second, third];
}
