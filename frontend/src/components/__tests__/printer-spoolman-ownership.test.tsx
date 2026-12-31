/** A printer's ownership observation expires without another provider request. */
import "@testing-library/jest-dom/vitest";
import { act, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { PrinterSpoolmanOwnership } from "@/components/printer-spoolman-ownership";
import { getSessionVersion } from "@/lib/session-transport";
import { json, renderApp, type RenderAppOptions } from "@/test-support/render";
import type { SpoolmanOwnership } from "@/types/spoolman";

const ownershipPath = "/api/v1/spoolman/printers/7/ownership";

function observation(override: Partial<SpoolmanOwnership> = {}): SpoolmanOwnership {
  return {
    printer_id: 7,
    owner: "native",
    reason: "native_pending",
    observed_at: new Date().toISOString(),
    fresh_until: new Date(Date.now() + 30_000).toISOString(),
    active_spool_id: 45,
    ...override,
  };
}

function renderOwnership(value = observation(), options: RenderAppOptions = {}) {
  const { routes, ...rest } = options;
  return renderApp(<PrinterSpoolmanOwnership printerId={7} session={getSessionVersion()} />, {
    routes: { [`GET ${ownershipPath}`]: json(value), ...routes },
    ...rest,
  });
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe("PrinterSpoolmanOwnership", () => {
  it.each([
    ["native", "native_pending", /Moonraker tracking · Moonraker reports pending usage/],
    ["printstash", "component_absent", /Eligible for PrintStash write-back/],
    ["printstash", "slicer_estimate", /PrintStash deducts the slicer’s weight/],
    ["disabled", "write_disabled", /PrintStash write-back is off/],
    ["unknown", "provider_timeout", /Ownership unknown · The printer did not answer in time/],
  ] satisfies readonly [SpoolmanOwnership["owner"], SpoolmanOwnership["reason"], RegExp][])(
    "labels %s evidence",
    async (owner, reason, label) => {
      renderOwnership(observation({ owner, reason }));

      await userEvent.click(screen.getByRole("button", { name: "Check ownership" }));

      expect(await screen.findByText(label)).toBeVisible();
    },
  );

  it("labels expired observations without repeating the request", async () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    const now = new Date();
    vi.setSystemTime(now);
    const app = renderOwnership(
      observation({
        observed_at: new Date(now.getTime() - 31_000).toISOString(),
        fresh_until: new Date(now.getTime() - 1000).toISOString(),
      }),
    );

    await userEvent.click(screen.getByRole("button", { name: "Check ownership" }));

    expect(await screen.findByText(/Previous check: Moonraker tracking \(stale\)/)).toBeVisible();
    expect(app.requestsWithMethod("GET")).toHaveLength(1);
  });

  it("marks the last check stale after a failed refresh", async () => {
    const app = renderOwnership();
    const check = screen.getByRole("button", { name: "Check ownership" });
    await userEvent.click(check);
    await screen.findByText(/Moonraker tracking · Moonraker reports pending usage/);

    app.route({ [`GET ${ownershipPath}`]: json({ detail: "unavailable" }, 503) });
    await userEvent.click(check);

    expect(await screen.findByRole("alert")).toHaveTextContent("Couldn’t check ownership.");
    expect(screen.getByText(/Previous check: Moonraker tracking \(stale\)/)).toBeVisible();
  });

  it("clears the previous observation when access is revoked", async () => {
    const app = renderOwnership();
    const check = screen.getByRole("button", { name: "Check ownership" });
    await userEvent.click(check);
    await screen.findByText(/Moonraker tracking · Moonraker reports pending usage/);

    app.route({ [`GET ${ownershipPath}`]: json({ detail: "forbidden" }, 403) });
    await userEvent.click(check);

    expect(await screen.findByRole("alert")).toHaveTextContent("no longer available");
    expect(screen.queryByText(/Moonraker tracking/)).toBeNull();
    expect(check).toBeDisabled();
  });

  it("aborts an ownership check when the printer view is left", async () => {
    const pending = Promise.withResolvers<Response>();
    let activeSignal: AbortSignal | null | undefined;
    const app = renderOwnership(observation(), {
      routes: {
        [`GET ${ownershipPath}`]: (_path, init) => {
          activeSignal = init?.signal;
          return pending.promise;
        },
      },
    });
    await userEvent.click(screen.getByRole("button", { name: "Check ownership" }));

    app.unmount();
    expect(activeSignal?.aborted).toBe(true);
    await act(async () => pending.resolve(json(observation())));
  });
});
