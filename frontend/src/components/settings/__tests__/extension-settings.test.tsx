/**
 * The browser extension: getting it, handing this browser its own key, or pairing another.
 *
 * The one-click connection leaves a key in this tab for the extension to pick up. That key
 * must not outlive the wait: cancelling, letting it expire or signing out all take it back.
 * A pairing shows a temporary code and never the credential a browser gets from it.
 */
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { clearLogin } from "@/lib/auth-store";
import {
  BROWSER_EXTENSION_SETUP_STORAGE_KEY,
  CHROME_EXTENSION_URL,
} from "@/lib/browser-extension-setup";
import { aApiKey } from "@/test-support/account";
import { json, type RouteTable } from "@/test-support/render";
import { IdleIntersectionObserver, renderSettings } from "@/test-support/settings";
import type { BrowserDeviceRead } from "@/types";

const SECTION = "/settings?section=imports";
const KEYS = "/api/v1/auth/api-keys";
const PAIRINGS = "/api/v1/browser-pairings";
const EXTENSION_KEY = aApiKey({ name: "Browser extension" });
const MINTED = { ...EXTENSION_KEY, api_key: "ps_test_this-is-not-a-real-key" };

function aBrowser(over: Partial<BrowserDeviceRead> = {}): BrowserDeviceRead {
  return {
    id: 4,
    edit_epoch: "a".repeat(32),
    edit_version: 1,
    name: "Workshop Firefox",
    created_at: "2026-08-24T01:00:00Z",
    last_used_at: null,
    revoked_at: null,
    ...over,
  };
}

function renderExtension(routes: RouteTable = {}) {
  return renderSettings({
    at: SECTION,
    routes: { [`POST ${KEYS}`]: () => json(MINTED), ...routes },
  });
}

const withBrowser = { [`GET ${PAIRINGS}`]: () => json([aBrowser()]) };
const handoff = () => window.sessionStorage.getItem(BROWSER_EXTENSION_SETUP_STORAGE_KEY);

async function connectHere() {
  const connect = await screen.findByRole("button", { name: "Connect this browser" });
  await waitFor(() => expect(connect).toBeEnabled());
  await userEvent.click(connect);
  await screen.findByText("Waiting for the extension");
}

beforeEach(() => vi.stubGlobal("IntersectionObserver", IdleIntersectionObserver));
afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  window.sessionStorage.clear();
});

describe("ExtensionSettings", () => {
  describe("setting it up", () => {
    it("starts with the button that adds the extension", async () => {
      renderExtension();

      expect(await screen.findByRole("link", { name: "Add to Chrome" })).toHaveAttribute(
        "href",
        CHROME_EXTENSION_URL,
      );
    });

    it("names every supported site", async () => {
      renderExtension();

      const sites = within(await screen.findByRole("group", { name: "Works with" }));

      expect(sites.getAllByRole("listitem").map((site) => site.textContent)).toEqual([
        "MakerWorld",
        "MakerWorld China",
        "Printables",
        "Thingiverse",
        "MyMiniFactory",
        "Cults",
        "Thangs",
        "Creality Cloud",
        "MakerOnline",
      ]);
    });

    it("leaves a key for the extension in this tab", async () => {
      const app = renderExtension();

      await connectHere();

      expect(handoff()).toContain(MINTED.api_key);
      expect(JSON.parse(app.requestsWithMethod("POST")[0].body)).toMatchObject({
        name: "Browser extension",
      });
      expect(screen.queryByText(MINTED.api_key)).toBeNull();
    });

    it("does not claim the extension is installed", async () => {
      renderExtension();

      await connectHere();

      const first = within(screen.getByText("Add the extension").closest("li")!);
      expect(first.getByText("1")).toBeVisible();
      expect(first.getByText(/^Not there yet\?/)).toBeVisible();
    });

    it("takes the key back when the connection is cancelled", async () => {
      const app = renderExtension({ [`DELETE ${KEYS}/9`]: () => json(null, 204) });
      await connectHere();

      await userEvent.click(screen.getByRole("button", { name: "Cancel" }));

      await waitFor(() => expect(app.requestsWithMethod("DELETE")).toHaveLength(1));
      expect(handoff()).toBeNull();
      expect(await screen.findByRole("button", { name: "Connect this browser" })).toBeVisible();
    });

    it("takes the key back when nobody finishes in time", async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      const app = renderExtension({ [`DELETE ${KEYS}/9`]: () => json(null, 204) });
      const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTimeAsync });
      await user.click(await screen.findByRole("button", { name: "Connect this browser" }));
      await screen.findByText("Waiting for the extension");

      await act(() => vi.advanceTimersByTimeAsync(5 * 60 * 1000));

      await waitFor(() => expect(app.requestsWithMethod("DELETE")).toHaveLength(1));
      expect(handoff()).toBeNull();
    });

    it("forgets the key with the session that created it", async () => {
      const app = renderExtension();
      await connectHere();

      app.unmount();
      await act(async () => clearLogin());

      expect(handoff()).toBeNull();
    });

    it("lists this browser once the extension used its key", async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      const app = renderExtension();
      const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTimeAsync });
      await user.click(await screen.findByRole("button", { name: "Connect this browser" }));
      await screen.findByText("Waiting for the extension");
      app.route({
        [`GET ${KEYS}`]: () => json([{ ...EXTENSION_KEY, last_used_at: "2026-08-24T01:00:00Z" }]),
      });

      await act(() => vi.advanceTimersByTimeAsync(3000));

      expect(await screen.findByRole("group", { name: "Connected browsers" })).toBeVisible();
      expect(screen.queryByText("Waiting for the extension")).toBeNull();
      expect(handoff()).toBeNull();
    });

    it("shows the key to copy when this tab cannot hold it", async () => {
      const store = Storage.prototype.setItem;
      vi.spyOn(Storage.prototype, "setItem").mockImplementation(
        function (this: Storage, key, value) {
          if (key === BROWSER_EXTENSION_SETUP_STORAGE_KEY)
            throw new DOMException("Storage unavailable", "QuotaExceededError");
          return store.call(this, key, value);
        },
      );
      renderExtension();

      await userEvent.click(await screen.findByRole("button", { name: "Connect this browser" }));

      expect(await screen.findByText(MINTED.api_key)).toBeVisible();
      expect(screen.getByRole("button", { name: "Copy API key" })).toBeVisible();
      expect(screen.queryByText("Waiting for the extension")).toBeNull();
    });
  });

  describe("the browsers already connected", () => {
    it("replaces the first steps with the list", async () => {
      renderExtension(withBrowser);

      expect(await screen.findByRole("group", { name: "Connected browsers" })).toHaveTextContent(
        "Workshop Firefox",
      );
      expect(screen.queryByRole("group", { name: "Set it up" })).toBeNull();
    });

    it("leaves out a browser that was disconnected", async () => {
      renderExtension({
        [`GET ${PAIRINGS}`]: () => json([aBrowser({ revoked_at: "2026-08-24T02:00:00Z" })]),
      });

      expect(await screen.findByRole("group", { name: "Set it up" })).toBeVisible();
      expect(screen.queryByText("Workshop Firefox")).toBeNull();
    });

    it("leaves out a key no browser has used", async () => {
      renderExtension({ [`GET ${KEYS}`]: () => json([EXTENSION_KEY]) });

      expect(await screen.findByRole("group", { name: "Set it up" })).toBeVisible();
    });

    it("says where saved Models wait to be checked", async () => {
      renderExtension(withBrowser);

      expect(await screen.findByRole("link", { name: "Open Pending Imports" })).toHaveAttribute(
        "href",
        "/inbox",
      );
    });

    it("offers no first steps while the browsers cannot be read", async () => {
      const app = renderExtension({
        [`GET ${PAIRINGS}`]: () => json({ detail: "unavailable" }, 503),
      });
      const failure = await screen.findByRole("alert");
      expect(failure).toHaveTextContent("Connected browsers could not be loaded.");
      expect(screen.queryByRole("group", { name: "Set it up" })).toBeNull();

      app.route(withBrowser);
      await userEvent.click(within(failure).getByRole("button", { name: "Retry" }));

      expect(await screen.findByText("Workshop Firefox")).toBeVisible();
    });

    it("hides the browsers once their list is denied", async () => {
      const app = renderExtension(withBrowser);
      await screen.findByText("Workshop Firefox");
      app.route({ [`GET ${PAIRINGS}`]: () => json({ detail: "forbidden" }, 403) });

      await act(async () => {
        await app.client.refetchQueries({ queryKey: ["browser-devices"] });
      });

      expect(await screen.findByRole("alert")).toBeVisible();
      expect(screen.queryByText("Workshop Firefox")).toBeNull();
    });
  });

  it("never asks for a marketplace account", async () => {
    const app = renderExtension();

    await screen.findByRole("group", { name: "Works with" });

    expect(app.requests().some(({ url }) => url.includes("provider-connections"))).toBe(false);
  });
});
