/** The public picker offers compatible lines without exposing a catalog command to its caller. */
import "@testing-library/jest-dom/vitest";
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { ExpenseTemplatePicker } from "@/features/printers/expense-catalog/template-picker";
import type { ExpenseLine, ExpenseScope } from "@/features/printers/expense-lines";
import { json, renderApp } from "@/test-support/render";

const line: ExpenseLine = {
  kind: "fixed",
  category: "consumable",
  label: "Cleaning wipe",
  amount: "0.001234",
};

function template(id: number, currency: string, scope: ExpenseScope, label: string) {
  return {
    id,
    archived_at: null,
    revision: { id, item_id: id, version: 1, currency, scopes: [scope], line: { ...line, label } },
  };
}

describe("ExpenseTemplatePicker", () => {
  it("offers templates matching the scoped currency", async () => {
    const onSelect = vi.fn<(line: ExpenseLine) => void>();
    renderApp(<ExpenseTemplatePicker currency="KWD" scope="attempt" onSelect={onSelect} />, {
      routes: {
        "GET /api/v1/expense-items": json({
          items: [
            template(1, "KWD", "attempt", line.label),
            template(2, "USD", "attempt", "Dollar wipe"),
            template(3, "KWD", "shipment", "Private shipment"),
          ],
          next_cursor: null,
        }),
      },
    });
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Choose an expense template" }));
    const select = await screen.findByRole("combobox", { name: "Template" });
    expect(within(select).getAllByRole("option")).toHaveLength(2);
    await user.selectOptions(select, "1");
    await user.click(screen.getByRole("button", { name: "Apply template" }));
    expect(onSelect).toHaveBeenCalledWith(line);
  });
});
