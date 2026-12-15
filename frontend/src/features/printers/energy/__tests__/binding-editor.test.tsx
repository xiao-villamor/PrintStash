/** A successful explicit reading is review evidence for one conditional assignment. */
import { fireEvent, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { json, renderApp, type RouteTable } from "@/test-support/render";
import { BindingEditor } from "../binding-editor";
import type { BindingRead, ConnectionRead, ProbeRead } from "@/lib/api/energy";

const connections = "/api/v1/energy/connections";
const bindingPath = "/api/v1/printers/3/energy-binding";
const connection: ConnectionRead = {
  id: 4,
  name: "Workshop",
  version: 3,
  provider: "home_assistant",
  allow_http: false,
  last_success: null,
  health: "connected",
  error_code: null,
};
const binding: BindingRead = {
  id: 7,
  connection_id: 4,
  physical_id: "outlet-a",
  energy_entity: "sensor.plug_energy",
  power_entity: null,
  cadence_s: 30,
  publication_s: 30,
  max_power_w: 3600,
  derived: false,
  started_at: "2026-01-01T10:00:00Z",
  health: "connected",
  last_success: null,
  error_code: null,
};
const probeId = "460277d9-60c7-41de-aa68-e15d6d900b2c";

function probeFixture(options?: {
  expired?: boolean;
  bindable?: boolean;
  shelly?: boolean;
  mqtt?: boolean;
  replacing?: boolean;
}) {
  const close = vi.fn<() => void>();
  const expires = new Date(Date.now() + (options?.expired ? -1 : 300_000)).toISOString();
  const currentConnection: ConnectionRead = options?.shelly
    ? { ...connection, provider: "shelly" }
    : options?.mqtt
      ? { ...connection, provider: "tasmota" }
      : connection;
  const evidence: ProbeRead = {
    probe_id: probeId,
    expires_at: expires,
    health: "connected",
    error_code: null,
    bindable: options?.bindable ?? true,
    sensors: [
      {
        entity_id: "sensor.plug_energy",
        name: "Workshop counter",
        quantity: "energy",
        unit: "Wh",
        value: 0,
        observed_at: "2026-01-01T10:00:00Z",
        verified_time: false,
      },
    ],
  };
  const app = renderApp(
    <BindingEditor
      scope="fixture"
      printer={3}
      initial={options?.replacing ? binding : null}
      close={close}
    />,
    {
      routes: {
        [`GET ${connections}?`]: () => json({ items: [currentConnection], next_cursor: null }),
        [`POST ${connections}/4/probe`]: () =>
          json({ probe_id: probeId, job_id: "synthetic", expires_at: expires }, 202),
        [`GET ${connections}/4/sensors?probe_id=${probeId}`]: () => json(evidence),
        [`PUT ${bindingPath}`]: () => json(binding),
      },
    },
  );
  return { app, user: userEvent.setup() };
}

async function testOutlet(user: ReturnType<typeof userEvent.setup>) {
  await user.selectOptions(screen.getByRole("combobox", { name: "Connection" }), "4");
  fireEvent.change(screen.getByLabelText("Physical outlet ID"), { target: { value: "outlet-b" } });
  fireEvent.change(screen.getByLabelText("Energy sensor"), {
    target: { value: "sensor.plug_energy" },
  });
  await user.click(screen.getByRole("checkbox", { name: /one-way consumption/ }));
  await user.click(screen.getByRole("button", { name: "Test reading" }));
}

describe("outlet binding", () => {
  it("keeps discovery separate from assignments", async () => {
    const { app, user } = probeFixture();
    await screen.findByRole("option", { name: /Workshop/ });
    await user.selectOptions(screen.getByRole("combobox", { name: "Connection" }), "4");
    await user.click(screen.getByRole("button", { name: "Find Home Assistant sensors" }));
    await user.click(await screen.findByRole("button", { name: /Workshop counter/ }));
    expect(screen.getByLabelText("Energy sensor")).toHaveValue("sensor.plug_energy");
    expect(screen.queryByRole("button", { name: "Confirm assignment" })).not.toBeInTheDocument();
    expect(app.requestsWithMethod("POST")[0]?.body).toBe('{"version":3}');
  });

  it("requires a fresh test when evidence has expired", async () => {
    const { app, user } = probeFixture({ expired: true });
    await screen.findByRole("option", { name: /Workshop/ });
    await testOutlet(user);
    expect(await screen.findByText("The test expired. Run a fresh test.")).toBeVisible();
    expect(screen.queryByRole("button", { name: "Confirm assignment" })).not.toBeInTheDocument();
    expect(app.requestsWithMethod("PUT")).toEqual([]);
  });

  it("refuses confirmation for a non-bindable receipt with samples", async () => {
    const { user } = probeFixture({ bindable: false });
    await screen.findByRole("option", { name: /Workshop/ });
    await testOutlet(user);
    expect(
      await screen.findByText("This reading can’t be used to assign an outlet."),
    ).toBeVisible();
    expect(screen.queryByRole("button", { name: "Confirm assignment" })).not.toBeInTheDocument();
  });

  it("tests the exact MQTT topic without sending a command", async () => {
    const { app, user } = probeFixture({ mqtt: true });
    await screen.findByRole("option", { name: /Tasmota MQTT/ });
    await user.selectOptions(screen.getByRole("combobox", { name: "Connection" }), "4");
    fireEvent.change(screen.getByLabelText("Physical outlet ID"), {
      target: { value: "outlet-c" },
    });
    fireEvent.change(screen.getByLabelText("Telemetry topic"), {
      target: { value: "tele/plug_1/SENSOR" },
    });
    await user.click(screen.getByRole("button", { name: "Test reading" }));
    const request = app.requestsWithMethod("POST")[0];
    expect(request?.url).toBe(connections + "/4/probe");
    expect(request?.body).toContain('"topic":"tele/plug_1/SENSOR"');
  });

  it("sends a Shelly output of zero as an explicit channel", async () => {
    const { app, user } = probeFixture({ shelly: true });
    await screen.findByRole("option", { name: /Shelly Gen2/ });
    await user.selectOptions(screen.getByRole("combobox", { name: "Connection" }), "4");
    fireEvent.change(screen.getByLabelText("Physical outlet ID"), {
      target: { value: "outlet-b" },
    });
    await user.type(screen.getByLabelText("Shelly output"), "0");
    await user.click(screen.getByRole("button", { name: "Test reading" }));
    expect(app.requestsWithMethod("POST")[0]?.body).toBe(
      JSON.stringify({
        version: 3,
        physical_id: "outlet-b",
        cadence_s: 30,
        publication_s: 30,
        max_power_w: 3600,
        output: 0,
      }),
    );
  });

  it("offers an immediate replacement only after the ongoing print conflict", async () => {
    const { app, user } = probeFixture({ replacing: true });
    app.route({ [`PUT ${bindingPath}`]: () => json({ detail: "energy_print_in_progress" }, 409) });
    await screen.findByLabelText("Physical outlet ID");
    await user.click(screen.getByRole("button", { name: "Test reading" }));
    await user.click(await screen.findByRole("checkbox", { name: /I verified this reading/ }));
    await user.click(screen.getByRole("button", { name: "Confirm assignment" }));
    const replace = await screen.findByRole("button", { name: "Replace during print" });
    expect(app.requestsWithMethod("PUT").map(({ body }) => JSON.parse(body))).toEqual([
      { probe_id: probeId, previous_id: 7, immediate: false },
    ]);
    await user.click(replace);
    expect(JSON.parse(app.requestsWithMethod("PUT")[1]?.body ?? "{}")).toEqual({
      probe_id: probeId,
      previous_id: 7,
      immediate: true,
    });
  });
});

describe("binding form", () => {
  function editor(routes: RouteTable = {}) {
    const app = renderApp(
      <BindingEditor scope="fixture" printer={3} initial={null} close={vi.fn<() => void>()} />,
      {
        routes: {
          [`GET ${connections}?`]: () => json({ items: [connection], next_cursor: null }),
          ...routes,
        },
      },
    );
    return { app, user: userEvent.setup() };
  }

  async function choose(user: ReturnType<typeof userEvent.setup>) {
    await screen.findByRole("option", { name: /Workshop/ });
    await user.selectOptions(screen.getByRole("combobox", { name: "Connection" }), "4");
    fireEvent.change(screen.getByLabelText("Physical outlet ID"), {
      target: { value: "outlet-b" },
    });
  }

  it("retries connections that could not be read", async () => {
    const { app, user } = editor({ [`GET ${connections}?`]: () => json({}, 500) });
    const retry = await screen.findByRole("button", { name: "Retry" });
    app.route({
      [`GET ${connections}?`]: () => json({ items: [connection], next_cursor: null }),
    });
    await user.click(retry);
    expect(await screen.findByRole("option", { name: /Workshop/ })).toBeVisible();
  });

  it("points to Settings when every connection is paused", async () => {
    editor({
      [`GET ${connections}?`]: () =>
        json({ items: [{ ...connection, health: "paused" }], next_cursor: null }),
    });
    expect(
      await screen.findByText("Add or resume a connection in Settings, then return here."),
    ).toBeVisible();
  });

  it("reads the next page of connections on request", async () => {
    const { user } = editor({
      [`GET ${connections}?`]: (url) =>
        new URL(url, "http://localhost").searchParams.get("cursor") === "4"
          ? json({ items: [{ ...connection, id: 5, name: "Garage" }], next_cursor: null })
          : json({ items: [connection], next_cursor: 4 }),
    });
    await user.click(await screen.findByRole("button", { name: "Load more connections" }));
    expect(await screen.findByRole("option", { name: /Garage/ })).toBeVisible();
  });

  it("asks for a sensor before testing a Home Assistant outlet", async () => {
    const { app, user } = editor();
    await choose(user);
    await user.click(screen.getByRole("button", { name: "Test reading" }));
    expect(screen.getByRole("alert")).toHaveTextContent(
      "Select an energy sensor, a power sensor, or two distinct sensors.",
    );
    expect(app.requestsWithMethod("POST")).toEqual([]);
  });

  it("refuses one sensor named as both energy and power", async () => {
    const { app, user } = editor();
    await choose(user);
    fireEvent.change(screen.getByLabelText("Energy sensor"), { target: { value: "sensor.plug" } });
    fireEvent.change(screen.getByLabelText("Power sensor"), { target: { value: "sensor.plug" } });
    await user.click(screen.getByRole("button", { name: "Test reading" }));
    expect(screen.getByRole("alert")).toBeVisible();
    expect(app.requestsWithMethod("POST")).toEqual([]);
  });

  it("tests a power sensor alone", async () => {
    const { app, user } = editor({
      [`POST ${connections}/4/probe`]: () => json({ detail: "energy_unreachable" }, 502),
    });
    await choose(user);
    fireEvent.change(screen.getByLabelText("Power sensor"), {
      target: { value: "sensor.plug_power" },
    });
    await user.click(screen.getByRole("button", { name: "Test reading" }));
    expect(await screen.findByRole("alert")).toBeVisible();
    const body = JSON.parse(app.requestsWithMethod("POST")[0].body);
    expect(body).toMatchObject({ physical_id: "outlet-b", power_entity: "sensor.plug_power" });
    expect(body).not.toHaveProperty("energy_entity");
  });

  it("reports a sensor search that failed", async () => {
    const { user } = editor({
      [`POST ${connections}/4/probe`]: () => json({ detail: "energy_unreachable" }, 502),
    });
    await choose(user);
    await user.click(screen.getByRole("button", { name: "Find Home Assistant sensors" }));
    expect(await screen.findByRole("alert")).toBeVisible();
  });
});
