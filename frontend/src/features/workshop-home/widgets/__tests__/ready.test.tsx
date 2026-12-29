/** Home shows five Models that can start now, never one that needs a check, and links to the rest. */
import "@testing-library/jest-dom/vitest";
import { screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { ReadyToPrintWidget } from "@/features/workshop-home/widgets/ready";
import { aModelListItem, aPrintableModel, aPrintablePage } from "@/test-support/factories";
import { json, memberSession, renderApp } from "@/test-support/render";
import type { PrintablePage } from "@/types/printable";

const ROUTE = "GET /api/v1/models/browse/printable";

function renderWidget(page: PrintablePage) {
  return renderApp(<ReadyToPrintWidget />, {
    auth: memberSession({ verified: true }),
    routes: { [ROUTE]: () => json(page) },
  });
}
function printable(id: number, override?: Parameters<typeof aPrintableModel>[0]) {
  return aPrintableModel({ model: aModelListItem({ id, name: `Part ${id}` }), ...override });
}

describe("ReadyToPrintWidget", () => {
  it("lists the first five Models that can start now", async () => {
    renderWidget(
      aPrintablePage([
        printable(1, { reasons: ["weight_unknown"] }),
        ...[2, 3, 4, 5, 6, 7].map((id) => printable(id)),
      ]),
    );
    const rows = await screen.findAllByRole("listitem");
    expect(rows.map((row) => within(row).getByRole("link").getAttribute("href"))).toEqual(
      [2, 3, 4, 5, 6].map((id) => `/models/${id}`),
    );
    expect(rows[0]).toHaveTextContent("Voron · 1h 30m · 34g");
  });

  it("links to the full list in the Library", async () => {
    renderWidget(aPrintablePage([printable(1)]));
    expect(screen.getByRole("link", { name: "Open the full list" })).toHaveAttribute(
      "href",
      "/?v=models&ready=any",
    );
    await screen.findByText("Part 1");
  });

  it("says why nothing is ready", async () => {
    renderWidget(aPrintablePage([], { nothing: "no_free_printer" }));
    expect(await screen.findByText("No printer is free")).toBeVisible();
  });

  it("offers a retry when the read fails", async () => {
    renderApp(<ReadyToPrintWidget />, {
      auth: memberSession({ verified: true }),
      routes: { [ROUTE]: json({ detail: "forbidden" }, 403) },
    });
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Could not check what is ready to print.",
    );
    expect(screen.getByRole("button", { name: "Retry" })).toBeEnabled();
  });
});
