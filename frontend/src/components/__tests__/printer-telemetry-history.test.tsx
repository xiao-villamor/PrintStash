/** A shared telemetry view uses the selected history bounds and printer authority. */

import { screen, waitFor } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { PrinterTelemetryHistory } from "@/components/printer-telemetry-history";
import { json, renderApp } from "@/test-support/render";

const path = "/api/v1/analytics/series";
const disabled = { status: "unavailable", reason: "disabled" };

describe("PrinterTelemetryHistory", () => {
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
});
