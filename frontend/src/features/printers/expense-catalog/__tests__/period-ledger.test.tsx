/** The period ledger files each receipt under its expense month and never adds two currencies. */
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type { ExpensePeriod } from "@/lib/api/expense-catalog";
import { PeriodLedger } from "../period-ledger";
import { expenseDate } from "../text";

function receipt(over: Partial<ExpensePeriod> & Pick<ExpensePeriod, "id">): ExpensePeriod {
  return {
    version: 1,
    reference: `Receipt ${over.id}`,
    currency: "EUR",
    currency_exponent: 2,
    starts_at: "2026-03-01T00:00:00Z",
    ends_at: "2026-04-01T00:00:00Z",
    effective_at: "2026-03-05T12:00:00Z",
    created_at: "2026-03-05T12:00:00Z",
    actor_id: 1,
    calculation_version: 1,
    lines: [],
    total: "10",
    ...over,
  };
}

const cut = "2026-03-31T17:40:00Z";
function show(items: ExpensePeriod[], { partial = false, filtered = false } = {}) {
  const onOpen = vi.fn<(period: ExpensePeriod) => void>();
  render(
    <PeriodLedger
      items={items}
      asOf={Date.parse(cut)}
      onOpen={onOpen}
      partial={partial}
      filtered={filtered}
    />,
  );
  return { onOpen, user: userEvent.setup() };
}
const receipts = () =>
  screen
    .getAllByRole("button", { name: /^Receipt/ })
    .map((row) => /^Receipt \d/.exec(row.textContent!)![0]);

describe("PeriodLedger", () => {
  const march = receipt({ id: 1 });
  const lateMarch = receipt({ id: 2, effective_at: "2026-03-20T12:00:00Z", total: "2.5" });
  const february = receipt({ id: 3, effective_at: "2026-02-10T12:00:00Z", total: "4" });
  const dollars = receipt({ id: 4, currency: "USD", total: "7" });

  it("orders receipts from the latest expense date", () => {
    show([february, march, lateMarch, dollars]);

    expect(receipts()).toEqual(["Receipt 2", "Receipt 4", "Receipt 1", "Receipt 3"]);
  });

  it("totals each currency on its own", () => {
    show([march, lateMarch, dollars]);

    const total = screen.getByRole("button", { name: /^All months/ });
    expect(total).toHaveTextContent("€12.50");
    expect(total).toHaveTextContent("$7.00");
  });

  it("splits a month at the cutoff without adding the parts to its total", () => {
    show([
      receipt({ id: 5, total: "125.50" }),
      receipt({ id: 6, effective_at: "2026-03-31T20:00:00Z", total: "3.40" }),
    ]);

    const month = screen.getByRole("button", { name: /^March 2026/ });
    expect(month).toHaveTextContent("€128.90");
    expect(month).toHaveTextContent(`€125.50 counted up to ${expenseDate(cut)}`);
    expect(month).toHaveTextContent("€3.40 dated later");
  });

  it("shows one total when nothing is dated later", () => {
    show([march]);

    expect(screen.queryByText(/counted up to|dated later/)).toBeNull();
  });

  it("narrows the receipts to the chosen month", async () => {
    const { user } = show([march, lateMarch, february]);

    await user.click(screen.getByRole("button", { name: /^February 2026/ }));
    expect(receipts()).toEqual(["Receipt 3"]);
    expect(screen.getByRole("button", { name: /^February 2026/, pressed: true })).toBeVisible();

    await user.click(screen.getByRole("button", { name: /^All months/ }));
    expect(receipts()).toHaveLength(3);
  });

  it("opens the chosen receipt", async () => {
    const { onOpen, user } = show([march, february]);

    await user.click(screen.getByRole("button", { name: /^Receipt 3/ }));

    expect(onOpen).toHaveBeenCalledExactlyOnceWith(february);
  });

  it.each([
    { over: { partial: true, filtered: true }, says: /Load more to see the remaining expenses/ },
    { over: { filtered: true }, says: /Totals reflect the current filters/ },
  ])("qualifies totals that leave receipts out: $says", ({ over, says }) => {
    show([march], over);

    expect(screen.getByRole("status")).toHaveTextContent(says);
  });

  it("states complete totals without a qualification", () => {
    show([march]);

    expect(screen.queryByRole("status")).toBeNull();
    expect(screen.getByRole("button", { name: /^All months/ })).toHaveTextContent("€10.00");
  });
});
