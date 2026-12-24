/**
 * The browser-pairings API client: which browsers can save to this library.
 *
 * The list answers "what currently has access", so it is read `fresh`: a cached answer
 * after a revoke shows access that is already gone.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  createBrowserPairing,
  listBrowserDevices,
  renameBrowserDevice,
  revokeBrowserDevice,
} from "@/lib/api/browser-pairings";

import { expectRequest, fetchMock, lastBody, lastCall, respondWith } from "./_wire";

beforeEach(() => {
  vi.stubGlobal("fetch", fetchMock);
  fetchMock.mockReset();

  window.localStorage.clear();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("createBrowserPairing", () => {
  it("asks for a pairing code", async () => {
    respondWith({ code: "abc", expires_at: "2026-01-01T00:05:00Z" });

    const { code } = await createBrowserPairing();

    expect(code).toBe("abc");
    expectRequest("/api/v1/browser-pairings", "POST");
  });
});

describe("listBrowserDevices", () => {
  it("lists the paired browsers", async () => {
    respondWith([]);

    await listBrowserDevices();

    expectRequest("/api/v1/browser-pairings");
  });

  it("never serves a cached answer", async () => {
    respondWith([]);

    await listBrowserDevices();

    // A revoked browser that still shows is one somebody thinks still works.
    expect(lastCall().init).toMatchObject({ cache: "no-store" });
  });
});

describe("renameBrowserDevice", () => {
  it.each([
    {
      label: "nonadvancing version",
      receipt: { id: 1, edit_epoch: "a".repeat(32), edit_version: 1 },
    },
    { label: "another history", receipt: { id: 1, edit_epoch: "b".repeat(32), edit_version: 2 } },
    { label: "another device", receipt: { id: 2, edit_epoch: "a".repeat(32), edit_version: 2 } },
  ])("refuses an invalid browser acknowledgement: $label", async ({ receipt }) => {
    respondWith(receipt);
    await expect(
      renameBrowserDevice(
        1,
        { name: "Laptop" },
        { base: { edit_epoch: "a".repeat(32), edit_version: 1 } },
      ),
    ).rejects.toThrow(/acknowledgement|identity_mismatch/);
  });

  it("sends the captured browser base", async () => {
    respondWith({ id: 1, name: "Laptop", edit_epoch: "a".repeat(32), edit_version: 2 });

    await renameBrowserDevice(
      1,
      { name: "Laptop" },
      { base: { edit_epoch: "a".repeat(32), edit_version: 1 } },
    );

    expectRequest("/api/v1/browser-pairings/1", "PATCH");
    expect(lastBody()).toEqual({ name: "Laptop" });
    const headers = new Headers(lastCall().init?.headers);
    expect(headers.get("If-Match")).toBe(`"browser-device-1-e${"a".repeat(32)}-v1"`);
    expect(headers.get("X-PrintStash-Edit-Contract")).toBe("conditional-v1");
  });
});

describe("revokeBrowserDevice", () => {
  it("DELETEs the pairing", async () => {
    respondWith(null, 204);

    await revokeBrowserDevice(1);

    expectRequest("/api/v1/browser-pairings/1", "DELETE");
  });
});
