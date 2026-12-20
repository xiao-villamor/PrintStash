export * from "@printstash/domain/card-metrics";
import {
  CARD_METRIC_OPTIONS as options,
  CARD_METRIC_STORAGE_KEY,
  DEFAULT_CARD_METRICS,
  parseCardMetrics,
  type CardMetrics,
} from "@printstash/domain/card-metrics";
import { knownUiText } from "./locale";

export const CARD_METRIC_OPTIONS = options.map((option) => ({
  ...option,
  get label() {
    return knownUiText(option.label);
  },
  get abbr() {
    return knownUiText(option.abbr);
  },
}));

// A failed write stays authoritative for this document; reload starts from storage.
let documentChoice: { value: CardMetrics; pending: boolean } | null = null;
const copyMetrics = (value: CardMetrics): CardMetrics => [...value];

export function readCardMetrics(): CardMetrics {
  if (!("window" in globalThis)) return copyMetrics(DEFAULT_CARD_METRICS);
  if (documentChoice?.pending) return copyMetrics(documentChoice.value);
  let raw: string | null;
  try {
    raw = window.localStorage.getItem(CARD_METRIC_STORAGE_KEY);
  } catch {
    return copyMetrics(documentChoice?.value ?? DEFAULT_CARD_METRICS);
  }
  const value = parseCardMetrics(raw);
  documentChoice = { value, pending: false };
  return copyMetrics(value);
}

export function writeCardMetrics(metrics: CardMetrics): void {
  if (!("window" in globalThis)) return;
  // Encoding/input failures are not optional persistence failures.
  const raw = JSON.stringify(metrics);
  documentChoice = { value: copyMetrics(metrics), pending: true };
  try {
    window.localStorage.setItem(CARD_METRIC_STORAGE_KEY, raw);
    documentChoice.pending = false;
  } catch {
    // Keep the selected browser preference usable until a later write succeeds.
  }
}
