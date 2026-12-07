/** Pricing templates expose reusable rates, with writes restricted to the administrator panel. */
import { useState } from "react";
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { PricingTemplatePicker, PricingTemplatesPanel } from "@/components/pricing-templates";
import { pricingPageSize } from "@/lib/api/production-costing";
import { json, memberSession, renderApp, type RouteTable } from "@/test-support/render";
import type { PricingRates, PricingTemplate } from "@/types/production-costing";

const path = "/api/v1/pricing-templates";
const workshop: PricingTemplate = {
  id: "workshop-rates",
  name: "Workshop",
  margin_percent: 20,
  tax_percent: 7.5,
};

function renderPanel(rows: PricingTemplate[], writes: RouteTable = {}, admin = true) {
  return renderApp(<PricingTemplatesPanel admin={admin} />, {
    auth: admin ? undefined : memberSession(),
    routes: { [`GET ${path}`]: () => json(rows), ...writes },
  });
}

function Picker() {
  const [rates, setRates] = useState<PricingRates | null>(null);
  return (
    <>
      <PricingTemplatePicker rates={rates} onApply={setRates} />
      {rates && (
        <output>
          {rates.margin_percent}% margin, {rates.tax_percent}% tax
        </output>
      )}
    </>
  );
}

describe("PricingTemplatesPanel", () => {
  it("adds a named rate template to the list after saving", async () => {
    const user = userEvent.setup();
    const rows: PricingTemplate[] = [];
    const panel = renderPanel(rows, {
      [`POST ${path}`]: () => {
        rows.push(workshop);
        return json(workshop, 201);
      },
    });
    const name = screen.getByRole("textbox", { name: "New template name" });
    await user.type(name, " Workshop ");
    const margin = screen.getByRole("spinbutton", { name: "Profit margin (%)" });
    const tax = screen.getByRole("spinbutton", { name: "Tax (%)" });
    await user.clear(margin);
    await user.type(margin, "20");
    await user.clear(tax);
    await user.type(tax, "7.5");
    await user.click(screen.getByRole("button", { name: "Save pricing template" }));

    expect(await screen.findByText("Workshop")).toBeVisible();
    expect(name).toHaveValue("");
    expect(panel.requestsWithMethod("POST").map(({ body }) => JSON.parse(body))).toEqual([
      { name: "Workshop", margin_percent: 20, tax_percent: 7.5 },
    ]);
  });

  it("keeps a template when the confirmation is cancelled", async () => {
    const user = userEvent.setup();
    const panel = renderPanel([workshop]);
    await user.click(await screen.findByRole("button", { name: "Delete Workshop" }));
    const confirmation = screen.getByRole("dialog", { name: "Delete pricing template?" });
    await user.click(within(confirmation).getByRole("button", { name: "Cancel" }));

    expect(screen.getByText("Workshop")).toBeVisible();
    expect(panel.requestsWithMethod("DELETE")).toHaveLength(0);
  });

  it("removes a template after confirmed deletion", async () => {
    const user = userEvent.setup();
    const rows = [workshop];
    const panel = renderPanel(rows, {
      [`DELETE ${path}/${workshop.id}`]: () => {
        rows.pop();
        return json(null, 204);
      },
    });
    await user.click(await screen.findByRole("button", { name: "Delete Workshop" }));
    const confirmation = screen.getByRole("dialog", { name: "Delete pricing template?" });
    await user.click(within(confirmation).getByRole("button", { name: "Delete template" }));

    expect(await screen.findByText("No pricing templates saved.")).toBeVisible();
    expect(panel.requestsWithMethod("DELETE")).toEqual([
      { method: "DELETE", url: `${path}/${workshop.id}`, body: "" },
    ]);
  });

  it("renders existing rates in a member's read-only panel", async () => {
    renderPanel([workshop], {}, false);

    expect(await screen.findByText("Workshop")).toBeVisible();
    expect(screen.queryByRole("button", { name: "Save pricing template" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Delete Workshop" })).toBeNull();
  });
});

describe("PricingTemplatePicker", () => {
  it("applies the rates selected on the next page", async () => {
    const user = userEvent.setup();
    const first = Array.from({ length: pricingPageSize + 1 }, (_, index) => ({
      ...workshop,
      id: `template-${index}`,
      name: `Rate ${index}`,
    }));
    renderApp(<Picker />, {
      routes: {
        [`GET ${path}?offset=0`]: json(first),
        [`GET ${path}?offset=${pricingPageSize}`]: json([workshop]),
      },
    });
    expect(await screen.findByRole("option", { name: "Rate 0" })).toBeVisible();
    expect(screen.queryByRole("option", { name: `Rate ${pricingPageSize}` })).toBeNull();
    await user.click(screen.getByRole("button", { name: "Next" }));
    await screen.findByRole("option", { name: "Workshop" });
    const select = screen.getByRole("combobox", { name: "Pricing template" });
    await user.selectOptions(select, workshop.id);

    expect(screen.getByRole("status")).toHaveTextContent("20% margin, 7.5% tax");
    expect(select).toHaveValue(workshop.id);
    expect(screen.getByRole("button", { name: "Next" })).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "Previous" }));
    expect(await screen.findByRole("option", { name: "Rate 0" })).toBeVisible();
  });

  it("reports a failed template read", async () => {
    renderApp(<Picker />, {
      routes: { [`GET ${path}`]: json({ detail: "temporarily_unavailable" }, 503) },
    });

    expect(await screen.findByRole("alert")).toHaveTextContent("Could not load pricing templates.");
  });
});
