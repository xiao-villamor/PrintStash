/**
 * The panel on top of "Add printer".
 *
 * Opening it may only listen. Asking every address of a network is a click, and behind
 * Docker's bridge it is a click on a range the user has seen.
 */
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { DiscoveredPrinter, PrinterDiscovery } from "@/lib/api/printer-discovery";
import { setEventSocketFactory, type EventSocket } from "@/lib/events";
import { aDiscoveredPrinter, aPrinterDiscovery } from "@/test-support/factories";
import { json, memberSession, renderApp, type RenderAppOptions } from "@/test-support/render";

import { FoundCount, FoundCountNote, FoundPrinters } from "..";

const PATH = "/api/v1/printer-discovery";
const BRIDGED = { network_mode: "bridge", own_range: null } as const;

function renderPanel(discovery: PrinterDiscovery, options: RenderAppOptions = {}) {
  const onChoose = vi.fn<(printer: DiscoveredPrinter) => void>();
  const app = renderApp(<FoundPrinters onChoose={onChoose} />, {
    ...options,
    routes: {
      [`GET ${PATH}`]: () => json(discovery),
      [`POST ${PATH}/scan`]: () => json({ job_id: "job-1" }, 202),
      ...options.routes,
    },
  });
  const scans = () =>
    app
      .requestsWithMethod("POST")
      .filter(({ url }) => url === `${PATH}/scan`)
      .map(({ body }) => JSON.parse(body));
  return { ...app, onChoose, scans };
}

afterEach(() => setEventSocketFactory(() => new Promise(() => {})));

describe("FoundPrinters", () => {
  it("hands over the printer whose Add was pressed", async () => {
    const wanted = aDiscoveredPrinter({ id: 2, name: "prusa" });
    const { onChoose } = renderPanel(
      aPrinterDiscovery({ printers: [aDiscoveredPrinter(), wanted] }),
    );

    await userEvent.click(await screen.findByRole("button", { name: "Add prusa" }));

    expect(onChoose).toHaveBeenCalledExactlyOnceWith(wanted);
  });

  it("only listens when it opens", async () => {
    const { scans } = renderPanel(aPrinterDiscovery());

    await waitFor(() => expect(scans()).toEqual([{ listen_only: true }]));
  });

  it("starts nothing when it opens behind a bridge", async () => {
    const { scans } = renderPanel(aPrinterDiscovery(BRIDGED));

    expect(await screen.findByLabelText("Network range")).toBeVisible();
    expect(scans()).toEqual([]);
  });

  it("explains host networking behind a bridge", async () => {
    renderPanel(aPrinterDiscovery(BRIDGED));

    await screen.findByLabelText("Network range");
    expect(screen.getByRole("link", { name: "About host networking" })).toHaveAttribute(
      "href",
      expect.stringMatching(/docs\/deployment\.md#printer-discovery-and-host-networking$/),
    );
  });

  it("claims nothing before a search could run", async () => {
    renderPanel(
      aPrinterDiscovery({
        ...BRIDGED,
        detectors: [
          {
            method: "network_probe",
            outcome: "unavailable",
            reason: "no_range",
            finished_at: "2026-12-01T10:00:00Z",
          },
        ],
      }),
    );

    expect(await screen.findByLabelText("Network range")).toBeVisible();
    expect(screen.queryByText("No new printers found.")).toBeNull();
  });

  it("does not search again while a search is under way", async () => {
    const { scans } = renderPanel(aPrinterDiscovery({ active_job_id: "job-0" }));

    expect(await screen.findByText("Searching…")).toBeVisible();
    expect(scans()).toEqual([]);
  });

  it("asks every known address on request", async () => {
    const { scans } = renderPanel(
      aPrinterDiscovery({
        ...BRIDGED,
        settings: { ...aPrinterDiscovery().settings, ranges: ["10.0.0.0/24"] },
      }),
    );
    expect(await screen.findByText("Asks every address in 10.0.0.0/24.")).toBeVisible();

    await userEvent.click(screen.getByRole("button", { name: "Search network" }));

    expect(scans()).toEqual([{}]);
  });

  it("offers the range the browser came from for confirmation", async () => {
    const { scans } = renderPanel(
      aPrinterDiscovery({ ...BRIDGED, suggested_range: "192.168.7.0/24" }),
    );
    expect(await screen.findByLabelText("Network range")).toHaveValue("192.168.7.0/24");

    await userEvent.click(screen.getByRole("button", { name: "Search network" }));

    expect(scans()).toEqual([{ range: "192.168.7.0/24" }]);
  });

  it("explains a refused range", async () => {
    renderPanel(aPrinterDiscovery(BRIDGED), {
      routes: {
        [`POST ${PATH}/scan`]: () => json({ detail: "discovery_range_not_private" }, 422),
      },
    });
    await userEvent.type(await screen.findByLabelText("Network range"), "8.8.8.0/24{Enter}");

    expect(await screen.findByRole("alert")).toHaveTextContent("Only private home ranges");
    expect(screen.getByLabelText("Network range")).toHaveValue("8.8.8.0/24");
  });

  it("hides one printer", async () => {
    let discovery = aPrinterDiscovery({ printers: [aDiscoveredPrinter()] });
    const { requestsWithMethod } = renderPanel(discovery, {
      routes: {
        [`GET ${PATH}`]: () => json(discovery),
        [`PATCH ${PATH}/printers/1`]: () => {
          const hidden = aDiscoveredPrinter({ dismissed: true });
          discovery = aPrinterDiscovery({ printers: [hidden] });
          return json(hidden);
        },
      },
    });

    await userEvent.click(await screen.findByRole("button", { name: "Hide voron" }));

    await waitFor(() => expect(screen.queryByText("voron")).toBeNull());
    expect(requestsWithMethod("PATCH")[0]?.body).toBe(JSON.stringify({ dismissed: true }));
    await userEvent.click(screen.getByRole("button", { name: "Show hidden (1)" }));
    expect(screen.getByRole("button", { name: "Show voron again" })).toBeVisible();
  });

  it("shows a printer found while it is open", async () => {
    const socket: EventSocket = {
      onopen: null,
      onclose: null,
      onmessage: null,
      send: () => {},
      close: () => {},
    };
    setEventSocketFactory(async () => socket);
    let discovery = aPrinterDiscovery();
    renderPanel(discovery, { routes: { [`GET ${PATH}`]: () => json(discovery) } });
    expect(await screen.findByText("No new printers found.")).toBeVisible();
    await waitFor(() => expect(socket.onmessage).not.toBeNull());

    discovery = aPrinterDiscovery({ printers: [aDiscoveredPrinter()] });
    act(() =>
      socket.onmessage?.({
        data: JSON.stringify({
          type: "job",
          job_id: "job-1",
          kind: "printing.discover",
          state: "succeeded",
          progress: null,
          task_visible: false,
        }),
      }),
    );

    expect(await screen.findByText("voron")).toBeVisible();
  });

  it("recovers from a failed read", async () => {
    let answer = () => json({ detail: "boom" }, 500);
    renderPanel(aPrinterDiscovery(), { routes: { [`GET ${PATH}`]: () => answer() } });
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Found printers could not be loaded.");

    answer = () => json(aPrinterDiscovery({ printers: [aDiscoveredPrinter()] }));
    await userEvent.click(within(alert).getByRole("button", { name: "Retry" }));

    expect(await screen.findByText("voron")).toBeVisible();
  });

  it("disappears where the server turned discovery off", async () => {
    renderPanel(aPrinterDiscovery({ network_mode: "off" }));

    await waitFor(() => expect(screen.queryByText("Found on your network")).toBeNull());
  });
});

describe("FoundCount", () => {
  it("counts the printers that are not hidden", async () => {
    renderApp(<FoundCount onOpen={() => {}} />, {
      routes: {
        [`GET ${PATH}`]: () =>
          json(
            aPrinterDiscovery({
              printers: [aDiscoveredPrinter(), aDiscoveredPrinter({ id: 2, dismissed: true })],
            }),
          ),
      },
    });

    expect(await screen.findByRole("button")).toHaveTextContent("1 printer found nearby");
  });

  it("says nothing when every printer is added", async () => {
    const { requests } = renderApp(<FoundCountNote />, {
      routes: { [`GET ${PATH}`]: () => json(aPrinterDiscovery()) },
    });

    await waitFor(() => expect(requests().map(({ url }) => url)).toContain(PATH));
    expect(screen.queryByText(/found nearby/)).toBeNull();
  });

  it("asks nothing for a member", () => {
    const { requests } = renderApp(<FoundCount onOpen={() => {}} />, { auth: memberSession() });

    expect(requests()).toEqual([]);
  });
});
