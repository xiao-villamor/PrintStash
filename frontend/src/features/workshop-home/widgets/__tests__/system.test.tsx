/**
 * The clock keeps the time where the browser is, and the system load shows
 * the host's processor load and memory as shares, leaving out what the
 * platform does not report and recovering from a failed read.
 */
import "@testing-library/jest-dom/vitest";
import { act, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ClockWidget, SystemLoadWidget } from "@/features/workshop-home/widgets/system";
import { adminSession, json, renderApp } from "@/test-support/render";
import type { HostLoad } from "@/types/system";

const busy: HostLoad = {
  cpus: 4,
  load: { one: 2, five: 1.5, fifteen: 1 },
  memory: { used_bytes: 4 * 1024 ** 3, total_bytes: 16 * 1024 ** 3 },
  uptime_seconds: 7200,
};

describe("ClockWidget", () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it("keeps the time current, with the date beneath", () => {
    vi.useFakeTimers({ toFake: ["Date", "setInterval", "clearInterval"] });
    vi.setSystemTime(new Date(2026, 11, 16, 9, 41, 5));
    renderApp(<ClockWidget />);
    const clock = screen.getByRole("region", { name: "Clock" });

    const time = within(clock).getByText((_, element) => element?.tagName === "TIME");
    expect(time).toHaveTextContent("9:41:05 AM");
    expect(within(clock).getByText("Wednesday, December 16")).toBeVisible();

    act(() => vi.advanceTimersByTime(60_000));

    expect(time).toHaveTextContent("9:42:05 AM");
  });
});

describe("SystemLoadWidget", () => {
  it("shows the host's load as shares of its processors, with its memory", async () => {
    renderApp(<SystemLoadWidget />, {
      auth: adminSession(),
      routes: { "GET /api/v1/system/load": () => json(busy) },
    });
    const widget = await screen.findByRole("region", { name: "System load" });

    // A load of 2 on 4 CPUs keeps half of them busy.
    expect(await within(widget).findByText("50%")).toBeVisible();
    expect(within(widget).getByText("Load 2 · 1.5 · 1 on 4 CPUs")).toBeVisible();
    expect(within(widget).getByText("25%")).toBeVisible();
    expect(within(widget).getByText("4 GB of 16 GB")).toBeVisible();
    expect(within(widget).getByText(/^up /)).toBeVisible();
  });

  it("says what the platform does not report", async () => {
    renderApp(<SystemLoadWidget />, {
      auth: adminSession(),
      routes: {
        "GET /api/v1/system/load": () =>
          json({ ...busy, load: null, memory: null, uptime_seconds: null }),
      },
    });
    const widget = await screen.findByRole("region", { name: "System load" });

    expect(await within(widget).findAllByText("Not reported on this system.")).toHaveLength(2);
    expect(within(widget).queryByText(/^up /)).toBeNull();
  });

  it("offers a retry when the host cannot be read", async () => {
    let answer = json({ detail: "unavailable" }, 503);
    renderApp(<SystemLoadWidget />, {
      auth: adminSession(),
      routes: { "GET /api/v1/system/load": () => answer },
    });
    const widget = await screen.findByRole("region", { name: "System load" });

    const retry = await within(widget).findByRole("button", { name: "Retry" });
    answer = json(busy);
    await userEvent.click(retry);

    expect(await within(widget).findByText("50%")).toBeVisible();
  });
});
