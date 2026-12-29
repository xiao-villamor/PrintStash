/** The history read before the event subscription is not the last word on a print. */
import "@testing-library/jest-dom/vitest";
import { act, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { usePrinterResources } from "../../queries";
import { setEventSocketFactory, type EventSocket } from "@/lib/events";
import { aPrinter, aPrintJob } from "@/test-support/factories";
import { json, renderApp } from "@/test-support/render";

class Socket implements EventSocket {
  onopen: (() => void) | null = null;
  onclose: (() => void) | null = null;
  onmessage: ((event: { data: string }) => void) | null = null;
  send() {}
  close() {}
}

function History() {
  const { jobs } = usePrinterResources(4, undefined, {
    inspection: null,
    photographsFinish: false,
  });
  return <output aria-label="History">{jobs.map((job) => job.state).join(",")}</output>;
}

afterEach(() => vi.unstubAllGlobals());

describe("printer history after an event resync", () => {
  it("shows a print that ended after the first read but before the subscription", async () => {
    const opened = Promise.withResolvers<EventSocket>();
    setEventSocketFactory(() => opened.promise);
    let state: "printing" | "completed" = "printing";
    renderApp(<History />, {
      routes: {
        "GET /api/v1/printers/4": json(aPrinter({ id: 4 })),
        "GET /api/v1/printers/4/files": json([]),
        "GET /api/v1/printers/4/jobs": () => json([aPrintJob({ state })]),
      },
    });
    const history = await screen.findByRole("status", { name: "History" });
    await waitFor(() => expect(history).toHaveTextContent("printing"));

    state = "completed";
    const socket = new Socket();
    await act(async () => opened.resolve(socket));
    act(() => socket.onmessage?.({ data: JSON.stringify({ type: "resync" }) }));

    await waitFor(() => expect(history).toHaveTextContent("completed"));
  });
});
