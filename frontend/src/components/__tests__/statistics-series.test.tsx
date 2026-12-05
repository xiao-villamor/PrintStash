/** Shared statistics ranges keep all measures on the same calendar and filters. */

import { waitFor } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { StatisticsSeries } from "@/components/statistics-series";
import { json, renderApp } from "@/test-support/render";

describe("StatisticsSeries", () => {
  it("applies the shared calendar filters to every business metric", async () => {
    const prefix = "/api/v1/analytics/metrics/";
    const { requests } = renderApp(<StatisticsSeries stats={undefined} />, {
      at: "/statistics?tab=series&range=7d&step=week&printer=2&collection=3&material=PLA",
      routes: { [`GET ${prefix}`]: json({ rows: [] }) },
    });

    await waitFor(() => {
      const urls = requests().filter(({ url }) => url.startsWith(prefix));
      expect(urls).toHaveLength(4);
      for (const { url } of urls) {
        const query = new URL(url, "http://localhost").searchParams;
        expect(query.get("step")).toBe("week");
        expect(query.get("printer_id")).toBe("2");
        expect(query.get("collection_id")).toBe("3");
        expect(query.get("material_type")).toBe("PLA");
      }
    });
  });
});
