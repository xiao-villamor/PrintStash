/**
 * A grid of Models refreshes when a thumbnail it is showing a placeholder for
 * lands, so a fresh upload's preview appears without a reload.
 *
 * Only Models still missing a thumbnail are followed, and no more than
 * `MAX_FOLLOWED` of them: the server caps subscriptions per socket, and a
 * card that already has its preview has nothing to wait for. A thumbnail that
 * merely started, or a different kind, is not an arrival.
 */
import { NO_PREVIEWS } from "@/types/previews";
import { renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { clearLogin, storeLogin } from "@/lib/auth-store";
import { setEventSocketFactory, type EventSocket } from "@/lib/events";
import {
  ARRIVAL_COALESCE_MS,
  MAX_FOLLOWED,
  useThumbnailArrivals,
} from "@/lib/use-thumbnail-arrivals";

class FakeSocket implements EventSocket {
  onopen: (() => void) | null = null;
  onclose: (() => void) | null = null;
  onmessage: ((event: { data: string }) => void) | null = null;
  send = vi.fn<(data: string) => void>();
  close = vi.fn<() => void>();

  subscriptions(): string[] {
    return this.send.mock.calls
      .map(([data]) => data)
      .filter((data) => data.includes("subscribe") && !data.includes("unsubscribe"));
  }
}

let socket: FakeSocket;

function card(id: number, thumbnail: string | null = null) {
  return { id, thumbnail_url: thumbnail, previews: NO_PREVIEWS };
}

async function opened(): Promise<void> {
  await waitFor(() => expect(socket.onmessage).not.toBeNull());
  socket.onopen?.();
}

/** Wait out the coalescing window, so an arrival that was coming has come. */
async function settled(): Promise<void> {
  await new Promise((resolve) => setTimeout(resolve, ARRIVAL_COALESCE_MS + 50));
}

function deliver(frame: { type: string; model_id?: number; kind?: string; state?: string }) {
  socket.onmessage?.({ data: JSON.stringify({ file_id: 1, ...frame }) });
}

beforeEach(() => {
  storeLogin("", { id: 7, username: "maker", email: null, is_superuser: false });
  socket = new FakeSocket();
  setEventSocketFactory(async () => socket);
});

afterEach(() => clearLogin());

describe("useThumbnailArrivals", () => {
  it("follows only the Models still waiting for a thumbnail", async () => {
    renderHook(() =>
      useThumbnailArrivals([card(1), card(2, "/api/v1/files/9/thumbnail")], vi.fn()),
    );
    await opened();

    expect(socket.subscriptions()).toEqual([JSON.stringify({ subscribe: "model:1" })]);
  });

  it("follows no more than the server allows", async () => {
    const many = Array.from({ length: MAX_FOLLOWED + 5 }, (_, index) => card(index + 1));
    renderHook(() => useThumbnailArrivals(many, vi.fn()));
    await opened();

    expect(socket.subscriptions()).toHaveLength(MAX_FOLLOWED);
  });

  it("counts a repeated Model only once towards the limit", async () => {
    const models = Array.from({ length: MAX_FOLLOWED }, (_, index) => card(index + 1));
    renderHook(() => useThumbnailArrivals([card(1), ...models], vi.fn()));
    await opened();

    expect(socket.subscriptions()).toEqual(
      models.map(({ id }) => JSON.stringify({ subscribe: `model:${id}` })),
    );
  });

  it("opens no socket when every card has its preview", async () => {
    const factory = vi.fn<() => Promise<EventSocket>>(async () => socket);
    setEventSocketFactory(factory);

    renderHook(() => useThumbnailArrivals([card(1, "/api/v1/files/1/thumbnail")], vi.fn()));
    await new Promise((resolve) => setTimeout(resolve, 10));

    expect(factory).not.toHaveBeenCalled();
  });

  it.each(["ready", "skipped"])("refreshes when a thumbnail is %s", async (state) => {
    const onArrival = vi.fn<() => void>();
    renderHook(() => useThumbnailArrivals([card(1)], onArrival));
    await opened();

    deliver({ type: "derivative", model_id: 1, kind: "thumbnail", state });

    await waitFor(() => expect(onArrival).toHaveBeenCalledTimes(1));
  });

  it.each([
    { label: "a thumbnail that only started", kind: "thumbnail", state: "running" },
    { label: "another kind", kind: "metadata", state: "ready" },
  ])("ignores $label", async ({ kind, state }) => {
    const onArrival = vi.fn<() => void>();
    renderHook(() => useThumbnailArrivals([card(1)], onArrival));
    await opened();

    deliver({ type: "derivative", model_id: 1, kind, state });

    await settled();
    expect(onArrival).not.toHaveBeenCalled();
  });

  it("refreshes all followed Models after a reconnect", async () => {
    const onArrival = vi.fn<(ids: readonly number[]) => void>();
    renderHook(() => useThumbnailArrivals([card(1), card(2)], onArrival));
    await opened();

    deliver({ type: "resync" });

    await waitFor(() => expect(onArrival).toHaveBeenCalledExactlyOnceWith([1, 2]));
  });

  it("refreshes once the server confirms it follows the Model", async () => {
    // A thumbnail that landed between the list read and the subscription was
    // announced to nobody; the confirmation is the cue to look again.
    const onArrival = vi.fn<() => void>();
    renderHook(() => useThumbnailArrivals([card(1)], onArrival));
    await opened();

    socket.onmessage?.({ data: JSON.stringify({ type: "subscribed", channel: "model:1" }) });

    await waitFor(() => expect(onArrival).toHaveBeenCalledTimes(1));
  });

  it("refreshes a page of placeholders once for its burst of confirmations", async () => {
    // Every followed Model is acknowledged; a refresh per acknowledgement
    // would refetch every list query once per placeholder on the page.
    const onArrival = vi.fn<() => void>();
    renderHook(() => useThumbnailArrivals([card(1), card(2), card(3)], onArrival));
    await opened();

    for (const id of [1, 2, 3]) {
      socket.onmessage?.({ data: JSON.stringify({ type: "subscribed", channel: `model:${id}` }) });
    }

    await settled();
    expect(onArrival).toHaveBeenCalledTimes(1);
  });

  it("checks the followed window on the first staggered confirmation", async () => {
    const models = Array.from({ length: MAX_FOLLOWED + 1 }, (_, index) => card(index + 1));
    const refresh = vi.fn<(ids: readonly number[]) => void>();
    renderHook(() => useThumbnailArrivals(models, refresh));
    await opened();

    socket.onmessage?.({ data: JSON.stringify({ type: "subscribed", channel: "model:1" }) });

    await waitFor(() =>
      expect(refresh).toHaveBeenCalledExactlyOnceWith(
        models.slice(0, MAX_FOLLOWED).map(({ id }) => id),
      ),
    );
  });

  it("ignores the confirmation for a Model it does not show", async () => {
    const onArrival = vi.fn<() => void>();
    renderHook(() => useThumbnailArrivals([card(1)], onArrival));
    await opened();

    socket.onmessage?.({ data: JSON.stringify({ type: "subscribed", channel: "model:2" }) });

    await settled();
    expect(onArrival).not.toHaveBeenCalled();
  });

  it("groups only the Models behind a burst of notices", async () => {
    const refresh = vi.fn<(ids: readonly number[]) => void>();
    renderHook(() => useThumbnailArrivals([card(1), card(2), card(3)], refresh));
    await opened();
    deliver({ type: "derivative", kind: "thumbnail", model_id: 2, state: "ready" });
    deliver({ type: "derivative", kind: "previews", model_id: 2, state: "ready" });
    await settled();
    expect(refresh.mock.calls).toEqual([[[2]]]);
    deliver({ type: "resync" });
    await settled();
    expect(refresh).toHaveBeenLastCalledWith([1, 2, 3]);
  });

  it("drops a departed Model while keeping arrivals for Models still followed", async () => {
    const refresh = vi.fn<(ids: readonly number[]) => void>();
    const { rerender } = renderHook(({ models }) => useThumbnailArrivals(models, refresh), {
      initialProps: { models: [card(1), card(2)] },
    });
    await opened();
    deliver({ type: "derivative", kind: "thumbnail", model_id: 2, state: "ready" });
    deliver({ type: "derivative", kind: "thumbnail", model_id: 1, state: "ready" });
    rerender({ models: [card(1), card(3)] });
    await settled();
    expect(refresh.mock.calls).toEqual([[[1]]]);
  });

  it("does not resubscribe when the same page re-renders", async () => {
    const { rerender } = renderHook(({ models }) => useThumbnailArrivals(models, vi.fn()), {
      initialProps: { models: [card(1)] },
    });
    await opened();

    rerender({ models: [card(1)] });

    expect(socket.subscriptions()).toHaveLength(1);
  });

  it("releases a finished card before admitting the next waiting Model", async () => {
    const models = Array.from({ length: MAX_FOLLOWED + 1 }, (_, index) => card(index + 1));
    const { rerender } = renderHook((page) => useThumbnailArrivals(page, vi.fn()), {
      initialProps: models,
    });
    await opened();
    socket.send.mockClear();

    rerender([card(1, "/thumb"), ...models.slice(1)]);

    expect(socket.send.mock.calls).toEqual([
      [JSON.stringify({ unsubscribe: "model:1" })],
      [JSON.stringify({ subscribe: `model:${MAX_FOLLOWED + 1}` })],
    ]);
  });

  it("keeps the existing channels when waiting cards move", async () => {
    const { rerender } = renderHook((page) => useThumbnailArrivals(page, vi.fn()), {
      initialProps: [card(1), card(2)],
    });
    await opened();
    socket.send.mockClear();

    rerender([card(2), card(1)]);

    expect(socket.send).not.toHaveBeenCalled();
  });

  it("delivers a retained Model's pending arrival to the current callback", async () => {
    const previous = vi.fn<() => void>();
    const current = vi.fn<() => void>();
    const { rerender } = renderHook(({ page, refresh }) => useThumbnailArrivals(page, refresh), {
      initialProps: { page: [card(1), card(2)], refresh: previous },
    });
    await opened();

    deliver({ type: "derivative", model_id: 2, kind: "previews", state: "ready" });
    rerender({ page: [card(2), card(3)], refresh: current });

    await waitFor(() => expect(current).toHaveBeenCalledTimes(1));
    expect(previous).not.toHaveBeenCalled();
  });

  it.each(["replacement", "empty page", "unmount"])(
    "discards a pending arrival on %s",
    async (change) => {
      const refresh = vi.fn<() => void>();
      const { rerender, unmount } = renderHook((page) => useThumbnailArrivals(page, refresh), {
        initialProps: [card(1)],
      });
      await opened();
      socket.send.mockClear();

      deliver({ type: "derivative", model_id: 1, kind: "thumbnail", state: "ready" });
      if (change === "unmount") unmount();
      else rerender(change === "replacement" ? [card(2)] : []);

      await settled();
      expect(refresh).not.toHaveBeenCalled();
      expect(socket.send).toHaveBeenCalledWith(JSON.stringify({ unsubscribe: "model:1" }));
    },
  );
});
