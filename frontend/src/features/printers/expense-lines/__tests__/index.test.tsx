/** The controlled editor emits only the selected expense variant, with decimal text. */
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, it, vi } from "vitest";
import { ExpenseLines, type ExpenseLine, type ExpenseScope } from "..";

function setup(scope: ExpenseScope, initial: ExpenseLine[] = []) {
  const changed = vi.fn<(lines: ExpenseLine[]) => void>();
  function Editor() {
    const [value, setValue] = useState(initial);
    return (
      <ExpenseLines
        currency="EUR"
        scope={scope}
        value={value}
        onChange={(next) => {
          changed(next);
          setValue(next);
        }}
      />
    );
  }
  render(<Editor />);
  return { changed, user: userEvent.setup({ delay: null }) };
}

describe("ExpenseLines", () => {
  it("preserves decimal precision across amount edits", async () => {
    const { user, changed } = setup("attempt");
    await user.click(screen.getByRole("button", { name: "Add expense" }));
    await user.type(screen.getByRole("textbox", { name: "Label" }), "Nozzle");
    await user.type(screen.getByRole("textbox", { name: "Amount" }), "0009007199254,740993");
    expect(changed).toHaveBeenLastCalledWith([
      { kind: "fixed", label: "Nozzle", category: "custom", amount: "0009007199254.740993" },
    ]);
  });

  it("emits only unit fields after switching from a fixed amount", async () => {
    const { user, changed } = setup("piece", [
      { kind: "fixed", label: "Insert", category: "hardware", amount: "0.75" },
    ]);
    await user.selectOptions(screen.getByRole("combobox", { name: "Expense type" }), "unit");
    await user.type(screen.getByRole("textbox", { name: "Unit" }), "insert");
    await user.type(screen.getByRole("textbox", { name: "Unit price" }), "0.125");
    await user.click(screen.getByRole("checkbox", { name: "Whole units only" }));
    expect(changed).toHaveBeenLastCalledWith([
      {
        kind: "unit",
        label: "Insert",
        category: "hardware",
        quantity: "1",
        unit: "insert",
        unit_price: "0.125",
        indivisible: true,
      },
    ]);
    const quantity = screen.getByRole("textbox", { name: "Quantity" });
    await user.type(quantity, ",5");
    expect(quantity).toBeInvalid();
  });

  it("omits sale-based options at attempt scope", async () => {
    const { user } = setup("attempt");
    await user.click(screen.getByRole("button", { name: "Add expense" }));
    expect(screen.queryByRole("option", { name: "Percentage" })).not.toBeInTheDocument();
    expect(screen.queryByRole("option", { name: "Commission" })).not.toBeInTheDocument();
  });

  it("emits percentage fields at shipment scope", async () => {
    const { user, changed } = setup("shipment");
    await user.click(screen.getByRole("button", { name: "Add expense" }));
    await user.selectOptions(screen.getByRole("combobox", { name: "Expense type" }), "percentage");
    await user.selectOptions(screen.getByRole("combobox", { name: "Category" }), "commission");
    await user.type(screen.getByRole("textbox", { name: "Label" }), "Fee");
    await user.type(screen.getByRole("textbox", { name: "Rate (0–1)" }), "0.05");
    await user.type(screen.getByRole("textbox", { name: "Base amount" }), "19.40");
    expect(changed).toHaveBeenLastCalledWith([
      {
        kind: "percentage",
        label: "Fee",
        category: "commission",
        rate: "0.05",
        base_amount: "19.40",
      },
    ]);
  });

  it("removes the selected row while preserving the other duration expense", async () => {
    const time: ExpenseLine = {
      kind: "duration",
      label: "Packing time",
      category: "labor",
      minutes: "12.5",
      hourly_rate: "25",
    };
    const { user, changed } = setup("period", [
      { kind: "fixed", label: "Package", category: "packaging", amount: "0.75" },
      time,
    ]);
    await user.click(screen.getByRole("button", { name: "Remove expense 1" }));
    expect(changed).toHaveBeenLastCalledWith([time]);
    const remaining = within(screen.getByRole("group", { name: "Expense 1" }));
    expect(remaining.getByRole("textbox", { name: "Minutes" })).toHaveValue("12.5");
    expect(remaining.getByRole("textbox", { name: "Hourly rate" })).toHaveValue("25");
  });
});
