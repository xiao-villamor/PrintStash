/*
 * An expense selection holds catalog references with their usage and manual
 * lines per scope. A reference is chosen once per scope, and the whole
 * selection stays within the 64 lines a write accepts.
 */
import "@testing-library/jest-dom/vitest";
import { fireEvent, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, it } from "vitest";

import { expenseDraft, type ExpenseDraft } from "../draft";
import { ExpenseSelectionEditor, LineValue } from "../selections";
import { catalogText } from "../text";
import type { ExpenseLine, ExpenseScope } from "../../expense-lines";
import type { ExpenseCopy } from "@/lib/api/expense-catalog";
import { json, renderApp } from "@/test-support/render";

const box: ExpenseLine = {
  kind: "unit",
  category: "packaging",
  label: "Box",
  unit: "box",
  unit_price: "1.5",
  quantity: "1",
  indivisible: true,
};
const copy = { currency: "EUR", effective_at: "2026-01-01T00:00:00Z", actor_id: 1 };

function reference(line: ExpenseLine, item_id = 7): ExpenseCopy {
  return { ...copy, scope: "lot", line, source: "catalog", item_id, version: 2 };
}

const sanding: ExpenseLine = {
  kind: "duration",
  category: "labor",
  label: "Sanding",
  minutes: "10",
  hourly_rate: "30",
};
const fee: ExpenseLine = {
  kind: "percentage",
  category: "labor",
  label: "Fee",
  rate: "0.1",
  base_amount: "8",
};

function Harness({
  initial,
  scopes = ["lot", "piece"],
  seen,
  allowCatalog = false,
}: {
  initial: ExpenseDraft;
  scopes?: ExpenseScope[];
  seen: ExpenseDraft[];
  allowCatalog?: boolean;
}) {
  const [value, setValue] = useState(initial);
  return (
    <ExpenseSelectionEditor
      value={value}
      currency="EUR"
      scopes={scopes}
      allowCatalog={allowCatalog}
      budget
      onChange={(next) => {
        seen.push(next);
        setValue(next);
      }}
    />
  );
}

const catalogRoute = {
  "GET /api/v1/expense-items": json({
    items: [
      {
        id: 7,
        archived_at: null,
        revision: { id: 70, item_id: 7, version: 2, currency: "EUR", scopes: ["lot"], line: box },
      },
    ],
    next_cursor: null,
  }),
};

async function pickBox() {
  await userEvent.click(screen.getByRole("button", { name: catalogText("pickTemplate") }));
  await userEvent.selectOptions(
    await screen.findByRole("combobox", { name: catalogText("templateChoice") }),
    "70",
  );
  await userEvent.click(screen.getByRole("button", { name: catalogText("addTemplate") }));
}

describe("ExpenseSelectionEditor", () => {
  it("adds a catalog template once per scope", async () => {
    const seen: ExpenseDraft[] = [];
    renderApp(<Harness initial={expenseDraft()} seen={seen} allowCatalog />, {
      routes: catalogRoute,
    });
    await pickBox();
    expect(seen.at(-1)?.selected.map(({ selection }) => selection)).toEqual([
      { source: "catalog", scope: "lot", item_id: 7, version: 2 },
    ]);
    expect(screen.getByText(catalogText("templateSource", { id: 7, version: 2 }))).toBeVisible();

    await pickBox();
    expect(screen.getByRole("alert")).toHaveTextContent(catalogText("duplicate"));
    expect(seen).toHaveLength(1);
  });

  it("records the usage of a referenced unit line", async () => {
    const seen: ExpenseDraft[] = [];
    const initial = expenseDraft([reference(box)]);
    renderApp(<Harness initial={initial} seen={seen} />);
    const quantity = screen.getByLabelText(catalogText("quantity"));
    await userEvent.clear(quantity);
    await userEvent.type(quantity, "4");
    expect(seen.at(-1)?.selected[0].selection).toMatchObject({
      usage: { kind: "unit", quantity: "4" },
    });
  });

  const usages: [ExpenseLine, "minutes" | "baseAmount", object][] = [
    [sanding, "minutes", { kind: "duration", minutes: "105" }],
    [fee, "baseAmount", { kind: "percentage", base_amount: "85" }],
  ];

  it.each(usages)("records the usage of a referenced line", async (line, field, usage) => {
    const seen: ExpenseDraft[] = [];
    renderApp(<Harness initial={expenseDraft([reference(line, 3)])} seen={seen} />);
    await userEvent.type(screen.getByLabelText(catalogText(field)), "5");
    expect(seen.at(-1)?.selected[0].selection).toMatchObject({ usage });
  });

  it("edits a saved manual line in its scope, then removes it", async () => {
    const seen: ExpenseDraft[] = [];
    const initial = expenseDraft([
      {
        ...copy,
        scope: "piece",
        source: "manual",
        line: { kind: "fixed", category: "labor", label: "Polish", amount: "2" },
      },
    ]);
    renderApp(<Harness initial={initial} seen={seen} />);
    expect(screen.queryByText("Polish")).toBeNull();
    await userEvent.selectOptions(
      screen.getByRole("combobox", { name: catalogText("selectScope") }),
      "piece",
    );
    expect(screen.getByText(catalogText("manualSource"))).toBeVisible();
    await userEvent.type(screen.getByLabelText(catalogText("amount")), "5");
    expect(seen.at(-1)?.selected[0].line).toMatchObject({ amount: "25" });
    await userEvent.click(
      screen.getByRole("button", { name: catalogText("removeLine", { name: "Polish" }) }),
    );
    expect(seen.at(-1)?.selected).toEqual([]);
  });

  it("refuses a manual line beyond the 64 a write accepts", async () => {
    const seen: ExpenseDraft[] = [];
    const line: ExpenseLine = { kind: "fixed", category: "labor", label: "Pack", amount: "1" };
    const initial = { selected: [], manual: { lot: Array.from({ length: 64 }, () => line) } };
    renderApp(<Harness initial={initial} scopes={["lot"]} seen={seen} allowCatalog />);
    expect(screen.queryByText(catalogText("selectScope"))).toBeNull();
    expect(screen.queryByText(catalogText("pickTemplate"), { selector: "button" })).toBeNull();
    // Sixty-four rendered rows make pointer simulation slow; the click alone is the input.
    fireEvent.click(screen.getByText("Add expense", { selector: "button" }));
    expect(screen.getByRole("alert")).toHaveTextContent(catalogText("limit"));
    expect(seen).toEqual([]);
  });
});

describe("LineValue", () => {
  const prices: [ExpenseLine, string][] = [
    [{ kind: "fixed", category: "labor", label: "Line", amount: "3" }, "3.00 EUR"],
    [sanding, "30.00 EUR / h"],
    [fee, "10%"],
  ];

  it.each(prices)("shows the price of a line", (line, text) => {
    renderApp(<LineValue line={line} currency="EUR" />);
    expect(document.body).toHaveTextContent(text);
  });
});
