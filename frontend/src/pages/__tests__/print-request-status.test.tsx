/*
 * The private page where somebody without an account follows their request.
 *
 * It shows where the request stands and the owner's answer, and nothing about
 * the owner. A deleted request reads the same as a wrong link.
 */

import "@testing-library/jest-dom/vitest";
import { screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import PrintRequestStatusPage from "@/pages/print-request-status";
import { json, renderApp } from "@/test-support/render";
import { aPublicPrintRequest } from "@/test-support/sharing";
import type { PublicPrintRequestRead } from "@/types/sharing";

function renderStatus(answer: Response) {
  return renderApp(<PrintRequestStatusPage />, {
    at: "/share/request/st",
    routePath: "/share/request/:token",
    routes: { "GET /api/v1/print-request-status/st": answer },
  });
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("PrintRequestStatusPage", () => {
  it.each([
    ["received", "Received"],
    ["accepted", "Accepted"],
    ["printing", "Printing"],
    ["ready", "Ready"],
  ] satisfies [PublicPrintRequestRead["status"], string][])(
    "marks %s as the current step",
    async (status, label) => {
      renderStatus(json(aPublicPrintRequest({ status })));
      await screen.findByRole("heading", { name: "Wall hook" });
      expect(screen.getByRole("listitem", { current: "step" })).toHaveTextContent(label);
    },
  );

  it("shows the owner's reason for declining", async () => {
    renderStatus(
      json(aPublicPrintRequest({ status: "declined", decline_message: "My printer is too small" })),
    );
    expect(await screen.findByText("Declined")).toBeVisible();
    expect(screen.getByText("My printer is too small")).toBeVisible();
    expect(screen.queryByRole("list")).toBeNull();
  });

  it("answers an unknown link without a retry", async () => {
    renderStatus(json({ detail: "print_request_not_found" }, 404));
    expect(await screen.findByText("Request unavailable")).toBeVisible();
    expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
  });
});
