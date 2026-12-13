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
});
