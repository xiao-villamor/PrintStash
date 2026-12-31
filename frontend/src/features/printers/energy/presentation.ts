import {
  formatEnergy,
  formatPower,
  kwhFromMilliwattHours,
  wattsFromMilliwatts,
} from "@/lib/electricity";
import { parseApiError } from "@/lib/errors";
import { parseApiInstant } from "@/lib/format";
import type { EnergyProvider, Quantity } from "@/lib/api/energy";
import type { Locale, MessageKey } from "@/lib/i18n";

export function providerLabel(provider: EnergyProvider): MessageKey {
  if (provider === "tasmota") return "energy.tasmota";
  return provider === "home_assistant" ? "energy.homeAssistant" : "energy.shelly";
}

export function energyDate(value: string | null, locale: Locale): string | null {
  const instant = parseApiInstant(value);
  return (
    instant &&
    new Intl.DateTimeFormat(locale, { dateStyle: "short", timeStyle: "medium" }).format(instant)
  );
}

/**
 * Readings arrive in mW and mWh. Show them at the precision a person reads a
 * plug at: tenths of a watt and whole watt-hours, never the storage precision.
 */
/** A value already in watts or kilowatt-hours, with its unit. */
export function quantityText(quantity: Quantity, value: number) {
  return quantity === "power" ? formatPower(value) : formatEnergy(value);
}

/** A stored reading (milliwatts or milliwatt-hours) in watts or kilowatt-hours. */
export function readingAmount(quantity: Quantity, value: number) {
  return quantity === "power" ? wattsFromMilliwatts(value) : kwhFromMilliwattHours(value);
}

/** A stored reading with its unit. */
export function readingText(quantity: Quantity, value: number) {
  return quantityText(quantity, readingAmount(quantity, value));
}

export function energyError(error: Error): MessageKey {
  const { status, code } = parseApiError(error);
  if (status === 401 || status === 403) return "energy.denied";
  if (code === "energy_print_in_progress") return "energy.printInProgress";
  if (code === "energy_probe_expired" || code === "energy_probe_required") return "energy.expired";
  if (code === "energy_outlet_in_use") return "energy.outletInUse";
  if (status === 429) return "energy.slowDown";
  if (status === 409 || status === 412) return "energy.conflict";
  if (status === 400 || status === 422) return "energy.invalid";
  if (status === 404 || status === 410) return "energy.missing";
  return "energy.requestFailed";
}

export function diagnostic(code: string | null): MessageKey | null {
  switch (code) {
    case null:
      return null;
    case "authentication":
    case "invalid_credential":
      return "energy.checkCredentials";
    case "timeout":
    case "transport_failure":
    case "dns_failure":
      return "energy.checkReachability";
    case "unsafe_target":
    case "redirect":
    case "tls_configuration":
      return "energy.checkDestination";
    case "not_found":
    case "invalid_selection":
    case "energy_no_sensors":
    case "incompatible_sensor":
    case "invalid_value":
      return "energy.checkSensor";
    case "unavailable":
    case "energy_stale":
    case "energy_freshness_unverified":
    case "invalid_timestamp":
      return "energy.checkPublication";
    case "identity_changed":
      return "energy.changedIdentity";
    case "confirm_consumption_total":
      return "energy.checkTotal";
    default:
      return "energy.checkFailed";
  }
}

export type Sample = { time: number; value: number | null };

/**
 * A line must not bridge an outage. A pause well beyond the usual cadence
 * becomes an empty sample, so the chart shows a gap instead of a slope.
 */
export function withGaps(samples: Sample[]): Sample[] {
  if (samples.length < 3) return samples;
  const steps = samples
    .slice(1)
    .map((sample, index) => sample.time - samples[index].time)
    .sort((left, right) => left - right);
  const limit = steps[Math.floor(steps.length / 2)] * 3;
  return samples.flatMap((sample, index) =>
    index > 0 && sample.time - samples[index - 1].time > limit
      ? [{ time: samples[index - 1].time + 1, value: null }, sample]
      : [sample],
  );
}

// A flat stretch must still read as a scale, not four equal tick labels.
const MINIMUM_SPAN = { power: 10, energy: 0.1 } as const satisfies Record<Quantity, number>;
const TICKS = 4;

/** A round step (1, 2, 2.5 or 5 times a power of ten) at least `raw` wide. */
function roundStep(raw: number) {
  const magnitude = 10 ** Math.floor(Math.log10(raw));
  const factor = [1, 2, 2.5, 5, 10].find((candidate) => candidate * magnitude >= raw) ?? 10;
  return factor * magnitude;
}

/**
 * The value axis for the plotted range: evenly spaced round ticks, at least one
 * readable span wide. Power starts at zero so idle and printing draw compare
 * at a glance; the counter only needs the window it moved through.
 */
export function valueScale(quantity: Quantity, low: number, high: number) {
  const floor = quantity === "power" ? 0 : low;
  const step = roundStep(Math.max(high - floor, MINIMUM_SPAN[quantity]) / TICKS);
  let start = Math.floor(floor / step) * step;
  if (start + step * TICKS < high) start = Math.ceil(high / step) * step - step * TICKS;
  const ticks = Array.from({ length: TICKS + 1 }, (_, index) =>
    Number((start + step * index).toPrecision(12)),
  );
  const domain: [number, number] = [ticks[0], ticks[TICKS]];
  return { domain, ticks };
}
