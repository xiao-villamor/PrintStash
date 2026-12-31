/** An estimate takes its margin and tax from any saved template, whichever page it is on. */
import { useState } from "react";
import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { PricingTemplatePicker } from "@/components/pricing-templates";
import { pricingPageSize } from "@/lib/api/production-costing";
import { json, renderApp } from "@/test-support/render";
import type { PricingRates, PricingTemplate } from "@/types/production-costing";

const path = "/api/v1/pricing-templates";
const workshop: PricingTemplate = {
  id: "workshop-rates",
  name: "Workshop",
  margin_percent: 20,
  tax_percent: 7.5,
};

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
