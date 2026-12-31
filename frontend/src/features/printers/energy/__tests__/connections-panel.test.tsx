/** Connection credentials are write-only. Versioned commands target the selected row. */
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { json, memberSession, renderApp } from "@/test-support/render";
import type { ConnectionRead } from "@/lib/api/energy";
import { EnergyConnectionsPanel } from "../connections-panel";

const path = "/api/v1/energy/connections";
const connection: ConnectionRead = {
  id: 4,
  name: "Workshop meter",
  version: 3,
  provider: "home_assistant",
  allow_http: false,
  last_success: null,
  health: "unauthorized",
  error_code: "authentication",
};

describe("energy connections", () => {
  it("omits configuration for members", () => {
    const app = renderApp(<EnergyConnectionsPanel />, { auth: memberSession() });
    expect(screen.queryByText("Energy connections")).not.toBeInTheDocument();
    expect(app.requests()).toEqual([]);
  });

  it("identifies experimental providers when adding a connection", async () => {
    renderApp(<EnergyConnectionsPanel />, {
      routes: { [`GET ${path}`]: () => json({ items: [], next_cursor: null }) },
    });
    await screen.findByText("No energy connections yet.");
    expect(screen.queryByText(/Shelly/)).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Add connection" }));
    const providers = within(screen.getByRole("dialog"));
    expect(
      providers.getByRole("option", { name: "Shelly Gen2 (experimental)" }),
    ).toBeInTheDocument();
    expect(
      providers.getByRole("option", { name: "Tasmota MQTT (experimental)" }),
    ).toBeInTheDocument();
  });

  it("warns before permitting plain HTTP", async () => {
    const user = userEvent.setup();
    renderApp(<EnergyConnectionsPanel />, {
      routes: { [`GET ${path}`]: () => json({ items: [], next_cursor: null }) },
    });
    await user.click(await screen.findByRole("button", { name: "Add connection" }));
    await user.click(screen.getByRole("checkbox", { name: "Allow unencrypted HTTP" }));
    expect(screen.getByText(/HTTP can expose credentials/)).toBeVisible();
  });

  it("submits a token-only rotation with the edit version", async () => {
    const user = userEvent.setup();
    const app = renderApp(<EnergyConnectionsPanel />, {
      routes: {
        [`GET ${path}`]: () => json({ items: [connection], next_cursor: null }),
        [`PATCH ${path}/4`]: () => json({ ...connection, version: 4 }),
      },
    });
    await user.click(await screen.findByRole("button", { name: "Actions for Workshop meter" }));
    await user.click(screen.getByRole("menuitem", { name: "Rotate token" }));
    const dialog = screen.getByRole("dialog");
    fireEvent.change(within(dialog).getByLabelText("Token"), {
      target: { value: "synthetic-token" },
    });
    await user.click(within(dialog).getByRole("button", { name: "Save" }));
    expect(app.requestsWithMethod("PATCH")).toEqual([
      { method: "PATCH", url: `${path}/4`, body: '{"version":3,"token":"synthetic-token"}' },
    ]);
    expect(JSON.stringify(app.client.getMutationCache().getAll())).not.toContain("synthetic-token");
  });

  it("redacts a credential echoed by validation", async () => {
    const user = userEvent.setup();
    const app = renderApp(<EnergyConnectionsPanel />, {
      routes: {
        [`GET ${path}`]: () => json({ items: [], next_cursor: null }),
        [`POST ${path}`]: () => json({ detail: "synthetic-secret" }, 422),
      },
    });
    await user.click(await screen.findByRole("button", { name: "Add connection" }));
    fireEvent.change(screen.getByLabelText("Name", { exact: true }), {
      target: { value: "Workshop" },
    });
    fireEvent.change(screen.getByLabelText("Server address"), {
      target: { value: "https://meter.invalid" },
    });
    fireEvent.change(screen.getByLabelText("Token"), { target: { value: "synthetic-secret" } });
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Check the settings");
    expect(screen.getByLabelText("Token")).toHaveValue("");
    expect(app.requestsWithMethod("POST")[0]?.url).toBe(path);
    expect(document.body).not.toHaveTextContent("synthetic-secret");
    expect(JSON.stringify(localStorage)).not.toContain("synthetic-secret");
  });

  it.each([
    { record: connection, action: "pause", label: "Pause connection" },
    { record: { ...connection, health: "paused" }, action: "resume", label: "Resume connection" },
  ])("sends a versioned $action from the current state", async ({ record, action, label }) => {
    const user = userEvent.setup();
    const app = renderApp(<EnergyConnectionsPanel />, {
      routes: {
        [`GET ${path}`]: () => json({ items: [record], next_cursor: null }),
        [`POST ${path}/4/${action}`]: () => json({ ...record, version: 4 }),
      },
    });
    fireEvent.click(await screen.findByRole("button", { name: "Actions for Workshop meter" }));
    await user.click(screen.getByRole("menuitem", { name: label }));
    fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: label }));
    await waitFor(() => expect(app.requestsWithMethod("POST")).toHaveLength(1));
    expect(app.requestsWithMethod("POST")).toEqual([
      { method: "POST", url: `${path}/4/${action}`, body: '{"version":3}' },
    ]);
  });

  it("retires the selected version only after confirmation", async () => {
    const user = userEvent.setup();
    const app = renderApp(<EnergyConnectionsPanel />, {
      routes: {
        [`GET ${path}`]: () => json({ items: [connection], next_cursor: null }),
        [`POST ${path}/4/retire`]: () => json({ ...connection, health: "retired" }),
      },
    });
    await user.click(await screen.findByRole("button", { name: "Actions for Workshop meter" }));
    await user.click(screen.getByRole("menuitem", { name: "Retire connection" }));
    expect(app.requestsWithMethod("POST")).toHaveLength(0);
    await user.click(
      within(screen.getByRole("dialog")).getByRole("button", { name: "Retire connection" }),
    );
    expect(app.requestsWithMethod("POST")).toEqual([
      { method: "POST", url: `${path}/4/retire`, body: '{"version":3}' },
    ]);
  });

  describe("listing", () => {
    const tasmota: ConnectionRead = {
      ...connection,
      id: 5,
      name: "Bench plug",
      provider: "tasmota",
      allow_http: true,
      health: "paused",
      error_code: null,
      last_success: "2026-03-01T10:00:00Z",
    };

    it("retries a list that failed to load", async () => {
      const user = userEvent.setup();
      const app = renderApp(<EnergyConnectionsPanel />, {
        routes: { [`GET ${path}`]: () => json({ detail: "unavailable" }, 503) },
      });
      const retry = await screen.findByRole("button", { name: "Retry" });
      app.route({ [`GET ${path}`]: () => json({ items: [], next_cursor: null }) });
      await user.click(retry);
      expect(await screen.findByText("No energy connections yet.")).toBeVisible();
    });

    it("offers to resume a paused device connection", async () => {
      const user = userEvent.setup();
      renderApp(<EnergyConnectionsPanel />, {
        routes: { [`GET ${path}`]: () => json({ items: [tasmota], next_cursor: 9 }) },
      });
      expect(await screen.findByText(/HTTP allowed/)).toBeVisible();
      expect(screen.getByText(/Last successful reading/)).toBeVisible();
      expect(screen.getByRole("button", { name: "Load more connections" })).toBeVisible();
      await user.click(screen.getByRole("button", { name: "Actions for Bench plug" }));
      expect(screen.getByRole("menuitem", { name: "Change device password" })).toBeVisible();
      expect(screen.getByRole("menuitem", { name: "Resume connection" })).toBeVisible();
    });

    it("offers no actions for a retired connection", async () => {
      renderApp(<EnergyConnectionsPanel />, {
        routes: {
          [`GET ${path}`]: () =>
            json({ items: [{ ...connection, health: "retired" }], next_cursor: null }),
        },
      });
      await screen.findByText("Workshop meter");
      expect(screen.queryByRole("button", { name: "Actions for Workshop meter" })).toBeNull();
    });

    it("keeps a refused transition open with its reason", async () => {
      const user = userEvent.setup();
      renderApp(<EnergyConnectionsPanel />, {
        routes: {
          [`GET ${path}`]: () =>
            json({ items: [{ ...connection, health: "connected" }], next_cursor: null }),
          [`POST ${path}/4/pause`]: () => json({ detail: "energy_connection_changed" }, 409),
        },
      });
      await user.click(await screen.findByRole("button", { name: "Actions for Workshop meter" }));
      await user.click(screen.getByRole("menuitem", { name: "Pause connection" }));
      const dialog = screen.getByRole("dialog");
      await user.click(within(dialog).getByRole("button", { name: "Pause connection" }));
      expect(await within(dialog).findByRole("alert")).toBeVisible();
    });
  });

  describe("editing", () => {
    it("adds a Tasmota broker with its MQTT account", async () => {
      const user = userEvent.setup();
      const app = renderApp(<EnergyConnectionsPanel />, {
        routes: {
          [`GET ${path}`]: () => json({ items: [], next_cursor: null }),
          [`POST ${path}`]: () => json(connection, 201),
        },
      });
      await user.click(await screen.findByRole("button", { name: "Add connection" }));
      const dialog = screen.getByRole("dialog");
      await user.selectOptions(within(dialog).getByLabelText("Provider"), "tasmota");
      expect(within(dialog).queryByRole("checkbox", { name: "Allow unencrypted HTTP" })).toBeNull();
      expect(within(dialog).getByText(/mqtts:\/\/host:8883/)).toBeVisible();
      await user.type(within(dialog).getByLabelText("Name"), "Bench");
      fireEvent.change(within(dialog).getByLabelText("Server address"), {
        target: { value: "mqtts://broker.local:8883" },
      });
      fireEvent.change(within(dialog).getByLabelText("MQTT username"), {
        target: { value: "reader" },
      });
      fireEvent.change(within(dialog).getByLabelText("Device password"), {
        target: { value: "synthetic-secret" },
      });
      await user.click(within(dialog).getByRole("button", { name: "Save" }));
      await waitFor(() => expect(app.requestsWithMethod("POST")).toHaveLength(1));
      expect(JSON.parse(app.requestsWithMethod("POST")[0].body)).toEqual({
        name: "Bench",
        provider: "tasmota",
        endpoint: "mqtts://broker.local:8883",
        token: "synthetic-secret",
        username: "reader",
        allow_http: false,
      });
    });

    it("moves a Shelly connection to a new address without a password", async () => {
      const user = userEvent.setup();
      const shelly = { ...connection, provider: "shelly" as const, health: "connected" as const };
      const app = renderApp(<EnergyConnectionsPanel />, {
        routes: {
          [`GET ${path}`]: () => json({ items: [shelly], next_cursor: null }),
          [`PATCH ${path}/4`]: () => json({ ...shelly, version: 4 }),
        },
      });
      await user.click(await screen.findByRole("button", { name: "Actions for Workshop meter" }));
      await user.click(screen.getByRole("menuitem", { name: "Change server address" }));
      const dialog = screen.getByRole("dialog");
      expect(
        within(dialog).getByText(/Changing the address ends existing assignments/),
      ).toBeVisible();
      fireEvent.change(within(dialog).getByLabelText("Server address"), {
        target: { value: "https://plug.local" },
      });
      await user.click(within(dialog).getByRole("button", { name: "Save" }));
      await waitFor(() => expect(app.requestsWithMethod("PATCH")).toHaveLength(1));
      expect(JSON.parse(app.requestsWithMethod("PATCH")[0].body)).toEqual({
        version: 3,
        endpoint: "https://plug.local",
        token: null,
        allow_http: false,
      });
    });

    it("renames a connection with its edit version", async () => {
      const user = userEvent.setup();
      const app = renderApp(<EnergyConnectionsPanel />, {
        routes: {
          [`GET ${path}`]: () => json({ items: [connection], next_cursor: null }),
          [`PATCH ${path}/4`]: () => json({ ...connection, version: 4 }),
        },
      });
      await user.click(await screen.findByRole("button", { name: "Actions for Workshop meter" }));
      await user.click(screen.getByRole("menuitem", { name: "Rename" }));
      const dialog = screen.getByRole("dialog");
      const name = within(dialog).getByLabelText("Name");
      await user.clear(name);
      await user.type(name, "Garage meter");
      await user.click(within(dialog).getByRole("button", { name: "Save" }));
      await waitFor(() => expect(app.requestsWithMethod("PATCH")).toHaveLength(1));
      expect(JSON.parse(app.requestsWithMethod("PATCH")[0].body)).toEqual({
        version: 3,
        name: "Garage meter",
      });
    });
  });
});
