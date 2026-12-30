/** A label opens its bed for somebody who has no account and never signed in. */
import "@testing-library/jest-dom/vitest";
import { screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import PrinterBedRoute from "@/pages/printer-bed";
import { json, renderApp } from "@/test-support/render";

describe("PrinterBedRoute", () => {
  it("reads the label of its address and nothing else", async () => {
    const { requests } = renderApp(<PrinterBedRoute />, {
      at: "/bed/k3y",
      routePath: "/bed/:token",
      routes: { "GET /api/v1/bed-labels/k3y": json({ detail: "not_found" }, 404) },
    });

    expect(
      await screen.findByRole("heading", { name: "This label no longer works" }),
    ).toBeVisible();
    expect(requests()).toEqual([{ method: "GET", url: "/api/v1/bed-labels/k3y", body: "" }]);
  });
});
