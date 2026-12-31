/** Administrative templates and immutable period receipts use different server write paths. */
import "@testing-library/jest-dom/vitest";
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { ExpenseCatalogPanel } from "@/features/printers/expense-catalog";
import type { ExpenseItem, ExpensePeriod } from "@/lib/api/expense-catalog";
import { catalogText } from "../text";
import { json, memberSession, renderApp, type RouteTable } from "@/test-support/render";

const item: ExpenseItem = {
  id: 8,
  version: 3,
  archived_at: null,
  archived_by: null,
  revision: {
    id: 71,
    item_id: 8,
    version: 2,
    currency: "KWD",
    currency_exponent: 3,
    scopes: ["period"],
    line: { kind: "fixed", label: "Workshop rent", category: "overhead", amount: "12.123456" },
    effective_from: "2026-03-01T00:00:00Z",
    created_at: "2026-02-01T00:00:00Z",
    actor_id: 1,
  },
};

const period: ExpensePeriod = {
  id: 7,
  version: 1,
  reference: "Utilities",
  currency: "USD",
  currency_exponent: 2,
  starts_at: "2026-03-01T00:00:00Z",
  ends_at: "2026-04-01T00:00:00Z",
  effective_at: "2026-03-05T00:00:00Z",
  created_at: "2026-03-05T00:00:00Z",
  actor_id: 1,
  calculation_version: 1,
  lines: [
    {
      position: 1,
      amount: "1234.560000",
      expense: {
        scope: "period",
        source: "manual",
        currency: "USD",
        effective_at: "2026-03-05T00:00:00Z",
        actor_id: 1,
        line: { kind: "fixed", label: "Power", category: "overhead", amount: "1234.56" },
      },
    },
  ],
  total: "1234.560000",
};

function renderCatalog(routes: RouteTable = {}) {
  return renderApp(<ExpenseCatalogPanel />, {
    routes: {
      "GET /api/v1/expense-items": json({ items: [item], next_cursor: null }),
      "GET /api/v1/expense-periods": json({ items: [], next_cursor: null }),
      "GET /api/v1/config": json({ currency: "USD" }),
      ...routes,
    },
  });
}

/** The catalog opens on period spending; templates sit one step away. */
async function openTemplates(user: ReturnType<typeof userEvent.setup>) {
  await user.click(await screen.findByRole("button", { name: "Manage templates" }));
  await screen.findByRole("button", { name: "New template" });
}

describe("ExpenseCatalogPanel", () => {
  it("distinguishes templates from period expenses", async () => {
    renderCatalog();
    const user = userEvent.setup();
    expect(await screen.findByText(/Record rent, subscriptions or event fees/)).toBeVisible();
    expect(screen.queryByText("Workshop rent")).toBeNull();
    await openTemplates(user);
    expect(await screen.findByRole("button", { name: "Workshop rent" })).toBeVisible();
    expect(screen.getByText(/Save prices you use often/)).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Period expenses" }));
    expect(await screen.findByText(/Record rent, subscriptions or event fees/)).toBeVisible();
  });

  it("shows a period total in its own currency", async () => {
    renderCatalog({
      "GET /api/v1/expense-periods": json({
        items: [{ ...period, currency: "JPY", currency_exponent: 0, total: "1234.560000" }],
        next_cursor: null,
      }),
    });
    const row = await screen.findByRole("button", { name: /^Utilities/ });
    expect(row).toHaveTextContent(/Power/);
    expect(within(row).getByTitle("¥1,234.56")).toHaveTextContent("¥1,235");
  });

  it("hides the catalog for a member", () => {
    const view = renderApp(<ExpenseCatalogPanel />, { auth: memberSession() });
    expect(screen.queryByText("Expense templates")).toBeNull();
    expect(
      view.requestsWithMethod("GET").filter(({ url }) => url.includes("/expense-")),
    ).toHaveLength(0);
  });

  it("keeps the command key after an uncertain create", async () => {
    const submissions: { key: string | null; body: BodyInit | null | undefined }[] = [];
    renderCatalog({
      "POST /api/v1/expense-items": (_url, init) => {
        submissions.push({
          key: new Headers(init?.headers).get("Idempotency-Key"),
          body: init?.body,
        });
        return submissions.length === 1 ? json({}, 503) : json(item, 201);
      },
    });
    const user = userEvent.setup();
    await openTemplates(user);
    await user.click(screen.getByRole("button", { name: "New template" }));
    const dialog = within(screen.getByRole("dialog"));
    fireEvent.change(dialog.getByLabelText("Expense label"), { target: { value: "Masking tape" } });
    const currency = dialog.getByLabelText("Currency");
    fireEvent.change(currency, { target: { value: "KWD" } });
    fireEvent.change(dialog.getByLabelText("Amount"), { target: { value: "4,123456" } });
    await user.click(dialog.getByRole("button", { name: "Save" }));

    const retry = await dialog.findByRole("button", { name: "Retry submitted changes" });
    expect(dialog.getByLabelText("Expense label")).toBeDisabled();
    await user.click(retry);
    expect(submissions).toHaveLength(2);
    expect(submissions[0].key).toBeTruthy();
    expect(submissions[0].body).toContain('"amount":"4.123456"');
    expect(submissions[1]).toEqual(submissions[0]);
  });

  it("reads historical template versions", async () => {
    renderCatalog({
      "GET /api/v1/expense-items/8/versions": json({ items: [item.revision], next_cursor: null }),
    });
    const user = userEvent.setup();
    await openTemplates(user);
    await user.click(await screen.findByRole("button", { name: "Workshop rent" }));
    await user.click(await screen.findByRole("menuitem", { name: "Template history" }));
    const dialog = within(await screen.findByRole("dialog", { name: "Template history" }));
    expect(
      await dialog.findByText(/^Price from Feb 28, 2026|^Price from Mar 1, 2026/),
    ).toBeVisible();
    expect(dialog.getAllByText(/KWD 12\.123/)[0]).toBeVisible();
  });

  it("loads the latest template before starting a revision", async () => {
    const latest = {
      ...item,
      revision: {
        ...item.revision,
        line: { ...item.revision.line, label: "Scheduled workshop rent" },
      },
    };
    const view = renderCatalog({
      "GET /api/v1/expense-items/8": json(latest),
      "PATCH /api/v1/expense-items/8": json(latest),
    });
    const user = userEvent.setup();
    await openTemplates(user);
    await user.click(await screen.findByRole("button", { name: "Workshop rent" }));
    await user.click(await screen.findByRole("menuitem", { name: "Revise template" }));
    const dialog = within(await screen.findByRole("dialog", { name: "Revise template" }));
    expect(await dialog.findByDisplayValue("Scheduled workshop rent")).toBeVisible();
    await user.click(dialog.getByRole("button", { name: "Save" }));
    expect(JSON.parse(view.requestsWithMethod("PATCH")[0].body)).toMatchObject({
      action: "revise",
      version: 3,
      template: { currency: "KWD", line: { label: "Scheduled workshop rent" } },
    });
  });

  it("archives the selected item with its edit version", async () => {
    const view = renderCatalog({
      "PATCH /api/v1/expense-items/8": json({ ...item, archived_at: "2026-03-01T00:00:00Z" }),
    });
    const user = userEvent.setup();
    await openTemplates(user);
    await user.click(await screen.findByRole("button", { name: "Workshop rent" }));
    await user.click(await screen.findByRole("menuitem", { name: "Archive template" }));
    const dialog = within(await screen.findByRole("dialog", { name: "Archive this template?" }));
    await user.click(dialog.getByRole("button", { name: "Archive template" }));
    expect(JSON.parse(view.requestsWithMethod("PATCH")[0].body)).toEqual({
      action: "archive",
      version: 3,
    });
  });

  it("posts the revision effective at the period date", async () => {
    const historical = { ...item, archived_at: "2026-04-01T00:00:00Z" };
    const view = renderCatalog({
      "GET /api/v1/expense-items": (url) =>
        json({
          items:
            new URL(url, "http://localhost").searchParams.get("include_archived") === "true"
              ? [historical]
              : [],
          next_cursor: null,
        }),
      "POST /api/v1/expense-periods": json(
        {
          id: 16,
          reference: "March rent",
          currency: "KWD",
          total: "12.123456",
          starts_at: "2026-03-01T00:00:00Z",
          ends_at: "2026-04-01T00:00:00Z",
          effective_at: "2026-03-05T00:00:00Z",
          lines: [
            {
              position: 1,
              amount: "12.123456",
              expense: {
                scope: "period",
                source: "catalog",
                item_id: 8,
                version: 2,
                line: historical.revision.line,
              },
            },
          ],
        },
        201,
      ),
    });
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Record period expense" }));
    const form = within(screen.getByRole("dialog"));
    const currency = form.getByLabelText("Currency");
    fireEvent.change(currency, { target: { value: "KWD" } });
    fireEvent.change(form.getByLabelText("Period reference"), { target: { value: "March rent" } });
    fireEvent.change(form.getByLabelText("Period start (local time)"), {
      target: { value: "2026-03-01T00:00" },
    });
    fireEvent.change(form.getByLabelText("Period end (exclusive, local time)"), {
      target: { value: "2026-04-01T00:00" },
    });
    fireEvent.change(form.getByLabelText("Expense date (local time)"), {
      target: { value: "2026-03-05T12:00" },
    });
    await user.click(form.getByRole("button", { name: "Choose an expense template" }));
    await user.selectOptions(await form.findByRole("combobox", { name: "Template" }), "71");
    await user.click(form.getByRole("button", { name: "Apply template" }));
    await user.click(form.getByRole("button", { name: "Save" }));

    const receipt = within(await screen.findByRole("dialog", { name: "March rent" }));
    expect(receipt.getByText(/From a saved template/)).toBeVisible();
    expect(JSON.parse(view.requestsWithMethod("POST")[0].body)).toEqual({
      reference: "March rent",
      currency: "KWD",
      starts_at: new Date("2026-03-01T00:00").toISOString(),
      ends_at: new Date("2026-04-01T00:00").toISOString(),
      effective_at: new Date("2026-03-05T12:00").toISOString(),
      lines: [{ source: "catalog", scope: "period", item_id: 8, version: 2 }],
    });
    expect(view.requestsWithMethod("PATCH")).toHaveLength(0);
  });

  describe("a period that cannot be saved", () => {
    async function record() {
      const view = renderCatalog();
      const user = userEvent.setup();
      await user.click(screen.getByRole("button", { name: "Record period expense" }));
      const form = within(screen.getByRole("dialog"));
      await user.type(form.getByLabelText("Period reference"), "March rent");
      return { view, user, form };
    }

    it("asks for an expense when there is none", async () => {
      const { view, user, form } = await record();
      await user.click(form.getByRole("button", { name: "Save" }));

      expect(form.getByRole("alert")).toHaveTextContent(/^Add at least one expense\.$/);
      expect(view.requestsWithMethod("POST")).toHaveLength(0);
    });

    it("points at a negative expense", async () => {
      const { view, user, form } = await record();
      await user.click(form.getByRole("button", { name: "Add expense" }));
      await user.type(form.getByRole("textbox", { name: "Label" }), "Refund");
      await user.type(form.getByRole("textbox", { name: "Amount" }), "-3.40");
      await user.click(form.getByRole("button", { name: "Save" }));

      expect(form.getByRole("textbox", { name: "Amount" })).toHaveAccessibleDescription(
        "Use 0 or more. An expense cannot be negative.",
      );
      expect(form.getByRole("alert")).toHaveTextContent(
        /^Review the highlighted expenses\. Amounts cannot be negative\.$/,
      );
      expect(view.requestsWithMethod("POST")).toHaveLength(0);
    });
  });

  describe("template editor", () => {
    const latest: ExpenseItem = {
      ...item,
      version: 4,
      revision: {
        ...item.revision,
        version: 3,
        line: { ...item.revision.line, label: "Raised workshop rent" },
      },
    };

    async function revise(routes: RouteTable) {
      const view = renderCatalog(routes);
      const user = userEvent.setup();
      await openTemplates(user);
      await user.click(await screen.findByRole("button", { name: "Workshop rent" }));
      await user.click(await screen.findByRole("menuitem", { name: "Revise template" }));
      return { view, user, dialog: within(await screen.findByRole("dialog")) };
    }

    it("retries a template that could not be read", async () => {
      const { view, user, dialog } = await revise({
        "GET /api/v1/expense-items/8": json({}, 500),
      });
      const retry = await dialog.findByRole("button", { name: "Retry" });
      view.route({ "GET /api/v1/expense-items/8": json(item) });
      await user.click(retry);
      expect(await screen.findByDisplayValue("Workshop rent")).toBeVisible();
    });

    it("revises from the latest revision after a precondition conflict", async () => {
      let reads = 0;
      const { view, user, dialog } = await revise({
        "GET /api/v1/expense-items/8": () => json(++reads === 1 ? item : latest),
        "PATCH /api/v1/expense-items/8": () =>
          view.requestsWithMethod("PATCH").length === 1 ? json({}, 412) : json(latest),
      });
      await dialog.findByDisplayValue("Workshop rent");
      await user.click(dialog.getByRole("button", { name: "Save" }));
      await user.click(await dialog.findByRole("button", { name: catalogText("reviewRevision") }));
      expect(await dialog.findByText(/Raised workshop rent/)).toBeVisible();
      expect(dialog.getByRole("button", { name: "Save" })).toBeDisabled();
      await user.click(dialog.getByRole("button", { name: catalogText("useRevision") }));
      await user.click(dialog.getByRole("button", { name: "Save" }));
      expect(JSON.parse(view.requestsWithMethod("PATCH")[1].body)).toMatchObject({ version: 4 });
    });

    it("offers a retry when the latest revision cannot be read", async () => {
      let reads = 0;
      const { user, dialog } = await revise({
        "GET /api/v1/expense-items/8": () => (++reads === 1 ? json(item) : json({}, 500)),
        "PATCH /api/v1/expense-items/8": () => json({}, 412),
      });
      await dialog.findByDisplayValue("Workshop rent");
      await user.click(dialog.getByRole("button", { name: "Save" }));
      await user.click(await dialog.findByRole("button", { name: catalogText("reviewRevision") }));
      expect(await dialog.findByRole("button", { name: "Retry" })).toBeVisible();
    });

    it("refuses a template without an allowed scope", async () => {
      const view = renderCatalog();
      const user = userEvent.setup();
      await openTemplates(user);
      await user.click(screen.getByRole("button", { name: "New template" }));
      const dialog = within(screen.getByRole("dialog"));
      fireEvent.change(dialog.getByLabelText("Expense label"), { target: { value: "Tape" } });
      fireEvent.change(dialog.getByLabelText("Amount"), { target: { value: "4" } });
      // A template starts as a period expense; clearing that leaves it nowhere to apply.
      await user.click(dialog.getByRole("checkbox", { name: catalogText("period") }));
      await user.click(dialog.getByRole("button", { name: "Save" }));
      expect(dialog.getByRole("alert")).toHaveTextContent(catalogText("validate"));
      expect(view.requestsWithMethod("POST")).toHaveLength(0);
    });

    it("refuses a commission outside lot or shipment scopes", async () => {
      const view = renderCatalog();
      const user = userEvent.setup();
      await openTemplates(user);
      await user.click(screen.getByRole("button", { name: "New template" }));
      const dialog = within(screen.getByRole("dialog"));
      fireEvent.change(dialog.getByLabelText("Expense label"), { target: { value: "Fee" } });
      fireEvent.change(dialog.getByLabelText("Amount"), { target: { value: "4" } });
      await user.selectOptions(dialog.getByRole("combobox", { name: "Category" }), "commission");
      await user.click(dialog.getByRole("button", { name: "Save" }));
      expect(dialog.getByRole("alert")).toHaveTextContent(catalogText("validate"));
      expect(view.requestsWithMethod("POST")).toHaveLength(0);
    });

    it("schedules a template from its effective date", async () => {
      const view = renderCatalog({ "POST /api/v1/expense-items": json(item, 201) });
      const user = userEvent.setup();
      await openTemplates(user);
      await user.click(screen.getByRole("button", { name: "New template" }));
      const dialog = within(screen.getByRole("dialog"));
      fireEvent.change(dialog.getByLabelText("Expense label"), { target: { value: "Tape" } });
      fireEvent.change(dialog.getByLabelText("Amount"), { target: { value: "4" } });
      await user.click(dialog.getByRole("checkbox", { name: catalogText("lot") }));
      fireEvent.change(dialog.getByLabelText(catalogText("effectiveFrom")), {
        target: { value: "2026-05-01T08:00" },
      });
      await user.click(dialog.getByRole("button", { name: "Save" }));
      await waitFor(() => expect(view.requestsWithMethod("POST")).toHaveLength(1));
      expect(JSON.parse(view.requestsWithMethod("POST")[0].body)).toMatchObject({
        scopes: ["period", "lot"],
        effective_from: new Date("2026-05-01T08:00").toISOString(),
      });
    });
  });
});
