/** The Printers widget puts busy printers first and says what each one does next. */
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { startTime } from "@/features/printers/start-schedule";
import { PrintersWidget } from "@/features/workshop-home/widgets/printers";
import type { FleetSummary } from "@/types";
import { adminSession, json, renderApp } from "@/test-support/render";

const SUMMARY = "GET /api/v1/fleet/summary";
type Row = FleetSummary["printers"][number];
type Slot = NonNullable<Row["loaded_material_slots"]>[number];

function printer(id: number, over: Partial<Row> = {}): Row {
  return {
    printer_id: id,
    name: `Printer ${id}`,
    status: "ready",
    progress: null,
    remaining_minutes: null,
    group: null,
    loaded_slots: [],
    loaded_material_slots: [],
    nozzle_diameter_mm: 0.4,
    current_job_id: null,
    current_job_name: null,
    current_priority: null,
    next_job_id: null,
    next_job_name: null,
    next_priority: null,
    drain_mode: false,
    maintenance: false,
    pending_operator_release: false,
    failure_suspected: false,
    ...over,
  };
}
const slot = (index: number, over: Partial<Slot> = {}): Slot => ({
  slot_key: `slot-${index}`,
  label: `Slot ${index}`,
  material_type: "PLA",
  color_hex: "#FF0000",
  spool_name: null,
  material_brand: null,
  remain_percent: null,
  spool_id: null,
  spool_filament_id: null,
  ...over,
});
function fleet(printers: Row[]): FleetSummary {
  return {
    total_printers: printers.length,
    queued_jobs: 2,
    active_jobs: 1,
    draining_printers: 0,
    maintenance_printers: 0,
    attention_jobs: 0,
    printers,
  };
}
const show = (printers: Row[]) =>
  renderApp(<PrintersWidget />, {
    auth: adminSession({ verified: true }),
    routes: { [SUMMARY]: json(fleet(printers)) },
  });
const row = (name: RegExp) => screen.findByRole("row", { name });

describe("PrintersWidget", () => {
  it("orders printers by what they are doing, then by name", async () => {
    show([
      printer(1, { status: "offline" }),
      printer(2, { name: "Zeta" }),
      printer(3, { name: "Alfa" }),
      printer(4, { status: "a-status-from-a-newer-server" }),
      printer(5, { status: "printing" }),
    ]);

    await row(/^Alfa/);
    expect(screen.getAllByRole("rowheader").map((header) => header.textContent)).toEqual([
      "Printer 5",
      "Alfa",
      "Zeta",
      "Printer 4",
      "Printer 1",
    ]);
    expect(screen.getByText("1 printing · 2 queued")).toBeVisible();
  });

  it("shows the progress of each running job", async () => {
    show([
      printer(1, {
        status: "printing",
        group: "Workshop",
        current_job_name: "Bracket",
        progress: 0.4,
        remaining_minutes: 90,
      }),
      printer(2, { status: "printing", current_job_name: "Clip", progress: 0.1 }),
    ]);

    const timed = await row(/^Printer 1/);
    expect(within(timed).getByRole("progressbar", { name: "Printer 1" })).toHaveAttribute(
      "aria-valuenow",
      "40",
    );
    expect(timed).toHaveTextContent(/Workshop.*Bracket.*40%.*1h 30m left/);
    expect(await row(/^Printer 2/)).not.toHaveTextContent(/left/);
  });

  it("names the job an idle printer takes next", async () => {
    show([printer(1, { next_job_name: "Gear" }), printer(2)]);

    expect(await row(/^Printer 1/)).toHaveTextContent("Next: Gear");
    expect(await row(/^Printer 2/)).toHaveTextContent("No job");
  });

  it("says when a scheduled next job starts", async () => {
    const start = new Date(Date.now() + 2 * 86_400_000);
    show([printer(1, { next_job_name: "Gear", next_start_at: start.toISOString() })]);

    expect(await row(/^Printer 1/)).toHaveTextContent(`Next: GearStarts ${startTime(start)}`);
  });

  it("keeps every loaded filament readable when the slots share little room", async () => {
    show([
      printer(1, { loaded_material_slots: [slot(1, { material_type: null })] }),
      printer(2, {
        loaded_material_slots: [slot(1), slot(2, { spool_name: "Galaxy" }), slot(3)],
      }),
      printer(3),
    ]);

    expect(within(await row(/^Printer 1/)).getByRole("listitem")).toHaveTextContent("Slot 1");
    const loaded = within(await row(/^Printer 2/)).getAllByRole("listitem");
    expect(loaded.map((item) => item.textContent)).toEqual([
      expect.stringMatching(/^Slot 1 · PLA/),
      expect.stringMatching(/^Galaxy · PLA/),
      expect.stringMatching(/^Slot 3 · PLA/),
    ]);
    expect(await row(/^Printer 3/)).toHaveTextContent("Not reported");
  });

  it("reads the fleet again after a failure", async () => {
    const app = renderApp(<PrintersWidget />, {
      auth: adminSession({ verified: true }),
      routes: { [SUMMARY]: json({ detail: "unavailable" }, 500) },
    });
    expect(await screen.findByText("Printer status is unavailable.")).toBeVisible();

    app.route({ [SUMMARY]: json(fleet([printer(1)])) });
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));

    expect(await row(/^Printer 1/)).toBeVisible();
  });
});
