import { parseApiError } from "@/lib/errors";
import { formatNumber, parseApiInstant } from "@/lib/format";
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

export function readingValue(quantity: Quantity, value: number) {
  return formatNumber(value / (quantity === "power" ? 1000 : 1_000_000), {
    maximumFractionDigits: quantity === "power" ? 3 : 6,
  });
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
