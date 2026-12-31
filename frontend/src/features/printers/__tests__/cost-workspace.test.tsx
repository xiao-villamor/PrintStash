/** One row of sections reaches every cost view, and the link says which one is open. */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { usePathname, useSearchParams } from "@/lib/navigation";
import { adminSession, json, memberSession, renderApp } from "@/test-support/render";
import { CostWorkspace } from "../cost-workspace";

function Address() {
  return <output aria-label="address">{`${usePathname()}?${useSearchParams()}`}</output>;
}

function renderCosts(search = "", auth = adminSession()) {
  const page = json({ items: [], next_cursor: null });
  return renderApp(
    <>
      <CostWorkspace currency="EUR" />
      <Address />
    </>,
    {
      at: `/statistics?tab=costs${search}`,
      auth,
      routes: {
        "GET /api/v1/cost-reports?": json({ detail: "unavailable" }, 503),
        "GET /api/v1/cost-lots?": page,
        "GET /api/v1/shipments?": page,
        "GET /api/v1/expense-items?": page,
        "GET /api/v1/expense-periods?": page,
      },
    },
  );
}

const tabs = () => within(screen.getByRole("tablist", { name: "Costs" }));

describe("CostWorkspace", () => {
  it("lists the report's views beside the ledgers", () => {
    renderCosts();

    expect(
      tabs()
        .getAllByRole("tab")
        .map((tab) => tab.textContent),
    ).toEqual([
      "Summary",
      "Prints",
      "Trends",
      "Records",
      "Production lots",
      "Shipments",
      "Expenses",
    ]);
  });

  it.each([
    ["", "Summary"],
    ["&view=reports", "Summary"],
    ["&report=prints", "Prints"],
    ["&view=reports&report=trends", "Trends"],
    ["&view=expenses&report=trends", "Expenses"],
    ["&view=unknown", "Summary"],
  ])("opens the link %j on %s", (search, name) => {
    renderCosts(search);

    expect(tabs().getByRole("tab", { selected: true })).toHaveTextContent(name);
  });

  it("goes from a ledger straight to a report view", async () => {
    const user = userEvent.setup();
    renderCosts("&view=lots&lot=4&currency=EUR");

    await user.click(tabs().getByRole("tab", { name: "Prints" }));

    await waitFor(() => expect(tabs().getByRole("tab", { name: "Prints" })).toHaveFocus());
    expect(screen.getByRole("status", { name: "address" })).toHaveTextContent(
      "/statistics?tab=costs&view=reports&currency=EUR&report=prints",
    );
  });

  it("drops the records' filter with the view it belonged to", async () => {
    const user = userEvent.setup();
    renderCosts("&report=records&reportGap=review");

    await user.click(tabs().getByRole("tab", { name: "Trends" }));

    await waitFor(() =>
      expect(screen.getByRole("status", { name: "address" })).not.toHaveTextContent("reportGap"),
    );
  });

  it("is withheld from members", () => {
    renderCosts("", memberSession());

    expect(screen.queryByRole("tablist", { name: "Costs" })).toBeNull();
  });
});
