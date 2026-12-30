/** The address on a printer's label opens that printer's bed, and no other address does. */
import "@testing-library/jest-dom/vitest";
import { screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import PrinterBedRoute from "@/pages/printer-bed";
import { json, renderApp } from "@/test-support/render";

const open = (at: string) =>
  renderApp(<PrinterBedRoute />, {
    at,
    routePath: "/printers/:id/bed",
    routes: { "GET /api/v1/printers/8": json({ detail: "printer_not_found" }, 404) },
  });

describe("PrinterBedRoute", () => {
  it("reads the printer of its address", async () => {
    const { requests } = open("/printers/8/bed");

    expect(
      await screen.findByRole("heading", { name: "This printer is no longer in PrintStash" }),
    ).toBeVisible();
    expect(requests()).toContainEqual({ method: "GET", url: "/api/v1/printers/8", body: "" });
  });

  it.each(["0", "8x", "-1", "1e3"])("asks nothing for the printer %s", async (id) => {
    const { requests } = open(`/printers/${id}/bed`);

    expect(await screen.findByRole("heading", { name: "Page not found" })).toBeVisible();
    expect(requests().filter(({ url }) => url.includes("/printers"))).toEqual([]);
  });
});
