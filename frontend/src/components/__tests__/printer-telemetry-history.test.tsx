/** A shared telemetry view uses the selected history bounds and printer authority. */

import "@testing-library/jest-dom/vitest";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { PrinterTelemetryHistory, TelemetryTooltip } from "@/components/printer-telemetry-history";
import type { TelemetrySeries } from "@/lib/api/analytics";
import { aPrintJob } from "@/test-support/factories";
import { json, renderApp } from "@/test-support/render";

const path = "/api/v1/analytics/series";
const disabled = { status: "unavailable", reason: "disabled" };
const FROM = "2026-03-01T10:00:00Z";
const TO = "2026-03-01T10:30:00Z";
const ZOOMED = `/printers/5?tab=telemetry&from=${encodeURIComponent(FROM)}&to=${encodeURIComponent(TO)}`;
const minute = (value: number) => new Date(Date.parse(FROM) + value * 60_000).toISOString();

function history(override: Partial<TelemetrySeries> = {}): TelemetrySeries {
  return {
    step: "15m",
    tier: "1m",
    from: FROM,
    to: TO,
    tz: "UTC",
    t: [minute(0), minute(15)],
    series: {
      nozzle: {
        kind: "gauge",
        unit: "celsius",
        avg: [210, null],
        min: [205, null],
        max: [215, null],
        n: [3, 0],
      },
      bed: {
        kind: "gauge",
        unit: "celsius",
        avg: [60.25, 61],
        min: [59, 60],
        max: [61, 62],
        n: [3, 3],
      },
      nozzle_target: { kind: "setpoint", unit: "celsius", last: [215, 215], n: [1, 1] },
      bed_target: { kind: "setpoint", unit: "celsius", last: [null, null], n: [0, 0] },
      fan: { kind: "last", unit: "percent", last: [40, 80], n: [3, 3] },
    },
    coverage: [
      { received: 3, expected: 3 },
      { received: 2, expected: 3 },
    ],
    partial_last: true,
    gaps: [
      { from: minute(5), to: minute(10), reason: "offline" },
      { from: minute(20), to: minute(25), reason: "retention" },
    ],
    state: [
      { printer_id: 5, starts_at: minute(0), ends_at: minute(6), state: "printing" },
      { printer_id: 5, starts_at: minute(6), ends_at: minute(12), state: "paused" },
      { printer_id: 5, starts_at: minute(12), ends_at: minute(18), state: "idle" },
      { printer_id: 5, starts_at: minute(18), ends_at: minute(24), state: "offline" },
      { printer_id: 5, starts_at: minute(24), ends_at: minute(30), state: null },
    ],
    retention_from: null,
    as_of: TO,
    job: null,
    ...override,
  };
}

function seriesQuery(requests: () => { url: string }[]) {
  const request = requests()
    .filter((item) => item.url.startsWith(path))
    .at(-1);
  return new URL(request?.url ?? "", "http://localhost").searchParams;
}

describe("PrinterTelemetryHistory", () => {
  it("shows a speed override above 100% alongside part cooling", async () => {
    const data = history();
    data.series.speed = { kind: "last", unit: "percent", last: [166, null], n: [2, 0] };
    const { requests } = renderApp(<PrinterTelemetryHistory printerId={5} />, {
      at: ZOOMED,
      routes: { [`GET ${path}`]: json(data) },
    });

    await screen.findByRole("button", { name: "View data table" });
    expect(seriesQuery(requests).get("series")?.split(",")).toContain("speed");
    const graph = within(screen.getByRole("figure", { name: /Fan.*Print speed override/ }));
    expect(graph.getByText("166%")).toBeVisible();
    expect(graph.getByText("80%")).toBeVisible();
    await userEvent.click(screen.getByRole("button", { name: "View data table" }));
    const table = within(screen.getByRole("table", { name: "Telemetry data" }));
    expect(table.getByRole("columnheader", { name: "Print speed override (%)" })).toBeVisible();
    expect(table.getByRole("cell", { name: "166" })).toBeVisible();
  });

  it("keeps a zero speed override without a fan", async () => {
    const data = history({
      series: { speed: { kind: "last", unit: "percent", last: [124, 0], n: [1, 1] } },
    });
    renderApp(<PrinterTelemetryHistory printerId={5} />, {
      at: ZOOMED,
      routes: { [`GET ${path}`]: json(data) },
    });

    const graph = within(await screen.findByRole("figure", { name: "Print speed override" }));
    expect(graph.getByText("0%")).toBeVisible();
    expect(graph.queryByText("Fan")).toBeNull();
    expect(screen.queryByText("No fan readings in this period.")).toBeNull();
  });

  it("hides unreported speed readings", async () => {
    const data = history();
    data.series.speed = { kind: "last", unit: "percent", last: [null, null], n: [0, 0] };
    renderApp(<PrinterTelemetryHistory printerId={5} />, {
      at: ZOOMED,
      routes: { [`GET ${path}`]: json(data) },
    });

    await userEvent.click(await screen.findByRole("button", { name: "View data table" }));
    expect(screen.getByRole("figure", { name: "Fan" })).toBeVisible();
    expect(screen.queryByText(/Print speed override/)).toBeNull();
  });

  it("requests the selected print range", async () => {
    const { requests } = renderApp(<PrinterTelemetryHistory printerId={5} />, {
      at: "/printers/5?tab=telemetry&job=41",
      routes: { [`GET ${path}`]: json(disabled) },
    });

    await waitFor(() => {
      const request = requests().find((item) => item.url.startsWith(path));
      expect(request).toBeDefined();
      const query = new URL(request?.url ?? "", "http://localhost").searchParams;
      expect(query.get("printer_id")).toBe("5");
      expect(query.get("job_id")).toBe("41");
      expect(query.has("from")).toBe(false);
      expect(query.has("to")).toBe(false);
    });
  });

  it("requests the zoom in the shared URL", async () => {
    const { requests } = renderApp(<PrinterTelemetryHistory printerId={5} />, {
      at: "/printers/5?tab=telemetry&from=2026-03-01T10%3A05%3A00Z&to=2026-03-01T10%3A10%3A00Z",
      routes: { [`GET ${path}`]: json(disabled) },
    });

    await waitFor(() => {
      const request = requests().find((item) => item.url.startsWith(path));
      expect(request).toBeDefined();
      const query = new URL(request?.url ?? "", "http://localhost").searchParams;
      expect(query.get("from")).toBe("2026-03-01T10:05:00Z");
      expect(query.get("to")).toBe("2026-03-01T10:10:00Z");
    });
  });

  it("explains when history is unavailable", async () => {
    renderApp(<PrinterTelemetryHistory printerId={5} />, {
      routes: { [`GET ${path}`]: json(disabled) },
    });

    expect(await screen.findByText("Telemetry history is unavailable.")).toBeVisible();
  });

  it("tabulates every bucket with its coverage", async () => {
    renderApp(<PrinterTelemetryHistory printerId={5} />, {
      at: ZOOMED,
      routes: { [`GET ${path}`]: json(history()) },
    });

    await userEvent.click(await screen.findByRole("button", { name: "View data table" }));

    const table = screen.getByRole("table", { name: "Telemetry data" });
    const [, first, second] = within(table).getAllByRole("row");
    expect(
      within(first)
        .getAllByRole("cell")
        .map((cell) => cell.textContent),
    ).toEqual(["210", "60.3", "—", "215", "—", "40", "3/3"]);
    expect(
      within(second)
        .getAllByRole("cell")
        .map((cell) => cell.textContent),
    ).toEqual(["—", "61", "—", "215", "—", "80", "2/3"]);
    expect(screen.getByText("Hotend target")).toBeVisible();
    expect(screen.queryByText("Bed target", { selector: "figcaption span" })).toBeNull();
  });

  it("names each printer state", async () => {
    renderApp(<PrinterTelemetryHistory printerId={5} />, {
      at: ZOOMED,
      routes: { [`GET ${path}`]: json(history()) },
    });

    const states = within(await screen.findByRole("figure", { name: "Printer state" }));
    for (const state of ["printing", "paused", "idle", "offline", "No data"])
      expect(states.getByText(new RegExp(`^${state} · `))).toBeInTheDocument();
  });

  it("names why data is missing", async () => {
    renderApp(<PrinterTelemetryHistory printerId={5} />, {
      at: ZOOMED,
      routes: { [`GET ${path}`]: json(history()) },
    });

    expect(await screen.findByText("Offline · Data removed by retention")).toBeVisible();
  });

  it("summarizes the samples of one print", async () => {
    renderApp(<PrinterTelemetryHistory printerId={5} />, {
      at: "/printers/5?tab=telemetry&job=41",
      routes: {
        [`GET ${path}`]: json(
          history({
            gaps: [],
            job: {
              id: 41,
              started_at: minute(1),
              finished_at: minute(29),
              summary: {
                samples: 120,
                missed_samples: 4,
                nozzle_peak_c: 216.4,
                nozzle_mean_c: 210,
                bed_peak_c: null,
                bed_mean_c: null,
                chamber_peak_c: null,
                chamber_mean_c: null,
                nozzle_heatup_seconds: null,
                bed_heatup_seconds: null,
              },
            },
          }),
        ),
      },
    });

    const samples = await screen.findByText("Samples");
    expect(samples.nextElementSibling).toHaveTextContent("120");
    expect(screen.getByText("Missing samples").nextElementSibling).toHaveTextContent("4");
    expect(screen.getByText("Hotend peak (°C)").nextElementSibling).toHaveTextContent("216.4");
    expect(screen.getByText("Bed peak (°C)").nextElementSibling).toHaveTextContent("—");
    const range = screen.getByRole("radiogroup", { name: "Range" });
    expect(within(range).getByRole("radio", { name: "This print" })).toBeChecked();
  });

  it("links the runs that start or finish inside the range", async () => {
    renderApp(
      <PrinterTelemetryHistory
        printerId={5}
        jobs={[
          aPrintJob({ id: 7, printer_id: 5, started_at: minute(2), finished_at: minute(40) }),
          aPrintJob({ id: 8, printer_id: 5, started_at: minute(-60), finished_at: minute(-30) }),
        ]}
      />,
      { at: ZOOMED, routes: { [`GET ${path}`]: json(history()) } },
    );

    const run = await screen.findByRole("link", { name: /^Run #7 · Started / });
    expect(run).toHaveAttribute("href", "/printers/5?tab=telemetry&job=7");
    expect(run).not.toHaveTextContent("Finished");
    expect(screen.queryByRole("link", { name: /^Run #8/ })).toBeNull();
  });

  it("offers the steps the range supports", async () => {
    const { requests } = renderApp(<PrinterTelemetryHistory printerId={5} />, {
      at: ZOOMED,
      routes: { [`GET ${path}`]: json(history()) },
    });
    const step = screen.getByRole("combobox", { name: "Step" });
    await screen.findByRole("button", { name: "View data table" });

    expect(
      within(step)
        .getAllByRole("option")
        .map((option) => option.textContent),
    ).toEqual(["Auto", "5s", "15s", "30s", "1m"]);
    await userEvent.selectOptions(step, "1m");

    await waitFor(() => expect(seriesQuery(requests).get("step")).toBe("1m"));
  });

  it("returns from a zoom to the preset range", async () => {
    const { requests } = renderApp(<PrinterTelemetryHistory printerId={5} />, {
      at: ZOOMED,
      routes: { [`GET ${path}`]: json(history()) },
    });

    const range = screen.getByRole("radiogroup", { name: "Range" });
    // A zoom is none of the preset windows.
    expect(within(range).queryByRole("radio", { checked: true })).toBeNull();

    await userEvent.click(await screen.findByRole("button", { name: "Reset zoom" }));

    await waitFor(() => expect(seriesQuery(requests).has("from")).toBe(true));
    expect(seriesQuery(requests).get("from")).not.toBe(FROM);
    expect(screen.queryByRole("button", { name: "Reset zoom" })).toBeNull();
    expect(within(range).getByRole("radio", { name: "15m" })).toBeChecked();
  });

  it("reads each series' latest value in its legend", async () => {
    renderApp(<PrinterTelemetryHistory printerId={5} />, {
      at: ZOOMED,
      routes: { [`GET ${path}`]: json(history()) },
    });

    const temperatures = await screen.findByRole("figure", { name: "Temperatures" });
    // The hotend's last bucket is empty, so its legend keeps the newest reading.
    expect(within(temperatures).getByText("Hotend").nextElementSibling).toHaveTextContent("210 °C");
    expect(within(temperatures).getByText("Bed").nextElementSibling).toHaveTextContent("61 °C");
    expect(within(temperatures).getByText("Hotend target").nextElementSibling).toHaveTextContent(
      "215 °C",
    );
    // A target the printer never set has no legend entry.
    expect(within(temperatures).queryByText("Bed target")).toBeNull();
    const fan = screen.getByRole("figure", { name: "Fan" });
    expect(within(fan).getByText("Fan").nextElementSibling).toHaveTextContent("80%");
  });

  it("switches from a preset to the active print", async () => {
    const { requests } = renderApp(
      <PrinterTelemetryHistory
        printerId={5}
        jobs={[aPrintJob({ id: 9, printer_id: 5, state: "printing", started_at: minute(0) })]}
      />,
      { at: "/printers/5?tab=telemetry", routes: { [`GET ${path}`]: json(disabled) } },
    );
    const range = screen.getByRole("radiogroup", { name: "Range" });
    expect(within(range).getByRole("radio", { name: "15m" })).toBeChecked();

    await userEvent.click(within(range).getByRole("radio", { name: "6h" }));
    await waitFor(() => {
      const query = seriesQuery(requests);
      expect(
        Date.parse(query.get("to") ?? "") - Date.parse(query.get("from") ?? ""),
      ).toBeGreaterThan(5 * 3_600_000);
    });
    await userEvent.click(within(range).getByRole("radio", { name: "This print" }));

    await waitFor(() => expect(seriesQuery(requests).get("job_id")).toBe("9"));
  });

  it("retries a history that failed to load", async () => {
    const { route } = renderApp(<PrinterTelemetryHistory printerId={5} />, {
      at: ZOOMED,
      routes: { [`GET ${path}`]: json({ detail: "engine_unavailable" }, 503) },
    });
    // The localized sentence with the code, not the raw "[503] engine_unavailable".
    expect(
      await screen.findByText(
        "The server had a problem. Try again in a moment. Error: engine_unavailable",
      ),
    ).toBeVisible();
    await screen.findByRole("button", { name: "Retry" });
    route({ [`GET ${path}`]: json(disabled) });

    await userEvent.click(screen.getByRole("button", { name: "Retry" }));

    expect(await screen.findByText("Telemetry history is unavailable.")).toBeVisible();
  });

  it("says so when the period has no fan readings", async () => {
    const base = history();
    renderApp(<PrinterTelemetryHistory printerId={5} />, {
      at: ZOOMED,
      routes: {
        [`GET ${path}`]: json(
          history({
            series: {
              ...base.series,
              fan: { kind: "last", unit: "percent", last: [null, null], n: [0, 0] },
            },
          }),
        ),
      },
    });

    const fan = within(await screen.findByRole("figure", { name: "Fan" }));
    expect(fan.getByText("No fan readings in this period.")).toBeVisible();
  });

  it("totals the time spent in each state the period shows", async () => {
    renderApp(<PrinterTelemetryHistory printerId={5} />, {
      at: ZOOMED,
      routes: {
        [`GET ${path}`]: json(
          history({
            state: [
              { printer_id: 5, starts_at: minute(0), ends_at: minute(10), state: "printing" },
              { printer_id: 5, starts_at: minute(10), ends_at: minute(30), state: "idle" },
            ],
          }),
        ),
      },
    });

    await screen.findByRole("figure", { name: "Printer state" });
    expect(
      within(screen.getByRole("figure", { name: "Printer state" })).getByText(
        (_, element) => element?.tagName === "FIGCAPTION",
      ),
    ).toHaveTextContent(/^printing10 minidle20 min$/);
  });

  describe("the state time of one print", () => {
    const states: TelemetrySeries["state"] = [
      { printer_id: 5, starts_at: minute(0), ends_at: minute(8), state: "printing" },
      { printer_id: 5, starts_at: minute(8), ends_at: minute(12), state: "idle" },
    ];

    async function openPrint(finished_at: string | null) {
      renderApp(<PrinterTelemetryHistory printerId={5} />, {
        at: "/printers/5?tab=telemetry&job=41",
        routes: {
          [`GET ${path}`]: json(
            history({
              gaps: [],
              state: states,
              job: { id: 41, started_at: minute(5), finished_at, summary: null },
            }),
          ),
        },
      });
      return within(await screen.findByRole("figure", { name: "Printer state" }));
    }

    it("leaves out the preparation before the print started", async () => {
      const state = await openPrint(new Date(Date.parse(minute(5)) + 65_000).toISOString());

      expect(state.getByText((_, element) => element?.tagName === "FIGCAPTION")).toHaveTextContent(
        /^This print\s*printing\s*1m 5s$/,
      );
      expect(state.getAllByRole("listitem")).toHaveLength(1);
      expect(state.getByRole("listitem")).toHaveTextContent(/printing · .*10:05.*10:06/);
    });

    it("counts up to now while the print runs", async () => {
      const state = await openPrint(null);

      expect(state.getByText((_, element) => element?.tagName === "FIGCAPTION")).toHaveTextContent(
        /printing\s*3m 0s\s*idle\s*4m 0s$/,
      );
    });
  });

  it("reads each sensor once in the tooltip, beside its target", () => {
    const at = Date.parse(FROM);
    render(
      <TelemetryTooltip
        active
        label={at}
        temperature
        formatTime={new Intl.DateTimeFormat("en", { timeZone: "UTC", timeStyle: "short" })}
        points={[
          {
            at,
            state: "printing",
            end: at + 30_000,
            coverage: { received: 6, expected: 6 },
            nozzle: 25,
            bed: 24.5,
            chamber: null,
            nozzleBand: [25, 25],
            bedBand: [24, 25],
            chamberBand: null,
            fan: null,
            speed: null,
            nozzleTarget: 0,
            bedTarget: null,
          },
        ]}
      />,
    );

    expect(screen.getByText(/^printing · Coverage 6\/6$/)).toBeInTheDocument();
    expect(screen.getAllByText("Hotend")).toHaveLength(1);
    expect(screen.getByText("Hotend").nextElementSibling).toHaveTextContent(/^25 °C$/);
    expect(screen.getByText("target 0 °C")).toBeInTheDocument();
    expect(screen.getByText("Bed").nextElementSibling).toHaveTextContent(/^24\.5 °C$/);
    expect(screen.getByText("24–25")).toBeInTheDocument();
    expect(screen.queryByText("Chamber")).toBeNull();
  });
});
