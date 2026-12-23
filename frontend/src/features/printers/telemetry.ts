import { uiText } from "@/lib/locale";
import type { PrinterRead, PrinterSnapshot } from "@/types";

export const HEATER_WINDOW_MS = 5 * 60_000;
export const HEATER_SAMPLE_LIMIT = 1200;
export const HEATER_GAP_MS = 15_000;

export interface HeaterSample {
  at: number;
  degrees: number;
  connection: number;
}

type HeaterObservation = HeaterSample | (Omit<HeaterSample, "degrees"> & { degrees: null });

export interface HeaterHistory {
  extruder: readonly HeaterObservation[];
  heater_bed: readonly HeaterObservation[];
}

export const emptyHeaterHistory: HeaterHistory = { extruder: [], heater_bed: [] };

export function finiteReading(value: number | null | undefined): number | null {
  return value != null && Number.isFinite(value) ? value : null;
}

export function activePrintState(state: string | undefined): "printing" | "paused" | null {
  return state === "running"
    ? "printing"
    : state === "printing" || state === "paused"
      ? state
      : null;
}

/**
 * The print another start would replace. What the printer reports live is newer than the
 * status the server stored, so it decides when both are known.
 */
export function printInTheWay(printer: Pick<PrinterRead, "status">, live?: PrinterSnapshot) {
  return activePrintState(live?.print_stats?.state ?? printer.status);
}

export function printInTheWayReason(state: "printing" | "paused") {
  return uiText(
    state === "paused"
      ? "A print is paused on this printer. Finish or cancel it before starting another."
      : "This printer is printing. Wait for it to finish before starting another.",
  );
}

export function observeHeaters(
  history: HeaterHistory,
  patch: PrinterSnapshot,
  at: number,
  connection: number,
  fullSnapshot = false,
): HeaterHistory {
  function observe(samples: readonly HeaterObservation[], value: number | null | undefined) {
    if (value === undefined && !fullSnapshot) return samples;
    const degrees = finiteReading(value);
    if (degrees === null && (samples.length === 0 || samples.at(-1)?.degrees === null)) {
      return samples;
    }
    return [
      ...samples.filter(
        (sample) =>
          sample.at >= at - HEATER_WINDOW_MS && (sample.at !== at || sample.degrees === null),
      ),
      { at, degrees, connection },
    ].slice(-HEATER_SAMPLE_LIMIT);
  }
  const extruder = observe(history.extruder, patch.extruder?.temperature);
  const heater_bed = observe(history.heater_bed, patch.heater_bed?.temperature);
  if (extruder === history.extruder && heater_bed === history.heater_bed) return history;
  return { extruder, heater_bed };
}

export function heaterSegments(samples: readonly HeaterObservation[]): HeaterSample[][] {
  const segments: HeaterSample[][] = [];
  let previous: HeaterSample | undefined;
  for (const sample of samples) {
    if (sample.degrees === null) {
      previous = undefined;
      continue;
    }
    const segment = segments.at(-1);
    if (
      !segment ||
      !previous ||
      sample.connection !== previous.connection ||
      sample.at - previous.at > HEATER_GAP_MS
    ) {
      segments.push([sample]);
    } else {
      segment.push(sample);
    }
    previous = sample;
  }
  return segments;
}

const NICE_STEPS = [1, 2, 5, 10, 20, 25, 50, 100, 200, 500] as const;

/** Round temperature ticks from zero: 0, 10, 20, 30 rather than 0, 7, 14, 21. */
export function temperatureTicks(values: readonly (number | null | undefined)[]) {
  // An empty or all-zero chart still shows a room-temperature scale.
  const peak = Math.max(50, ...values.filter((value): value is number => value != null));
  const step = NICE_STEPS.find((candidate) => peak / candidate <= 4) ?? 1000;
  const top = Math.max(step, Math.ceil(peak / step) * step);
  return Array.from({ length: top / step + 1 }, (_, index) => index * step);
}

const MINUTE = 60_000;
const HOUR = 60 * MINUTE;
const TIME_STEPS = [
  MINUTE,
  2 * MINUTE,
  5 * MINUTE,
  10 * MINUTE,
  15 * MINUTE,
  30 * MINUTE,
  HOUR,
  2 * HOUR,
  3 * HOUR,
  6 * HOUR,
  12 * HOUR,
  24 * HOUR,
  2 * 24 * HOUR,
  7 * 24 * HOUR,
] as const;

/** Milliseconds the zone's wall clock is ahead of UTC at an instant. */
function zoneOffset(at: number, timeZone: string) {
  const parts = Object.fromEntries(
    new Intl.DateTimeFormat("en-US", {
      timeZone,
      hourCycle: "h23",
      year: "numeric",
      month: "numeric",
      day: "numeric",
      hour: "numeric",
      minute: "numeric",
      second: "numeric",
    })
      .formatToParts(at)
      .map(({ type, value }) => [type, Number(value)]),
  );
  const wall = Date.UTC(
    parts.year,
    parts.month - 1,
    parts.day,
    parts.hour,
    parts.minute,
    parts.second,
  );
  return wall - Math.floor(at / 1000) * 1000;
}

/** At most six time ticks on round wall-clock marks: 10:00, 10:15, … or midnights. */
export function niceTimeTicks(from: number, to: number, timeZone: string) {
  const step = TIME_STEPS.find((candidate) => (to - from) / candidate <= 6) ?? TIME_STEPS.at(-1)!;
  const offset = zoneOffset(from, timeZone);
  const ticks: number[] = [];
  for (let at = Math.ceil((from + offset) / step) * step - offset; at <= to; at += step)
    ticks.push(at);
  return ticks;
}

export { mergeTelemetryDelta, STEP_MS, telemetryCursor } from "./telemetry-delta";
export { supportsTelemetryStep } from "./telemetry-options";
export { useTelemetryRefresh } from "./telemetry-refresh";
