/** An uploaded file's settings are missing because nobody read them yet, or for good. */
import { act, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { setEventSocketFactory, type EventSocket } from "@/lib/events";
import { useFileReading } from "../file-reading";
import { json, renderApp } from "@/test-support/render";
import type { DerivativeState } from "@/types";

class FakeSocket implements EventSocket {
  onopen: (() => void) | null = null;
  onclose: (() => void) | null = null;
  onmessage: ((event: { data: string }) => void) | null = null;
  send = vi.fn<(data: string) => void>();
  close = vi.fn<() => void>();
}
let socket: FakeSocket;
beforeEach(() => {
  socket = new FakeSocket();
  setEventSocketFactory(async () => socket);
});
const ROUTE = "GET /api/v1/files/7/derivatives";
const reading = (state: DerivativeState) => json([{ kind: "metadata", state }]);
function Probe({ fileId }: { fileId: number | null }) {
  return <p>{useFileReading(3, fileId) ? "reading" : "settled"}</p>;
}

describe("useFileReading", () => {
  it("asks nothing without a file", () => {
    const view = renderApp(<Probe fileId={null} />);

    expect(screen.getByText("settled")).toBeVisible();
    expect(view.requests()).toEqual([]);
  });
  it.each(["pending", "queued", "running"] as const)("is reading while %s", async (state) => {
    renderApp(<Probe fileId={7} />, { routes: { [ROUTE]: reading(state) } });

    expect(await screen.findByText("reading")).toBeVisible();
  });
  it.each(["ready", "failed", "skipped", "cancelled", "disabled"] as const)(
    "is settled when %s",
    async (state) => {
      const view = renderApp(<Probe fileId={7} />, { routes: { [ROUTE]: reading(state) } });
      await waitFor(() => expect(view.requests()).toHaveLength(1));

      expect(screen.getByText("settled")).toBeVisible();
    },
  );
  it("settles when the reading finishes", async () => {
    const view = renderApp(<Probe fileId={7} />, { routes: { [ROUTE]: reading("running") } });
    await screen.findByText("reading");
    await waitFor(() => expect(socket.onmessage).not.toBeNull());
    view.route({ [ROUTE]: reading("ready") });

    act(() =>
      socket.onmessage?.({
        data: JSON.stringify({
          type: "derivative",
          model_id: 3,
          file_id: 7,
          kind: "metadata",
          state: "ready",
        }),
      }),
    );

    expect(await screen.findByText("settled")).toBeVisible();
  });
  it("settles when the reading finished before its subscription took effect", async () => {
    const view = renderApp(<Probe fileId={7} />, { routes: { [ROUTE]: reading("pending") } });
    await screen.findByText("reading");
    await waitFor(() => expect(socket.onmessage).not.toBeNull());
    view.route({ [ROUTE]: reading("ready") });

    act(() =>
      socket.onmessage?.({ data: JSON.stringify({ type: "subscribed", channel: "model:3" }) }),
    );

    expect(await screen.findByText("settled")).toBeVisible();
  });
  it("keeps a finished reading when its subscription is acknowledged", async () => {
    const view = renderApp(<Probe fileId={7} />, { routes: { [ROUTE]: reading("ready") } });
    await waitFor(() => expect(view.requests()).toHaveLength(1));
    await waitFor(() => expect(view.client.isFetching()).toBe(0));
    await waitFor(() => expect(socket.onmessage).not.toBeNull());

    act(() =>
      socket.onmessage?.({ data: JSON.stringify({ type: "subscribed", channel: "model:3" }) }),
    );

    expect(view.client.isFetching()).toBe(0);
    expect(view.requests()).toHaveLength(1);
  });
});
