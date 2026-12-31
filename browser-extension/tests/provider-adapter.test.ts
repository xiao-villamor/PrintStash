/** A provider's page requests are bounded, and their failures are typed and safe to show. */
import { afterEach, describe, expect, it, vi } from "vitest";
import { CaptureFailure } from "../capture-failure.ts";
import { createProviderPage, readVisiblePage } from "../provider-adapter.ts";

function page(
  executeScript: (...args: never[]) => Promise<unknown>,
  options: { contains?: boolean; signal?: AbortSignal; defaultDeadlineMs?: number } = {},
) {
  return createProviderPage({
    browser: {
      scripting: { executeScript },
      permissions: {
        contains: vi.fn(async () => options.contains ?? true),
        request: vi.fn(async () => true),
      },
    } as never,
    tabId: 7,
    url: "https://www.printables.com/model/9-widget",
    title: "Widget",
    signal: options.signal ?? new AbortController().signal,
    defaultDeadlineMs: options.defaultDeadlineMs,
  });
}

const pageFunction = (value: number) => value * 2;

afterEach(() => {
  vi.useRealTimers();
});

describe("provider page", () => {
  it("returns what the page function returned", async () => {
    const executeScript = vi.fn(async () => [{ frameId: 0, result: 4 }]);
    await expect(page(executeScript).inPage(pageFunction, [2])).resolves.toBe(4);
    expect(executeScript).toHaveBeenCalledWith(
      expect.objectContaining({ target: { tabId: 7 }, world: "MAIN", args: [2] }),
    );
  });

  it("stops waiting for a page that never answers", async () => {
    vi.useFakeTimers();
    const pending = page(() => new Promise(() => {}), { defaultDeadlineMs: 1_000 }).inPage(
      pageFunction,
      [1],
      { diagnosticCode: "printables_links_timeout" },
    );
    const outcome = expect(pending).rejects.toMatchObject({
      diagnosticCode: "printables_links_timeout",
      providerCode: "timeout",
      recovery: "attach_file",
    });
    await vi.advanceTimersByTimeAsync(1_000);
    await outcome;
  });

  it("reports a tab the browser cannot script without quoting the browser's message", async () => {
    const failure = await page(async () => {
      throw new Error("Cannot access https://www.printables.com/?token=secret");
    })
      .inPage(pageFunction, [1], { failureCode: "capture_visible_capture_failed" })
      .catch((error: unknown) => error);
    expect(failure).toBeInstanceOf(CaptureFailure);
    expect(failure).toMatchObject({
      diagnosticCode: "capture_visible_capture_failed",
      recovery: "attach_file",
    });
    expect((failure as Error).message).not.toContain("secret");
  });

  it("stops at once when the import is cancelled", async () => {
    const controller = new AbortController();
    const pending = page(() => new Promise(() => {}), { signal: controller.signal }).inPage(
      pageFunction,
      [1],
    );
    controller.abort();
    await expect(pending).rejects.toMatchObject({ name: "AbortError" });
  });

  it("does not open a permission prompt during a transfer", async () => {
    const provider = page(async () => [], { contains: false });
    await expect(provider.requireOrigins(["https://files.printables.com/*"])).rejects.toMatchObject(
      {
        diagnosticCode: "capture_permission_denied",
        message: expect.stringContaining("Check for files again"),
        recovery: "attach_file",
      },
    );
    await expect(page(async () => []).requireOrigins(["https://a.test/*"])).resolves.toBe(
      undefined,
    );
  });
});

describe("readVisiblePage", () => {
  it("keeps the tab title when the page returns something unexpected", async () => {
    await expect(
      readVisiblePage(page(async () => [{ frameId: 0, result: { jsonLd: [1] } }])),
    ).resolves.toEqual({ pageTitle: "Widget", challengeDetected: false, jsonLd: [] });
  });

  it("passes through a well-formed page read", async () => {
    await expect(
      readVisiblePage(
        page(async () => [
          {
            frameId: 0,
            result: { pageTitle: "Live", challengeDetected: true, jsonLd: ["{}"] },
          },
        ]),
      ),
    ).resolves.toEqual({ pageTitle: "Live", challengeDetected: true, jsonLd: ["{}"] });
  });
});
