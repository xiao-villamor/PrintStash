/**
 * Live telemetry refreshes the history once per bucket, never faster than its step,
 * and only while someone can see it.
 */
import { renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { useTelemetryRefresh } from "@/features/printers/telemetry-refresh";
import { clearLogin, storeLogin } from "@/lib/auth-store";
import { setEventSocketFactory, type EventNotice, type EventSocket } from "@/lib/events";

class FakeSocket implements EventSocket {
  onopen: (() => void) | null = null;
  onclose: (() => void) | null = null;
  onmessage: ((event: { data: string }) => void) | null = null;
  send = vi.fn<(data: string) => void>();
  close = vi.fn<() => void>();
}

const CADENCE = 40;
let socket: FakeSocket;
let hidden = false;

async function opened(): Promise<void> {
  await waitFor(() => expect(socket.onmessage).not.toBeNull());
  socket.onopen?.();
}

function deliver(frame: EventNotice) {
  socket.onmessage?.({ data: JSON.stringify(frame) });
}

function wait(ms: number) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function follow(enabled = true) {
  const refetch = vi.fn<() => void>();
  const reset = vi.fn<() => void>();
  const view = renderHook(() => useTelemetryRefresh(5, enabled, CADENCE, refetch, reset));
  return { refetch, reset, ...view };
}

beforeEach(() => {
  hidden = false;
  Object.defineProperty(document, "hidden", { configurable: true, get: () => hidden });
  storeLogin("", { id: 7, username: "maker", email: null, is_superuser: false });
  socket = new FakeSocket();
  setEventSocketFactory(async () => socket);
});

afterEach(() => {
  clearLogin();
  Reflect.deleteProperty(document, "hidden");
});

describe("useTelemetryRefresh", () => {
  it("coalesces the samples of one bucket into one refresh", async () => {
    const { refetch } = follow();
    await opened();

    deliver({ type: "telemetry", printer_id: 5 });
    deliver({ type: "telemetry", printer_id: 5 });

    await waitFor(() => expect(refetch).toHaveBeenCalledTimes(1));
    await wait(CADENCE * 2);
    expect(refetch).toHaveBeenCalledTimes(1);
  });

  it("ignores another printer's samples", async () => {
    const { refetch } = follow();
    await opened();

    deliver({ type: "telemetry", printer_id: 6 });

    await wait(CADENCE * 2);
    expect(refetch).not.toHaveBeenCalled();
  });

  it("starts over after its subscription is acknowledged", async () => {
    const { refetch, reset } = follow();
    await opened();

    deliver({ type: "subscribed", channel: "telemetry:printer:5" });

    await waitFor(() => expect(refetch).toHaveBeenCalled());
    expect(reset).toHaveBeenCalled();
  });

  it("waits until a hidden page is visible again", async () => {
    const { refetch } = follow();
    await opened();
    hidden = true;

    deliver({ type: "telemetry", printer_id: 5 });
    await wait(CADENCE * 2);
    expect(refetch).not.toHaveBeenCalled();
    hidden = false;
    document.dispatchEvent(new Event("visibilitychange"));

    await waitFor(() => expect(refetch).toHaveBeenCalledTimes(1));
  });

  it("drops a refresh the page hid before it ran", async () => {
    const { refetch } = follow();
    await opened();

    deliver({ type: "telemetry", printer_id: 5 });
    hidden = true;

    await wait(CADENCE * 2);
    expect(refetch).not.toHaveBeenCalled();
  });

  it("cancels a pending refresh when the view closes", async () => {
    const { refetch, unmount } = follow();
    await opened();

    deliver({ type: "telemetry", printer_id: 5 });
    unmount();

    await wait(CADENCE * 2);
    expect(refetch).not.toHaveBeenCalled();
  });

  it("keeps its cadence after the clock is set back", async () => {
    const { refetch } = follow();
    await opened();
    const setBack = Date.now() - 7_200_000;
    const clock = vi.spyOn(Date, "now").mockReturnValue(setBack);
    try {
      deliver({ type: "telemetry", printer_id: 5 });

      await waitFor(() => expect(refetch).toHaveBeenCalledTimes(1));
    } finally {
      clock.mockRestore();
    }
  });

  it("follows nothing while disabled", async () => {
    const factory = vi.fn<() => Promise<EventSocket>>(async () => socket);
    setEventSocketFactory(factory);

    follow(false);
    await wait(10);

    expect(factory).not.toHaveBeenCalled();
  });
});
