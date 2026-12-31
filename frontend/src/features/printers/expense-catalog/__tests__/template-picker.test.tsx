/** The public picker offers compatible lines without exposing a catalog command to its caller. */
import "@testing-library/jest-dom/vitest";
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ExpenseTemplatePicker } from "@/features/printers/expense-catalog/template-picker";
import { expenseDate } from "@/features/printers/expense-catalog/text";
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

  describe("a template that does not apply yet", () => {
    const tonight = "2026-12-30T20:00:00Z";
    const night = template(9, "USD", "attempt", "Night rate");
    async function open(at: Date, scheduled = night) {
      vi.useFakeTimers({ now: at, toFake: ["Date"] });
      const app = renderApp(
        <ExpenseTemplatePicker currency="USD" scope="attempt" onSelect={() => {}} />,
        {
          routes: {
            "GET /api/v1/expense-items": (url) =>
              json({
                items: new URL(url, "http://localhost").searchParams.has("upcoming")
                  ? [
                      {
                        ...scheduled,
                        revision: { ...scheduled.revision, effective_from: tonight },
                      },
                    ]
                  : [],
                next_cursor: null,
              }),
          },
        },
      );
      const user = userEvent.setup();
      await user.click(screen.getByRole("button", { name: "Choose an expense template" }));
      return app;
    }
    afterEach(() => vi.useRealTimers());

    it("names when it starts instead of blaming the currency", async () => {
      await open(new Date("2026-12-30T17:40:00Z"));

      expect(
        await screen.findByText(`Night rate starts applying on ${expenseDate(tonight)}.`),
      ).toBeVisible();
      expect(
        screen.getByText(`No template applies at ${expenseDate("2026-12-30T17:40:00Z")}.`),
      ).toBeVisible();
      expect(screen.queryByText("No templates match this scope and currency.")).toBeNull();
    });

    it("still reports a currency nothing was written for", async () => {
      await open(new Date("2026-12-30T17:40:00Z"), template(9, "EUR", "attempt", "Night rate"));

      expect(await screen.findByText("No templates match this scope and currency.")).toBeVisible();
      expect(screen.queryByText(/starts applying/)).toBeNull();
    });
  });
});
