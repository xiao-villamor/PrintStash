/** The hand-off from the toolbar popup restores once, only into its own tab's window. */
import { describe, expect, it } from "vitest";
import {
  DETACHED_CAPTURE_KEY,
  detachedCaptureUrl,
  detachedTabId,
  holdDetachedCapture,
  popupClosesForFileDialogs,
  takeDetachedCapture,
} from "../detached-capture.ts";

function memorySession() {
  const values: Record<string, unknown> = {};
  return {
    values,
    async get(keys: string[]) {
      return Object.fromEntries(
        keys.filter((key) => key in values).map((key) => [key, values[key]]),
      );
    },
    async set(next: Record<string, unknown>) {
      Object.assign(values, next);
    },
    async remove(keys: string[]) {
      for (const key of keys) delete values[key];
    },
  };
}

const isManual = (value: unknown): value is { kind: "direct"; url: string } =>
  typeof value === "object" && value !== null && "kind" in value && value.kind === "direct";
const page = { tabId: 42, url: "https://www.printables.com/model/3161-3d-benchy" };
const capture = {
  tabId: 42,
  pageUrl: page.url,
  manual: { kind: "direct" as const, url: "https://example.test/part.stl" },
  importAgain: true,
  collection: { id: 7, label: "Parts" },
  tags: "boat",
  grouped: true,
  pieces: true,
  savedAt: 1_000,
};

describe("detached capture", () => {
  it("rejects invalid photo identities in a file dialog hand-off", async () => {
    const session = memorySession();
    await session.set({
      [DETACHED_CAPTURE_KEY]: { ...capture, imageIds: ["https://example.test/a.jpg"] },
    });
    expect(await takeDetachedCapture(session, page, isManual, 1_001)).toBeNull();
    expect(session.values).toEqual({});
  });

  it.each([
    ["a download URL", { manual: null, fileIds: ["https://example.test/part.stl"] }],
    ["a duplicate ID", { manual: null, fileIds: ["12", "12"] }],
    ["a manual and an automatic selection", { fileIds: ["12"] }],
  ])("rejects a cover hand-off containing %s", async (_label, change) => {
    const session = memorySession();
    await session.set({ [DETACHED_CAPTURE_KEY]: { ...capture, ...change } });
    expect(await takeDetachedCapture(session, page, isManual, 1_001)).toBeNull();
    expect(session.values).toEqual({});
  });

  it.each([
    ["linux", false, true],
    ["mac", false, true],
    ["cros", false, true],
    ["win", false, false],
    ["win", true, true],
  ])("on %s (Firefox %s) detaches file dialogs: %s", (os, firefox, expected) => {
    expect(popupClosesForFileDialogs(os, firefox)).toBe(expected);
  });

  it("binds the window to the tab and reads it back", () => {
    const url = detachedCaptureUrl("chrome-extension://id/popup.html?panel=1#x", 42);
    expect(url).toBe("chrome-extension://id/popup.html?tab=42");
    expect(detachedTabId(url)).toBe(42);
    expect(detachedTabId("chrome-extension://id/popup.html")).toBeNull();
    expect(detachedTabId("chrome-extension://id/popup.html?tab=-1")).toBeNull();
    expect(detachedTabId("chrome-extension://id/popup.html?tab=1e3")).toBeNull();
  });

  it("restores the popup's capture once", async () => {
    const session = memorySession();
    await holdDetachedCapture(session, capture);

    expect(await takeDetachedCapture(session, page, isManual, 2_000)).toEqual(capture);
    expect(await takeDetachedCapture(session, page, isManual, 2_000)).toBeNull();
  });

  it.each([
    ["another tab", { tabId: 43 }],
    ["another page", { pageUrl: "https://www.printables.com/model/1-other" }],
    ["a stale hand-off", { savedAt: 1_000 - 11 * 60 * 1000 }],
    ["a malformed collection", { collection: { id: "7", label: "Parts" } }],
    ["an unreadable grouping choice", { grouped: "yes" }],
    ["an unreadable choice of pieces", { pieces: undefined }],
    ["an unknown attach step", { manual: { kind: "other" } }],
  ])("ignores and discards %s", async (_label, change: Record<string, unknown>) => {
    const session = memorySession();
    await session.set({ [DETACHED_CAPTURE_KEY]: { ...capture, ...change } });

    expect(await takeDetachedCapture(session, page, isManual, 1_000)).toBeNull();
    expect(DETACHED_CAPTURE_KEY in session.values).toBe(false);
  });
});
