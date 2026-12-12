import { parseApiError } from "@/lib/errors";

export function accessDenied(error: Error): boolean {
  return [401, 403, 404, 410].includes(parseApiError(error).status);
}

export function writeProblem(error: Error) {
  const { status, code } = parseApiError(error);
  if (code === "energy_tariff_changed") return "conflict";
  if (code === "energy_clock_changed") return "clockChanged";
  if (code === "energy_tariff_backdated") return "backdated";
  if (status === 422) return "invalidCalendar";
  if (status === 0 || status >= 500) return "unknown";
  return "writeFailed";
}
