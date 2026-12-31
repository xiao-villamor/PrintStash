import type { PrinterRead } from "@/types";

/** The part of the fleet a person is looking at, shared by the printers, the queue and a new job. */
export interface FleetScope {
  printer: string | null;
  group: string | null;
}

export const WHOLE_FLEET: FleetScope = { printer: null, group: null };

const UNGROUPED = "ungrouped";
const GROUP_PREFIX = "group:";

export function printerGroup(printer: Pick<PrinterRead, "group">): string | null {
  return printer.group?.trim() || null;
}

export function groupOptionValue(name: string | null): string {
  return name === null ? UNGROUPED : GROUP_PREFIX + name;
}

/** The group an option stands for; null for printers without one. */
export function groupOptionName(value: string): string | null {
  return value === UNGROUPED ? null : value.slice(GROUP_PREFIX.length);
}

export function readFleetScope(params: URLSearchParams): FleetScope {
  const printer = params.get("printer");
  const group = params.get("group");
  return {
    printer: printer && /^(unassigned|[1-9]\d*)$/.test(printer) ? printer : null,
    group:
      group === UNGROUPED || (group?.startsWith(GROUP_PREFIX) && group !== GROUP_PREFIX)
        ? group
        : null,
  };
}

export function writeFleetScope(params: URLSearchParams, scope: FleetScope): void {
  for (const key of ["printer", "group"] as const) {
    const value = scope[key];
    if (value === null) params.delete(key);
    else params.set(key, value);
  }
}

/** Whether a new job from this scope may go to the printer without asking. */
export function inFleetScope(printer: PrinterRead, scope: FleetScope): boolean {
  return (
    (scope.printer === null ||
      scope.printer === "unassigned" ||
      scope.printer === String(printer.id)) &&
    (scope.group === null || scope.group === groupOptionValue(printerGroup(printer)))
  );
}

export function scopedTargetGroup(printers: readonly PrinterRead[], scope: FleetScope): string {
  if (scope.printer !== null || scope.group === null) return "";
  const group = printers.find((printer) => inFleetScope(printer, scope))?.group ?? "";
  return group.trim() && group;
}
