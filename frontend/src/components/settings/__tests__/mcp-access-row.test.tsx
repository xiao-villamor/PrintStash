/**
 * An administrator lets assistants in from Settings, without touching the server. The
 * switch never claims more than the server confirmed, and nobody else is offered it.
 */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { toast } from "@/lib/toast";
import type { McpAccessRead } from "@/lib/api/mcp-access";
import { json, memberSession, type RouteTable } from "@/test-support/render";
import { IdleIntersectionObserver, renderSettings } from "@/test-support/settings";

const SECTION = "/settings?section=api";
const ACCESS = "/api/v1/config/mcp/access";
const SAVED = "https://vault.example.com/mcp";

function anAccess(patch: Partial<McpAccessRead> = {}): McpAccessRead {
  return { enabled: false, address: null, edit_epoch: "a".repeat(32), edit_version: 1, ...patch };
}

function renderAccess(initial: McpAccessRead, routes: RouteTable = {}) {
  let access = initial;
  return renderSettings({
    at: SECTION,
    routes: {
      [`GET ${ACCESS}`]: () => json(access),
      [`PUT ${ACCESS}`]: (_url, init) => {
        const choice = JSON.parse(String(init?.body));
        access = {
          ...access,
          enabled: choice.enabled,
          address: choice.enabled ? `${new URL(choice.address).origin}/mcp` : access.address,
          edit_version: access.edit_version + 1,
        };
        return json(access);
      },
      "GET /api/v1/config/mcp": () => json({ url: access.enabled ? access.address : null }),
      ...routes,
    },
  });
}

const accessSwitch = () => screen.findByRole("switch", { name: "Let assistants connect" });

beforeEach(() => vi.stubGlobal("IntersectionObserver", IdleIntersectionObserver));
afterEach(() => vi.unstubAllGlobals());

describe("McpAccess", () => {
  describe("turning assistants on", () => {
    it("asks for the address the first time", async () => {
      const app = renderAccess(anAccess());

      await userEvent.click(await accessSwitch());
      const dialog = within(await screen.findByRole("dialog", { name: "Let assistants connect" }));
      await userEvent.type(dialog.getByLabelText("PrintStash address"), "https://new.example.com");
      await userEvent.click(dialog.getByRole("button", { name: "Turn on" }));

      expect(await screen.findByText("https://new.example.com/mcp")).toBeVisible();
      expect(await accessSwitch()).toBeChecked();
      expect(screen.queryByRole("dialog")).toBeNull();
      expect(app.requestsWithMethod("PUT")[0]?.body).toBe(
        JSON.stringify({ enabled: true, address: "https://new.example.com" }),
      );
    });

    it("reuses the saved address", async () => {
      const app = renderAccess(anAccess({ address: SAVED }));

      await userEvent.click(await accessSwitch());

      expect(await screen.findByText(SAVED)).toBeVisible();
      expect(app.requestsWithMethod("PUT")[0]?.body).toBe(
        JSON.stringify({ enabled: true, address: SAVED }),
      );
    });

    it("warns that assistants need HTTPS", async () => {
      renderAccess(anAccess());

      await userEvent.click(await accessSwitch());

      expect(await screen.findByText(/You opened PrintStash without HTTPS/)).toBeVisible();
    });

    it("keeps the dialog open when the address is refused", async () => {
      renderAccess(anAccess(), {
        [`PUT ${ACCESS}`]: json({ detail: "mcp_address_invalid" }, 422),
      });

      await userEvent.click(await accessSwitch());
      const dialog = within(await screen.findByRole("dialog"));
      await userEvent.type(dialog.getByLabelText("PrintStash address"), "http://vault.example.com");
      await userEvent.click(dialog.getByRole("button", { name: "Turn on" }));

      expect(await dialog.findByRole("alert")).toHaveTextContent(
        "Use an address that starts with https://",
      );
      expect(dialog.getByLabelText("PrintStash address")).toHaveValue("http://vault.example.com");
    });
  });

  it("removes the connection details once assistants are off", async () => {
    const saved = vi.spyOn(toast, "success").mockImplementation(() => {});
    renderAccess(anAccess({ enabled: true, address: SAVED }));
    expect(await screen.findByText(SAVED)).toBeVisible();

    await userEvent.click(await accessSwitch());

    await waitFor(() => expect(screen.queryByText(SAVED)).toBeNull());
    expect(await accessSwitch()).not.toBeChecked();
    expect(saved).toHaveBeenCalledWith("Saved.");
  });

  it("changes the address of a vault that already lets assistants in", async () => {
    renderAccess(anAccess({ enabled: true, address: SAVED }));

    await userEvent.click(
      await screen.findByRole("button", { name: "Change the address for assistants" }),
    );
    const dialog = within(await screen.findByRole("dialog"));
    const address = dialog.getByLabelText("PrintStash address");
    expect(address).toHaveValue("https://vault.example.com");
    await userEvent.clear(address);
    await userEvent.type(address, "https://moved.example.com");
    await userEvent.click(dialog.getByRole("button", { name: "Save address" }));

    expect(await screen.findByText("https://moved.example.com/mcp")).toBeVisible();
  });

  it("shows the current state after another administrator changed it", async () => {
    let read = anAccess({ address: SAVED });
    renderAccess(read, {
      [`GET ${ACCESS}`]: () => json(read),
      [`PUT ${ACCESS}`]: () => {
        read = anAccess({ enabled: true, address: SAVED, edit_version: 2 });
        return json({ detail: "edit_conflict" }, 412);
      },
    });

    await userEvent.click(await accessSwitch());

    expect(await screen.findByRole("alert")).toBeVisible();
    await waitFor(async () => expect(await accessSwitch()).toBeChecked());
  });

  it("offers a retry when the choice cannot be read", async () => {
    renderAccess(anAccess(), { [`GET ${ACCESS}`]: json({ detail: "boom" }, 500) });

    expect(await screen.findByText("Could not load whether assistants can connect.")).toBeVisible();
    expect(screen.queryByRole("switch", { name: "Let assistants connect" })).toBeNull();
  });

  it("sends a member to the administrator", async () => {
    const app = renderSettings({ at: SECTION, auth: memberSession() });

    expect(await screen.findByText(/Your PrintStash administrator can turn them on/)).toBeVisible();
    expect(screen.queryByRole("switch", { name: "Let assistants connect" })).toBeNull();
    expect(app.requests().some(({ url }) => url.endsWith(ACCESS))).toBe(false);
  });
});
