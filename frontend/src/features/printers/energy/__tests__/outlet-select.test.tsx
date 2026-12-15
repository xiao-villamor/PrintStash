/**
 * The connection editor lists the outlets, tests the one picked and assigns
 * it only when the printer's settings are saved.
 */
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import {
  adminSession,
  json,
  memberSession,
  renderApp,
  type RouteTable,
} from "@/test-support/render";
import { queryKeys } from "@/lib/query-client";
import { PrinterOutletSettings, type OutletChange } from "../outlet-select";
import type { BindingRead, ConnectionRead, ProbeRead } from "@/lib/api/energy";

const bindingPath = "/api/v1/printers/3/energy-binding";
const connectionsPath = "/api/v1/energy/connections?limit=50";
const probeId = "460277d9-60c7-41de-aa68-e15d6d900b2c";

function connection(
  id: number,
  name: string,
  provider: ConnectionRead["provider"],
): ConnectionRead {
  return {
    id,
    name,
    version: 2,
    provider,
    allow_http: true,
    last_success: null,
    health: "connected",
    error_code: null,
  };
}

const connections = [
  connection(4, "Voron plug", "shelly"),
  connection(5, "Spare plug", "shelly"),
  connection(6, "Workshop", "home_assistant"),
];
const binding: BindingRead = {
  id: 7,
  connection_id: 4,
  physical_id: "shelly-voron",
  energy_entity: null,
  power_entity: "switch:0",
  cadence_s: 30,
  publication_s: 30,
  max_power_w: 3600,
  derived: true,
  started_at: "2026-12-01T10:00:00Z",
  health: "connected",
  last_success: null,
  error_code: null,
};

function reading(bindable = true): ProbeRead {
  return {
    probe_id: probeId,
    expires_at: new Date(Date.now() + 300_000).toISOString(),
    health: "connected",
    error_code: null,
    bindable,
    sensors: [
      {
        entity_id: "switch:0",
        name: null,
        quantity: "power",
        value: 9000,
        unit: "W",
        observed_at: "2026-12-14T10:00:00Z",
        verified_time: true,
      },
    ],
  };
}

function renderOutlet(
  options: { current?: BindingRead | null; probe?: ProbeRead; routes?: RouteTable } = {},
) {
  let commit: OutletChange = null;
  const onChange = vi.fn<(next: OutletChange) => void>((next) => {
    commit = next;
  });
  const app = renderApp(<PrinterOutletSettings printerId={3} onChange={onChange} />, {
    auth: adminSession(),
    routes: {
      [`GET ${bindingPath}`]: () => json(options.current === undefined ? binding : options.current),
      [`GET ${connectionsPath}`]: () => json({ items: connections, next_cursor: null }),
      ["POST /api/v1/energy/connections/5/probe"]: () =>
        json(
          {
            job_id: "probe",
            probe_id: probeId,
            expires_at: new Date(Date.now() + 300_000).toISOString(),
          },
          202,
        ),
      [`GET /api/v1/energy/connections/5/sensors?probe_id=${probeId}`]: () =>
        json(options.probe ?? reading()),
      [`PUT ${bindingPath}`]: () => json({ ...binding, id: 8, connection_id: 5 }),
      [`DELETE ${bindingPath}?`]: () => new Response(null, { status: 204 }),
      ...options.routes,
    },
  });
  return { app, onChange, commit: () => (commit === "blocked" ? null : commit?.commit) };
}

async function outletField() {
  const field = await screen.findByRole("combobox", { name: "Outlet" });
  await waitFor(() => expect(field).toBeEnabled());
  return field;
}

describe("outlet in the connection editor", () => {
  it("lists the outlets with the current one selected", async () => {
    renderOutlet();
    const field = await outletField();

    await waitFor(() => expect(field).toHaveValue("4"));
    expect(
      within(field)
        .getAllByRole("option")
        .map((option) => option.textContent),
    ).toEqual([
      "No outlet",
      "Voron plug · Shelly Gen2 (experimental)",
      "Spare plug · Shelly Gen2 (experimental)",
      "Workshop · Home Assistant…",
    ]);
    expect(screen.getByText("Estimated energy source")).toBeVisible();
  });

  it("assigns a picked outlet only once its reading is saved", async () => {
    const user = userEvent.setup();
    const { app, commit } = renderOutlet();
    app.client.setQueryData(queryKeys.fleetSummary, { printers: [] });

    await user.selectOptions(await outletField(), "5");

    expect(await screen.findByText("Reads 9.0 W now. Assigned when you save.")).toBeVisible();
    expect(app.requestsWithMethod("POST")).toEqual([
      expect.objectContaining({
        url: "/api/v1/energy/connections/5/probe",
        body: JSON.stringify({
          version: 2,
          physical_id: "shelly-5-0",
          output: 0,
          cadence_s: 30,
          publication_s: 30,
          max_power_w: 3600,
        }),
      }),
    ]);
    expect(app.requestsWithMethod("PUT")).toEqual([]);

    await act(() => commit()!());

    expect(app.requestsWithMethod("PUT")).toEqual([
      {
        method: "PUT",
        url: bindingPath,
        body: JSON.stringify({ probe_id: probeId, previous_id: 7, immediate: false }),
      },
    ]);
    expect(app.client.getQueryState(queryKeys.fleetSummary)?.isInvalidated).toBe(true);
  });

  it("saves only the latest outlet when the first probe arrives last", async () => {
    const user = userEvent.setup();
    const { app, commit } = renderOutlet({ current: null });
    const first = Promise.withResolvers<Response>();
    const oldId = "460277d9-60c7-41de-aa68-e15d6d900b2d";
    app.route({
      "POST /api/v1/energy/connections/4/probe": () => first.promise,
      [`GET /api/v1/energy/connections/4/sensors?probe_id=${oldId}`]: () =>
        json({ ...reading(), probe_id: oldId }),
    });
    const field = await outletField();
    await user.selectOptions(field, "4");
    await screen.findByText("Checking the meter…");
    await user.selectOptions(field, "5");
    await screen.findByText("Reads 9.0 W now. Assigned when you save.");

    await act(async () => {
      first.resolve(
        json({ job_id: "first", probe_id: oldId, expires_at: reading().expires_at }, 202),
      );
      await first.promise;
    });
    expect(field).toHaveValue("5");
    await act(() => commit()!());
    expect(app.requestsWithMethod("PUT")).toEqual([
      expect.objectContaining({
        body: JSON.stringify({ probe_id: probeId, previous_id: null, immediate: false }),
      }),
    ]);
  });

  it("removes the outlet when saved after choosing none", async () => {
    const user = userEvent.setup();
    const { app, commit } = renderOutlet();

    await user.selectOptions(await outletField(), "");

    expect(screen.getByText("The outlet is removed when you save.")).toBeVisible();
    expect(app.requestsWithMethod("DELETE")).toEqual([]);
    await act(() => commit()!());
    expect(app.requestsWithMethod("DELETE")).toEqual([
      { method: "DELETE", url: `${bindingPath}?previous_id=7`, body: "" },
    ]);
  });

  it("refuses to save an outlet whose reading cannot be used", async () => {
    const user = userEvent.setup();
    const { app, commit } = renderOutlet({ probe: reading(false) });

    await user.selectOptions(await outletField(), "5");

    expect(
      await screen.findByText("This reading can’t be used to assign an outlet."),
    ).toBeVisible();
    expect(commit()).toBeNull();
    expect(app.requestsWithMethod("PUT")).toEqual([]);
  });

  it("rejects a reading that becomes unusable at save time", async () => {
    const user = userEvent.setup();
    const { app, commit } = renderOutlet();
    await user.selectOptions(await outletField(), "5");
    await screen.findByText("Reads 9.0 W now. Assigned when you save.");
    app.route({
      [`GET /api/v1/energy/connections/5/sensors?probe_id=${probeId}`]: () => json(reading(false)),
    });

    await expect(commit()!()).rejects.toThrow("This reading can’t be used to assign an outlet.");
    expect(app.requestsWithMethod("PUT")).toEqual([]);
  });

  it("ignores a late probe after reverting to the original outlet", async () => {
    const user = userEvent.setup();
    const { app, onChange } = renderOutlet();
    const pending = Promise.withResolvers<Response>();
    app.route({ "POST /api/v1/energy/connections/5/probe": () => pending.promise });
    const field = await outletField();
    await user.selectOptions(field, "5");
    await screen.findByText("Checking the meter…");
    expect(onChange).toHaveBeenLastCalledWith("blocked");
    await user.selectOptions(field, "4");
    await act(async () => {
      pending.resolve(
        json({ job_id: "probe", probe_id: probeId, expires_at: reading().expires_at }, 202),
      );
      await pending.promise;
    });

    expect(field).toHaveValue("4");
    expect(onChange).toHaveBeenLastCalledWith(null);
    expect(screen.getByText("Estimated energy source")).toBeVisible();
  });

  it("keeps nothing to save once the original outlet is picked again", async () => {
    const user = userEvent.setup();
    const { onChange } = renderOutlet();
    const field = await outletField();

    await user.selectOptions(field, "");
    await user.selectOptions(field, "4");

    expect(onChange).toHaveBeenLastCalledWith(null);
  });

  it("opens the assignment dialog for a connection that needs its sensors chosen", async () => {
    const user = userEvent.setup();
    const { app } = renderOutlet();
    const field = await outletField();

    await user.selectOptions(field, "6");

    const dialog = await screen.findByRole("dialog", { name: "Change or test outlet" });
    expect(within(dialog).getByRole("combobox", { name: "Connection" })).toHaveValue("6");
    expect(field).toHaveValue("4");
    expect(app.requestsWithMethod("POST")).toEqual([]);
  });

  it("offers to pick an outlet when the printer has none", async () => {
    renderOutlet({ current: null });
    const field = await outletField();

    expect(field).toHaveValue("");
    expect(screen.getByText("An outlet's reading is tested before it is assigned.")).toBeVisible();
  });

  it("shows nothing to somebody who may not assign outlets", () => {
    const app = renderApp(
      <PrinterOutletSettings printerId={3} onChange={vi.fn<(commit: OutletChange) => void>()} />,
      {
        auth: memberSession(),
      },
    );

    expect(screen.queryByRole("combobox", { name: "Outlet" })).not.toBeInTheDocument();
    expect(app.requests()).toEqual([]);
  });
});

describe("outlet states", () => {
  it("retries an outlet that could not be read", async () => {
    const user = userEvent.setup();
    const { app } = renderOutlet({ routes: { [`GET ${bindingPath}`]: () => json({}, 500) } });
    const retry = await screen.findByRole("button", { name: "Retry" });
    app.route({ [`GET ${bindingPath}`]: () => json(binding) });
    await user.click(retry);
    await waitFor(() => expect(screen.getByRole("combobox", { name: "Outlet" })).toHaveValue("4"));
  });

  it("reports a test that could not start", async () => {
    const user = userEvent.setup();
    renderOutlet({
      routes: {
        ["POST /api/v1/energy/connections/5/probe"]: () =>
          json({ detail: "energy_unreachable" }, 502),
      },
    });
    await user.selectOptions(await outletField(), "5");
    expect(await screen.findByRole("alert")).toBeVisible();
  });

  it("names a measured counter as the energy source", async () => {
    renderOutlet({
      current: { ...binding, energy_entity: "sensor.plug_energy", derived: false },
    });
    await outletField();
    expect(await screen.findByText("Metered counter")).toBeVisible();
  });

  it("keeps an outlet whose connection is no longer listed", async () => {
    renderOutlet({ current: { ...binding, connection_id: 9, physical_id: "retired-plug" } });
    const field = await outletField();
    await waitFor(() => expect(field).toHaveValue("9"));
    expect(within(field).getByRole("option", { name: "retired-plug" })).toBeVisible();
  });

  it("explains a save the server refused", async () => {
    const user = userEvent.setup();
    const { commit } = renderOutlet({
      routes: { [`PUT ${bindingPath}`]: () => json({ detail: "energy_unreachable" }, 502) },
    });
    await user.selectOptions(await outletField(), "5");
    await screen.findByText("Reads 9.0 W now. Assigned when you save.");
    await expect(commit()!()).rejects.toThrow(Error);
  });
});
