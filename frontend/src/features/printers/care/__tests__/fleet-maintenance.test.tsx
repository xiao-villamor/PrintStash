/**
 * The maintenance page of the whole fleet.
 *
 * It answers one question first: which printer needs care now. So the order of the rows
 * and the hours left are asserted from print hours, and a kind of care that nobody has
 * recorded must read as unknown rather than as due or as fine.
 */
import "@testing-library/jest-dom/vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { FleetMaintenance } from "@/features/printers/care";
import { setEventSocketFactory } from "@/lib/events";
import {
  aFleetCare,
  aMaintenanceLog,
  aMaintenanceWindow,
  aPrinter,
  printerCares,
} from "@/test-support/factories";
import { json, memberSession, renderApp, type RenderAppOptions } from "@/test-support/render";
import type { PrinterRead } from "@/types";

const CARE = "GET /api/v1/fleet/maintenance";
const SERVICES = "GET /api/v1/fleet/maintenance/services";
const NOW = "2026-12-29T12:00:00";

const VORON = aPrinter({ id: 1, name: "Voron" });
const PRUSA = aPrinter({ id: 2, name: "Prusa" });

beforeEach(() => {
  setEventSocketFactory(async () => ({
    onopen: null,
    onclose: null,
    onmessage: null,
    send: () => {},
    close: () => {},
  }));
  vi.useFakeTimers({ toFake: ["Date"], now: new Date(NOW) });
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

function renderFleet(
  printers: PrinterRead[] = [VORON, PRUSA],
  { routes, ...options }: RenderAppOptions = {},
  onPrintersChanged: () => void = () => {},
) {
  return renderApp(<FleetMaintenance printers={printers} onPrintersChanged={onPrintersChanged} />, {
    ...options,
    routes: { [CARE]: json(aFleetCare()), [SERVICES]: json({ items: [], total: 0 }), ...routes },
  });
}

const table = () => screen.findByRole("region", { name: "What each printer needs" });

async function row(name: string) {
  const heading = await within(await table()).findByRole("heading", { name });
  const item = heading.closest("li");
  if (!item) throw new Error(`No row for ${name}`);
  return within(item);
}

function sent(app: ReturnType<typeof renderFleet>, method: string) {
  const request = app.requests().find((call) => call.method === method);
  return { url: request?.url, body: JSON.parse(request?.body ?? "null") };
}

describe("what each printer needs", () => {
  it("asks for a printer when there is none", () => {
    renderFleet([]);

    expect(screen.getByText("No printers to maintain")).toBeVisible();
    expect(
      screen.getByText("Service hours and tasks appear once you add a printer."),
    ).toBeVisible();
  });

  it("puts the printer with the most pressing care first", async () => {
    renderFleet([aPrinter({ id: 3, name: "Unrecorded" }), VORON, PRUSA], {
      routes: {
        [CARE]: json(
          aFleetCare({
            printers: [
              printerCares(1, { belts: 100 }),
              printerCares(2, { lubrication: 40, nozzle: 360 }),
              printerCares(3, {}),
            ],
          }),
        ),
      },
    });

    const names = within(await table()).getAllByRole("heading", { level: 3 });

    expect(names.map((name) => name.textContent)).toEqual(["Prusa", "Voron", "Unrecorded"]);
  });

  it.each([
    { since: 0, text: "in 300 h" },
    { since: 299.5, text: "in 1 h" },
    { since: 300, text: "Due now" },
    { since: 300.9, text: "Due now" },
    { since: 420, text: "120 h overdue" },
  ])("reads $since print hours of a 300 hour interval as $text", async ({ since, text }) => {
    renderFleet([VORON], {
      routes: { [CARE]: json(aFleetCare({ printers: [printerCares(1, { nozzle: since })] })) },
    });

    expect((await row("Voron")).getByText(text)).toBeVisible();
  });

  it("claims nothing about care nobody recorded", async () => {
    renderFleet([VORON], {
      routes: { [CARE]: json(aFleetCare({ printers: [printerCares(1, { belts: 10 })] })) },
    });

    expect((await row("Voron")).getAllByText("No record yet")).toHaveLength(2);
  });

  it("names the hold of a printer that takes no work", async () => {
    renderFleet([
      aPrinter({
        id: 1,
        name: "Voron",
        capabilities: { ...VORON.capabilities, can_start: false },
        start_block: "bambu_model_unknown",
      }),
    ]);

    const voron = await row("Voron");
    expect(voron.getByText(/does not recognize this Bambu Lab model/)).toBeVisible();
    expect(voron.queryByText("Read-only")).toBeNull();
  });

  it("shows one printer when it is chosen", async () => {
    const app = renderFleet([VORON, PRUSA], {
      routes: {
        [CARE]: json(
          aFleetCare({
            planned: [
              aMaintenanceWindow({ id: 1, printer_id: 1, reason: "Voron belts" }),
              aMaintenanceWindow({ id: 2, printer_id: 2, reason: "Prusa nozzle" }),
            ],
          }),
        ),
      },
    });
    await row("Voron");

    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Printer" }), "Prusa");

    expect(within(await table()).queryByRole("heading", { name: "Voron" })).toBeNull();
    expect(screen.getByRole("heading", { name: "Prusa nozzle" })).toBeVisible();
    expect(screen.queryByRole("heading", { name: "Voron belts" })).toBeNull();
    await waitFor(() =>
      expect(app.requests().some(({ url }) => url.includes("printer_id=2"))).toBe(true),
    );
  });

  it("reads again after a failure", async () => {
    let reads = 0;
    renderFleet([VORON], {
      routes: { [CARE]: () => (++reads === 1 ? json({}, 503) : json(aFleetCare())) },
    });

    await userEvent.click(await screen.findByRole("button", { name: /retry|try again/i }));

    expect(await row("Voron")).toBeDefined();
  });
});

describe("routing", () => {
  it("drains a printer from its menu", async () => {
    const changed = vi.fn<() => void>();
    const app = renderFleet(
      [VORON],
      { routes: { "PATCH /api/v1/fleet/printers/1/routing": json(VORON) } },
      changed,
    );

    await userEvent.click((await row("Voron")).getByRole("button", { name: /^More actions for/ }));
    expect(screen.getByRole("menuitem", { name: "Set default" })).toBeEnabled();
    await userEvent.click(screen.getByRole("menuitem", { name: "Stop new jobs" }));

    await waitFor(() => expect(changed).toHaveBeenCalledOnce());
    expect(sent(app, "PATCH").body).toEqual({
      drain_mode: true,
      drain_reason: "Manual soft drain",
    });
  });
});

describe("log service", () => {
  it("ticks what is due on the chosen printer", async () => {
    const app = renderFleet([VORON, PRUSA], {
      routes: {
        [CARE]: json(
          aFleetCare({ printers: [printerCares(1, { lubrication: 600, belts: 20, nozzle: 300 })] }),
        ),
        "POST /api/v1/fleet/printers/1/services": json([aMaintenanceLog()], 201),
      },
    });

    await userEvent.click(await screen.findByRole("button", { name: "Log service on Voron" }));
    const dialog = within(screen.getByRole("dialog", { name: "Log service" }));
    expect(dialog.getByRole("combobox", { name: "Printer" })).toHaveValue("1");
    expect(dialog.getByRole("checkbox", { name: "Belts" })).not.toBeChecked();
    await userEvent.click(dialog.getByRole("button", { name: "Save" }));

    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(sent(app, "POST").body).toEqual({ done: ["lubrication", "nozzle"], note: null });
  });

  it("records other work on an earlier day with its note", async () => {
    const app = renderFleet([VORON, PRUSA], {
      routes: { "POST /api/v1/fleet/printers/2/services": json([aMaintenanceLog()], 201) },
    });

    await userEvent.click(await screen.findByRole("button", { name: "Log service" }));
    const dialog = within(screen.getByRole("dialog", { name: "Log service" }));
    const save = dialog.getByRole("button", { name: "Save" });
    await userEvent.type(dialog.getByLabelText(/Something else/), " Part fan ");
    expect(save).toBeDisabled();
    await userEvent.selectOptions(dialog.getByRole("combobox", { name: "Printer" }), "Prusa");
    await userEvent.type(dialog.getByLabelText(/Service notes/), "Noisy bearing");
    await userEvent.clear(dialog.getByLabelText("Date"));
    await userEvent.type(dialog.getByLabelText("Date"), "2026-12-30");
    expect(save).toBeDisabled();
    await userEvent.clear(dialog.getByLabelText("Date"));
    await userEvent.type(dialog.getByLabelText("Date"), "2026-12-01");
    await userEvent.click(save);

    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(sent(app, "POST")).toEqual({
      url: "/api/v1/fleet/printers/2/services",
      body: {
        done: ["Part fan"],
        note: "Noisy bearing",
        performed_at: new Date("2026-12-01T00:00").toISOString(),
      },
    });
  });

  it("keeps the draft when the save is refused", async () => {
    renderFleet([VORON], {
      routes: { "POST /api/v1/fleet/printers/1/services": json({ detail: "forbidden" }, 403) },
    });
    await userEvent.click(await screen.findByRole("button", { name: "Log service" }));
    await userEvent.click(screen.getByRole("checkbox", { name: "Nozzle" }));
    await userEvent.type(screen.getByLabelText(/Service notes/), "Brass 0.4");

    await userEvent.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => expect(screen.getByRole("button", { name: "Save" })).toBeEnabled());
    expect(screen.getByLabelText(/Service notes/)).toHaveValue("Brass 0.4");
  });
});

describe("plan maintenance", () => {
  it("plans only a time that ends after it starts", async () => {
    const app = renderFleet([VORON], {
      routes: {
        "POST /api/v1/fleet/printers/1/maintenance-windows": json(aMaintenanceWindow(), 201),
      },
    });
    await userEvent.click(await screen.findByRole("button", { name: "Plan maintenance" }));
    const dialog = within(screen.getByRole("dialog", { name: "Plan maintenance" }));
    await userEvent.type(dialog.getByLabelText(/What needs doing/), "Nozzle swap");
    await userEvent.type(dialog.getByLabelText("Starts"), "2026-12-30T11:00");
    await userEvent.type(dialog.getByLabelText("Ends"), "2026-12-30T09:00");
    expect(dialog.getByText("The maintenance end must be after its start.")).toBeVisible();
    expect(dialog.getByRole("button", { name: "Plan" })).toBeDisabled();

    await userEvent.clear(dialog.getByLabelText("Ends"));
    await userEvent.type(dialog.getByLabelText(/^Ends/), "2026-12-30T13:00");
    await userEvent.click(dialog.getByRole("button", { name: "Plan" }));

    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(sent(app, "POST").body).toEqual({
      starts_at: new Date("2026-12-30T11:00").toISOString(),
      ends_at: new Date("2026-12-30T13:00").toISOString(),
      reason: "Nozzle swap",
    });
  });

  it.each([
    { starts: "2026-12-29T09:00", ends: "2026-12-29T15:00", text: /Now, until 3:00\sPM/ },
    { starts: "2026-12-29T09:00", ends: "2026-12-31T15:00", text: /Now, until Dec 31, 3:00\sPM/ },
    { starts: "2026-12-29T14:00", ends: "2026-12-29T16:00", text: /Today, 2:00\s–\s4:00\sPM/ },
    { starts: "2026-12-30T14:00", ends: "2026-12-30T16:00", text: /Tomorrow, 2:00\s–\s4:00\sPM/ },
    { starts: "2027-01-04T14:00", ends: "2027-01-04T16:00", text: /Mon, Jan 4, 2:00\s–\s4:00\sPM/ },
    { starts: "2027-01-04T14:00", ends: "2027-01-05T16:00", text: /Jan 4,.*2:00\sPM\s–\sJan 5/ },
  ])("tells a planned time from $starts to $ends", async ({ starts, ends, text }) => {
    renderFleet([VORON], {
      routes: {
        [CARE]: json(
          aFleetCare({
            planned: [
              aMaintenanceWindow({
                starts_at: new Date(starts).toISOString(),
                ends_at: new Date(ends).toISOString(),
              }),
            ],
          }),
        ),
      },
    });

    const planned = await screen.findByRole("region", { name: "Planned" });

    expect(within(planned).getByText(text)).toBeVisible();
  });

  it("removes a planned time once it is confirmed", async () => {
    let reads = 0;
    const app = renderFleet([VORON], {
      routes: {
        [CARE]: () => json(aFleetCare({ planned: ++reads === 1 ? [aMaintenanceWindow()] : [] })),
        "DELETE /api/v1/fleet/printers/1/maintenance-windows/1": json(null, 204),
      },
    });
    await userEvent.click(await screen.findByRole("button", { name: "Delete maintenance window" }));
    await userEvent.click(screen.getByRole("menuitem", { name: "Delete" }));
    expect(app.requests().some(({ method }) => method === "DELETE")).toBe(false);

    await userEvent.click(
      within(screen.getByRole("dialog")).getByRole("button", { name: "Delete" }),
    );

    expect(await screen.findByText("Nothing planned.")).toBeVisible();
  });
});

describe("what was done", () => {
  it("joins the records of one visit", async () => {
    const visit = { performed_at: "2026-12-03T10:00:00Z", note: "Routine" };
    renderFleet([VORON, PRUSA], {
      routes: {
        [SERVICES]: json({
          total: 4,
          items: [
            aMaintenanceLog({ id: 4, category: "Lubrication", ...visit }),
            aMaintenanceLog({ id: 3, category: "belts", ...visit }),
            aMaintenanceLog({ id: 2, category: "nozzle", printer_id: 2, ...visit }),
            aMaintenanceLog({ id: 1, category: "Part fan", performed_at: "2025-06-02T10:00:00Z" }),
          ],
        }),
      },
    });
    const done = within(await screen.findByRole("region", { name: "Done" }));

    expect(await done.findByText("Lubrication, Belts")).toBeVisible();
    expect(done.getAllByRole("listitem")).toHaveLength(3);
    expect(done.getAllByText("Routine")).toHaveLength(2);
    expect(done.getByText("Jun 2, 2025")).toBeVisible();
  });

  it("opens every record page by page", async () => {
    const page = (from: number, count: number) =>
      Array.from({ length: count }, (_, index) =>
        aMaintenanceLog({ id: from + index, note: `Entry ${from + index}` }),
      );
    const app = renderFleet([VORON], {
      routes: {
        [SERVICES]: (url) =>
          json({
            total: 52,
            items: url.includes("offset=50") ? page(51, 2) : page(1, 50),
          }),
      },
    });

    await userEvent.click(await screen.findByRole("button", { name: "See all 52" }));
    const dialog = within(screen.getByRole("dialog", { name: "Service history" }));
    await userEvent.click(dialog.getByRole("button", { name: "Load more" }));

    expect(await dialog.findByText("Entry 52")).toBeVisible();
    expect(dialog.queryByRole("button", { name: "Load more" })).toBeNull();
    expect(app.requests().filter(({ url }) => url.includes("/services"))).toHaveLength(2);
  });

  it("says when nothing was recorded", async () => {
    renderFleet();

    expect(await screen.findByText("Nothing recorded yet.")).toBeVisible();
    expect(screen.queryByRole("button", { name: /See all/ })).toBeNull();
  });

  it("keeps the care beside a history that failed", async () => {
    renderFleet([VORON], { routes: { [SERVICES]: json({}, 503) } });

    expect(await screen.findByRole("alert")).toBeVisible();
    expect(await row("Voron")).toBeDefined();
  });
});

describe("intervals", () => {
  it("saves whole hours from 1 up", async () => {
    const app = renderFleet([VORON], {
      routes: { "PATCH /api/v1/fleet/maintenance/intervals": json([]) },
    });
    await userEvent.click(await screen.findByRole("button", { name: "Edit intervals" }));
    const dialog = within(screen.getByRole("dialog", { name: "Edit intervals" }));
    const nozzle = dialog.getByLabelText("Nozzle");
    await userEvent.clear(nozzle);
    await userEvent.type(nozzle, "0");
    expect(dialog.getByRole("button", { name: "Save" })).toBeDisabled();
    expect(dialog.getByText("Enter a whole number of hours, 1 or more.")).toBeVisible();

    await userEvent.clear(nozzle);
    await userEvent.type(nozzle, "250");
    await userEvent.click(dialog.getByRole("button", { name: "Save" }));

    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(sent(app, "PATCH").body).toEqual({
      print_hours: { lubrication: 500, belts: 800, nozzle: 250 },
    });
  });

  it("belongs to an administrator", async () => {
    renderFleet([VORON], { auth: memberSession() });
    await table();

    expect(screen.queryByRole("button", { name: "Edit intervals" })).toBeNull();
  });
});
