/*
 * One expense line is edited through the fields of its kind. Changing the kind
 * starts that kind's values blank, and a budget offers only what a budget prices.
 */
import "@testing-library/jest-dom/vitest";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, it } from "vitest";

import { ExpenseFields } from "../expense-fields";
import { catalogText } from "../text";
import type { ExpenseLine } from "../../expense-lines";

const fixed: ExpenseLine = { category: "labor", label: "Setup", kind: "fixed", amount: "10" };

function Harness({
  initial = fixed,
  budget,
  allowCommission,
  seen,
}: {
  initial?: ExpenseLine;
  budget?: boolean;
  allowCommission?: boolean;
  seen: ExpenseLine[];
}) {
  const [line, setLine] = useState(initial);
  return (
    <ExpenseFields
      line={line}
      budget={budget}
      allowCommission={allowCommission}
      onChange={(next) => {
        seen.push(next);
        setLine(next);
      }}
    />
  );
}

function options(label: string) {
  return within(screen.getByLabelText(label))
    .getAllByRole("option")
    .map((option) => option.getAttribute("value"));
}

describe("ExpenseFields", () => {
  it.each([
    ["unit", { unit: "", unit_price: "", quantity: "1", indivisible: false }],
    ["duration", { minutes: "", hourly_rate: "" }],
    ["percentage", { rate: "", base_amount: "" }],
  ] as const)("starts a %s line with blank values", async (kind, values) => {
    const seen: ExpenseLine[] = [];
    render(<Harness seen={seen} />);
    await userEvent.selectOptions(screen.getByLabelText(catalogText("expenseType")), kind);
    expect(seen.at(-1)).toEqual({ category: "labor", label: "Setup", kind, ...values });
  });

  it("returns to a blank fixed amount", async () => {
    const seen: ExpenseLine[] = [];
    render(
      <Harness
        seen={seen}
        initial={{
          category: "labor",
          label: "Sanding",
          kind: "duration",
          minutes: "5",
          hourly_rate: "2",
        }}
      />,
    );
    await userEvent.selectOptions(screen.getByLabelText(catalogText("expenseType")), "fixed");
    expect(seen.at(-1)).toEqual({ category: "labor", label: "Sanding", kind: "fixed", amount: "" });
  });

  it("edits each value of a unit line", async () => {
    const seen: ExpenseLine[] = [];
    render(
      <Harness
        seen={seen}
        initial={{
          category: "packaging",
          label: "Bag",
          kind: "unit",
          unit: "",
          unit_price: "",
          quantity: "",
          indivisible: false,
        }}
      />,
    );
    await userEvent.type(screen.getByLabelText(catalogText("unitName")), "bag");
    await userEvent.type(screen.getByLabelText(catalogText("unitPrice")), "2");
    await userEvent.type(screen.getByLabelText(catalogText("quantity")), "3");
    await userEvent.click(screen.getByRole("checkbox"));
    await userEvent.selectOptions(screen.getByLabelText("Category"), "shipping");
    expect(seen.at(-1)).toMatchObject({
      category: "shipping",
      unit: "bag",
      unit_price: "2",
      quantity: "3",
      indivisible: true,
    });
  });

  it("edits the values of duration and percentage lines", async () => {
    const seen: ExpenseLine[] = [];
    const { unmount } = render(
      <Harness
        seen={seen}
        initial={{
          category: "labor",
          label: "Sanding",
          kind: "duration",
          minutes: "",
          hourly_rate: "",
        }}
      />,
    );
    await userEvent.type(screen.getByLabelText(catalogText("minutes")), "15");
    await userEvent.type(screen.getByLabelText(catalogText("hourlyRate")), "20");
    expect(seen.at(-1)).toMatchObject({ minutes: "15", hourly_rate: "20" });
    unmount();

    render(
      <Harness
        seen={seen}
        initial={{
          category: "commission",
          label: "Fee",
          kind: "percentage",
          rate: "",
          base_amount: "",
        }}
      />,
    );
    await userEvent.type(screen.getByLabelText(catalogText("percentageRate")), "0.1");
    await userEvent.type(screen.getByLabelText(catalogText("baseAmount")), "40");
    expect(seen.at(-1)).toMatchObject({ rate: "0.1", base_amount: "40" });
  });

  it("offers a budget no shipping, commission or percentage line", () => {
    render(<Harness seen={[]} budget />);
    expect(options("Category")).not.toContain("shipping");
    expect(options("Category")).not.toContain("commission");
    expect(options(catalogText("expenseType"))).not.toContain("percentage");
  });

  it("offers a budget commission only where it is allowed", () => {
    render(<Harness seen={[]} budget allowCommission />);
    expect(options("Category")).toContain("commission");
    expect(options("Category")).not.toContain("shipping");
  });
});
