import type { FleetSummary, PrintJobRead } from "@/types";

type Machine = Pick<FleetSummary["printers"][number], "printer_id" | "status" | "group">;
type QueuedJob = Pick<PrintJobRead, "id" | "printer_id" | "routing_strategy" | "target_group">;
export type RouteKind = "possible" | "assigned" | "selected" | "printing";
export interface Route {
  source: string;
  target: string;
  kind: RouteKind;
  /** The queue lane the route leaves from. */
  lane: number;
}

const stationOf = (row: Machine) => `printer-${row.printer_id}`;
export const isRunning = (row: Pick<Machine, "status">) =>
  row.status === "printing" || row.status === "paused";

/** The printers that can take a job nobody has assigned yet. */
export function candidates<Row extends Machine>(job: QueuedJob, rows: readonly Row[]): Row[] {
  if (job.printer_id !== null || job.routing_strategy === "manual") return [];
  return rows.filter((row) => !job.target_group || row.group === job.target_group);
}

/**
 * The lines of the map. Every waiting job reaches many printers, so those lines
 * appear only for the station in `selected`.
 */
export function routes(
  rows: readonly Machine[],
  jobs: readonly QueuedJob[],
  selected: string | undefined,
): Route[] {
  const running = rows.filter(isRunning);
  const found: Route[] = [];
  if (running.length > 0) {
    const printing = running.some((row) => row.status === "printing");
    found.push({
      source: "running",
      target: "dispatcher",
      kind: printing ? "printing" : "assigned",
      lane: 0,
    });
    for (const row of running)
      found.push({
        source: "dispatcher",
        target: stationOf(row),
        kind: row.status === "printing" ? "printing" : "assigned",
        lane: 0,
      });
  } else if (jobs.length === 0) {
    found.push({ source: "inlet", target: "dispatcher", kind: "possible", lane: 0 });
    for (const row of rows)
      found.push({ source: "dispatcher", target: stationOf(row), kind: "possible", lane: 0 });
  }
  jobs.forEach((job, index) => {
    const source = `job-${job.id}`;
    const rule = `rule-${job.id}`;
    const lane = index + Number(running.length > 0);
    const chosen = selected === source || selected === rule;
    const assigned = rows.find((row) => row.printer_id === job.printer_id);
    const kind =
      chosen || (assigned !== undefined && selected === stationOf(assigned))
        ? "selected"
        : "assigned";
    found.push({ source, target: rule, kind, lane });
    if (assigned) found.push({ source: rule, target: stationOf(assigned), kind, lane });
    for (const row of candidates(job, rows))
      if (chosen || selected === stationOf(row))
        found.push({ source: rule, target: stationOf(row), kind: "possible", lane });
  });
  return found;
}

/**
 * Where between two columns a lane turns towards its printer. Each lane has its
 * own place for each direction, ordered so that parallel lanes do not cross.
 */
export function turn(lane: number, lanes: number, upwards: boolean) {
  const slot = upwards ? 2 * lane + 1 : 2 * (lanes - 1 - lane);
  return (slot + 1) / (2 * lanes + 1);
}
