/** Shipment workflows use server allocations and recover writes through the HTTP contract. */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type { CostLotSummary } from "@/lib/api/cost-lots";
import type {
  LotAvailability,
  ShipmentAllocation,
  ShipmentDraft,
  ShipmentPreview,
  ShipmentRead,
} from "@/lib/api/shipments";
import { json, memberSession, renderApp, type RenderAppOptions } from "@/test-support/render";
import { ShipmentsPanel } from "..";
import { shipmentText } from "../presentation";

const base = "/api/v1/shipments";
const detail = `${base}/1`;
const date = "2026-06-03T10:00:00Z";
const firstLot = {
  id: 11,
  reference: "Workshop A",
  currency: "EUR",
  accepted_units: 3,
  state: "closed",
  version: 1,
  total: "6",
  cost_per_unit: "2.000000",
  available_units: 3,
  build_id: null,
  closed_at: date,
  created_at: date,
} satisfies CostLotSummary;
const secondLot = { ...firstLot, id: 12, reference: "Workshop B", accepted_units: 1, total: "3" };
const thirdLot = { ...firstLot, id: 13, reference: "Japanese lot", currency: "JPY" };
const depletedLot = { ...firstLot, id: 14, reference: "Depleted lot", accepted_units: 1 };
const draft: ShipmentDraft = {
  reference: "Order 42",
  currency: "EUR",
  items: [
    { lot_id: 11, quantity: 2 },
    { lot_id: 12, quantity: 1 },
  ],
  lines: [
    { kind: "fixed", category: "packaging", label: "Box", amount: "1.00" },
    { kind: "fixed", category: "shipping", label: "Postage", amount: "4.01" },
  ],
};
const a = { lot_id: 11, start: 1, end: 3 };
const b = { lot_id: 12, start: 1, end: 2 };
const allocation: ShipmentAllocation = {
  kind: "allocation",
  currency: "EUR",
  currency_exponent: 2,
  allocation_version: 1,
  calculation_version: 1,
  lots: [
    { lot_id: 11, reference: firstLot.reference, version: 1, accepted_units: 3, total: "6" },
    { lot_id: 12, reference: secondLot.reference, version: 1, accepted_units: 1, total: "3" },
  ],
  positions: [a, b],
  manufacturing: {
    positions: [
      { ...a, minor_units_per_position: "200" },
      { ...b, minor_units_per_position: "300" },
    ],
    minor_units: "700",
    method: "quotient_remainder",
  },
  lines: [
    {
      line_id: 1,
      line: draft.lines[0],
      amount: "1.00",
      rounding_adjustment: "0",
      allocation: {
        positions: [
          { lot_id: 11, start: 1, end: 2, minor_units_per_position: "34" },
          { lot_id: 11, start: 2, end: 3, minor_units_per_position: "33" },
          { ...b, minor_units_per_position: "33" },
        ],
        minor_units: "100",
        method: "quotient_remainder",
      },
    },
    {
      line_id: 2,
      line: draft.lines[1],
      amount: "4.01",
      rounding_adjustment: "0",
      allocation: {
        positions: [
          { ...a, minor_units_per_position: "134" },
          { ...b, minor_units_per_position: "133" },
        ],
        minor_units: "401",
        method: "quotient_remainder",
      },
    },
  ],
  total_minor_units: "1201",
};

function stock(lot: CostLotSummary, reserved = 0): LotAvailability {
  return {
    lot_id: lot.id,
    accepted: lot.accepted_units,
    committed: reserved,
    reserved,
    shipped: 0,
    returned_unusable: 0,
    free: lot.accepted_units - reserved,
  };
}
const preview: ShipmentPreview = {
  id: 1,
  version: 1,
  preview_hash: "a".repeat(64),
  effect: allocation,
  availability: [stock(firstLot), stock(secondLot)],
};
const initial: ShipmentRead = {
  ...draft,
  id: 1,
  version: 1,
  state: "draft",
  created_at: date,
  dispatched_at: null,
  change: {
    operation: "create",
    created_at: date,
    actor_id: 1,
    previous_version: null,
    reason: null,
    adjustment: null,
  },
  credited_minor_units: "0",
  receipt: null,
};
const reserved: ShipmentRead = {
  ...initial,
  version: 2,
  state: "reserved",
  change: { ...initial.change, previous_version: 1, operation: "reserve" },
  receipt: { issued_version: 2, preview_hash: preview.preview_hash, allocation },
};
const issued: ShipmentRead = {
  ...reserved,
  version: 3,
  state: "dispatched",
  dispatched_at: date,
  change: { ...initial.change, previous_version: 2, operation: "dispatch" },
};

function setup(start: ShipmentRead | null, options: RenderAppOptions = {}) {
  let current = start;
  const app = renderApp(<ShipmentsPanel />, {
    ...options,
    routes: {
      [`GET ${base}?cursor=0`]: () => json({ items: current ? [current] : [], next_cursor: null }),
      [`GET ${detail}`]: () => json(current),
      [`GET ${detail}/history`]: () =>
        json({ items: [initial, reserved, issued], next_cursor: null }),
      "GET /api/v1/cost-lots?cursor=0": () =>
        json({ items: [firstLot, secondLot, thirdLot, depletedLot], next_cursor: null }),
      "GET /api/v1/cost-lots/11": () => json(firstLot),
      "GET /api/v1/cost-lots/12": () => json(secondLot),
      [`GET ${base}/availability?lot_id=11`]: () => json(stock(firstLot)),
      [`GET ${base}/availability?lot_id=12`]: () => json(stock(secondLot)),
      [`GET ${base}/availability?lot_id=14`]: () => json(stock(depletedLot, 1)),
      ...options.routes,
    },
  });
  const user = userEvent.setup();
  return {
    ...app,
    user,
    publish(value: ShipmentRead) {
      current = value;
      return json(value);
    },
    async open() {
      if (!current) throw new Error("Missing shipment");
      await user.click(
        await screen.findByRole("button", { name: new RegExp(current.reference ?? "") }),
      );
    },
    async action(name: string) {
      await user.click(await screen.findByRole("button", { name }));
      return within(await screen.findByRole("dialog", { name }));
    },
    async chooseLot(dialog: ReturnType<typeof within>, name: string) {
      await user.click(await dialog.findByRole("button", { name: "Choose a closed lot" }));
      await user.click(await screen.findByRole("option", { name: new RegExp(name) }));
    },
    /** Adds the issued pieces at `index` of the shipment's ranges as one more range. */
    async addRange(dialog: ReturnType<typeof within>, index: number) {
      const picker = await dialog.findByRole("combobox", {
        name: /^(Choose pieces by lot|Add another range)$/,
      });
      await user.selectOptions(picker, String(index));
    },
  };
}

describe("ShipmentsPanel", () => {
  it("creates a mixed partial draft with one charge per expense line", async () => {
    const app = setup(null);
    app.route({ [`POST ${base}`]: () => app.publish(initial) });
    const dialog = await app.action("New shipment");
    await app.user.type(
      dialog.getByRole("textbox", { name: "Order reference (optional)" }),
      "Order 42",
    );
    await app.chooseLot(dialog, firstLot.reference);
    await app.user.click(await dialog.findByRole("button", { name: "Add lot" }));
    const quantity = dialog.getByRole("spinbutton", { name: "Pieces from Workshop A" });
    await app.user.clear(quantity);
    await app.user.type(quantity, "2");
    await app.chooseLot(dialog, secondLot.reference);
    await app.user.click(await dialog.findByRole("button", { name: "Add lot" }));
    for (const [index, category, label, amount] of [
      [1, "packaging", "Box", "1.00"],
      [2, "shipping", "Postage", "4.01"],
    ] as const) {
      await app.user.click(dialog.getByRole("button", { name: "Add expense" }));
      const row = within(dialog.getByRole("group", { name: `Expense ${index}` }));
      await app.user.selectOptions(row.getByRole("combobox", { name: "Category" }), category);
      await app.user.type(row.getByRole("textbox", { name: "Label" }), label);
      await app.user.type(row.getByRole("textbox", { name: "Amount" }), amount);
    }
    await app.user.click(dialog.getByRole("button", { name: "Save draft" }));
    expect(await screen.findByRole("heading", { name: "Order 42" })).toBeVisible();
    expect(JSON.parse(app.requestsWithMethod("POST").at(-1)?.body ?? "")).toEqual(draft);
  });

  describe("a draft above the available stock", () => {
    const shortage =
      "You can save this draft, but you need more stock to reserve it. Requested 4 pieces. Available now: 3.";

    it("warns while the quantity is typed", async () => {
      const app = setup(null);
      const dialog = await app.action("New shipment");
      await app.chooseLot(dialog, firstLot.reference);
      await app.user.click(await dialog.findByRole("button", { name: "Add lot" }));
      const quantity = dialog.getByRole("spinbutton", { name: "Pieces from Workshop A" });
      await app.user.clear(quantity);
      await app.user.type(quantity, "4");

      expect(dialog.getByText(shortage)).toBeVisible();
      expect(quantity).toHaveAccessibleDescription(shortage);
    });

    it("describes the quantity only while it exceeds the stock", async () => {
      const app = setup({ ...initial, items: [{ lot_id: 11, quantity: 4 }] });
      await app.open();
      const dialog = await app.action("Edit draft");
      const quantity = await dialog.findByRole("spinbutton", { name: "Pieces from Workshop A" });
      await waitFor(() => expect(quantity).toHaveAccessibleDescription(shortage));

      await app.user.clear(quantity);
      await app.user.type(quantity, "3");

      expect(dialog.queryByText(/Available now/)).toBeNull();
      expect(quantity).not.toHaveAttribute("aria-describedby");
    });

    it("still saves the demand", async () => {
      const items = [{ lot_id: 11, quantity: 4 }];
      const app = setup({ ...initial, items: [{ lot_id: 11, quantity: 2 }] });
      app.route({ [`PATCH ${detail}`]: () => app.publish({ ...initial, version: 2, items }) });
      await app.open();
      const dialog = await app.action("Edit draft");
      const quantity = await dialog.findByRole("spinbutton");
      await app.user.clear(quantity);
      await app.user.type(quantity, "4");
      await dialog.findByText(shortage);

      await app.user.click(dialog.getByRole("button", { name: "Save draft" }));

      expect(await screen.findByText("Shipment updated.")).toBeVisible();
      expect(JSON.parse(app.requestsWithMethod("PATCH")[0].body)).toEqual({ version: 1, items });
      expect(await screen.findByText(shortage)).toBeVisible();
    });

    it("counts the pieces a replaced reservation gives back", async () => {
      const app = setup(reserved, {
        routes: { [`GET ${base}/availability?lot_id=11`]: () => json(stock(firstLot, 2)) },
      });
      await app.open();
      const dialog = await app.action("Replace reservation");
      const quantity = await dialog.findByRole("spinbutton", { name: "Pieces from Workshop A" });
      await dialog.findByText("Available including this reservation: 3");
      await app.user.clear(quantity);
      await app.user.type(quantity, "3");
      expect(dialog.queryByText(/Available now/)).toBeNull();

      await app.user.clear(quantity);
      await app.user.type(quantity, "4");

      expect(quantity).toHaveAccessibleDescription(
        "The lot no longer has enough free pieces. Check current availability. Requested 4 pieces. Available now: 3.",
      );
      expect(dialog.queryByText(/You can save this draft/)).toBeNull();
    });

    it("warns beside the reserve command of a saved draft", async () => {
      const app = setup({ ...initial, items: [{ lot_id: 11, quantity: 4 }] });
      await app.open();

      expect(await screen.findByText(shortage)).toBeVisible();
      expect(screen.getByRole("button", { name: "Reserve pieces" })).toBeEnabled();
    });

    it("retries stock that could not be read", async () => {
      let failing = true;
      const app = setup(
        { ...initial, items: [{ lot_id: 11, quantity: 4 }] },
        {
          routes: {
            [`GET ${base}/availability?lot_id=11`]: () =>
              failing ? json({ detail: "unavailable" }, 503) : json(stock(firstLot)),
          },
        },
      );
      await app.open();
      const retry = await screen.findByRole("button", { name: "Retry" });
      expect(screen.queryByText(shortage)).toBeNull();
      failing = false;

      await app.user.click(retry);

      expect(await screen.findByText(shortage)).toBeVisible();
    });

    it("says nothing about a reservation that already holds its pieces", async () => {
      const app = setup(reserved, {
        routes: { [`GET ${base}/availability?lot_id=11`]: () => json(stock(firstLot, 3)) },
      });
      await app.open();
      await screen.findByRole("button", { name: "Replace reservation" });

      expect(screen.queryByText(/Available now/)).toBeNull();
    });
  });

  it("issues the reviewed server allocation as a dispatch receipt", async () => {
    const app = setup(initial);
    const dispatchReview = {
      ...preview,
      version: 2,
      preview_hash: "b".repeat(64),
      availability: [],
    };
    app.route({
      [`POST ${detail}/preview`]: () =>
        json(
          app.requestsWithMethod("POST").some((request) => request.url === `${detail}/reserve`)
            ? dispatchReview
            : preview,
        ),
      [`POST ${detail}/reserve`]: () => app.publish(reserved),
      [`POST ${detail}/dispatch`]: () => app.publish(issued),
    });
    await app.open();
    const reserving = await app.action("Reserve pieces");
    await app.user.click(reserving.getByRole("button", { name: "Review costs" }));
    expect(await reserving.findByText(/Workshop A · 1 free after reservation/)).toBeVisible();
    // Each lot carries its share of the shipping into its own total.
    expect(reserving.getByRole("row", { name: /^Workshop A/ })).toHaveTextContent(/7\.35$/);
    expect(reserving.getByRole("row", { name: /^Shipment total/ })).toHaveTextContent(/12\.01$/);
    await app.user.click(reserving.getByRole("button", { name: "Reserve pieces" }));
    const dispatching = await app.action("Dispatch shipment");
    await app.user.click(dispatching.getByRole("button", { name: "Review costs" }));
    await app.user.click(await dispatching.findByRole("button", { name: "Dispatch shipment" }));
    expect(await screen.findByRole("heading", { name: "Dispatch receipt" })).toBeVisible();
    expect(
      app.requestsWithMethod("POST").map(({ body }) => (body ? JSON.parse(body) : null)),
    ).toEqual([
      null,
      { version: 1, preview_hash: preview.preview_hash },
      null,
      { version: 2, preview_hash: dispatchReview.preview_hash },
    ]);
  });

  it("excludes lots in another currency from the selection", async () => {
    const app = setup(initial);
    await app.open();
    const dialog = await app.action("Edit draft");
    await app.user.click(await dialog.findByRole("button", { name: "Choose a closed lot" }));
    expect(await screen.findByRole("option", { name: /Depleted lot/ })).toBeVisible();
    expect(screen.queryByRole("option", { name: /Japanese lot/ })).toBeNull();
    await app.user.keyboard("{Escape}");
  });

  it("prevents adding a lot with zero free pieces", async () => {
    const app = setup(null);
    const dialog = await app.action("New shipment");
    await app.chooseLot(dialog, depletedLot.reference);
    expect(await dialog.findByRole("button", { name: "Add lot" })).toBeDisabled();
    expect(dialog.getByText(/^0 of \d+ available/)).toBeVisible();
  });

  it("replays the exact command after an uncertain result", async () => {
    const app = setup(initial);
    const keys: (string | null)[] = [];
    app.route({
      [`POST ${detail}/cancel`]: (_url, init) => {
        keys.push(new Headers(init?.headers).get("Idempotency-Key"));
        if (keys.length === 1) return Promise.reject(new TypeError("Failed to fetch"));
        return app.publish({
          ...initial,
          state: "cancelled",
          version: 2,
          change: { ...initial.change, operation: "cancel" },
        });
      },
    });
    await app.open();
    const dialog = await app.action("Cancel shipment");
    await app.user.click(dialog.getByRole("button", { name: "Cancel shipment" }));
    expect(await dialog.findByRole("alert")).toHaveTextContent("may have applied");
    await app.user.click(dialog.getByRole("button", { name: "Retry submission" }));
    expect(await screen.findByRole("button", { name: /^Order 42Cancelled/ })).toBeVisible();
    expect(keys[0]).toBeTruthy();
    expect(keys).toEqual([keys[0], keys[0]]);
    expect(app.requestsWithMethod("POST").map(({ body }) => body)).toEqual([
      '{"version":1}',
      '{"version":1}',
    ]);
  });

  it("keeps local edits through a version conflict until explicit rebase", async () => {
    const app = setup(initial);
    app.route({
      [`PATCH ${detail}`]: (_url, init) => {
        const input = JSON.parse(String(init?.body));
        if (input.version === 1) {
          app.publish({ ...initial, version: 2, reference: "Concurrent reference" });
          return json({ detail: "shipment_version_conflict" }, 412);
        }
        return app.publish({ ...initial, version: 3, reference: input.reference });
      },
    });
    await app.open();
    const dialog = await app.action("Edit draft");
    const reference = dialog.getByRole("textbox", { name: "Order reference (optional)" });
    await app.user.clear(reference);
    await app.user.type(reference, "Edited locally");
    await app.user.click(dialog.getByRole("button", { name: "Save draft" }));
    expect(await dialog.findByRole("alert")).toHaveTextContent("shipment changed");
    const useLatest = await dialog.findByRole("button", { name: shipmentText("useLatest") });
    expect(reference).toHaveValue("Edited locally");
    expect(dialog.getByRole("button", { name: "Save draft" })).toBeDisabled();
    await app.user.click(useLatest);
    await app.user.click(dialog.getByRole("button", { name: "Save draft" }));
    expect(await screen.findByRole("heading", { name: "Edited locally" })).toBeVisible();
  });

  it("shows refreshed capacity after a stale stock review", async () => {
    const app = setup(initial, {
      routes: {
        [`POST ${detail}/preview`]: () =>
          json({ detail: "shipment_insufficient_stock", capacity: { requested: 2, free: 1 } }, 409),
      },
    });
    await app.open();
    const dialog = await app.action("Reserve pieces");
    await app.user.click(dialog.getByRole("button", { name: "Review costs" }));
    expect(await dialog.findByRole("alert")).toHaveTextContent(
      "Requested 2 pieces. Available now: 1.",
    );
    expect(dialog.queryByRole("button", { name: "Reserve pieces" })).toBeNull();
  });

  it("cancels the reserved revision", async () => {
    const app = setup(reserved);
    app.route({
      [`POST ${detail}/cancel`]: () =>
        app.publish({
          ...initial,
          version: 3,
          state: "cancelled",
          change: { ...initial.change, operation: "cancel" },
        }),
    });
    await app.open();
    const dialog = await app.action("Cancel shipment");
    expect(dialog.getByText(/reserved pieces will become available again/)).toBeVisible();
    await app.user.click(dialog.getByRole("button", { name: "Cancel shipment" }));
    expect(await screen.findByRole("button", { name: /^Order 42Cancelled/ })).toBeVisible();
    expect(app.requestsWithMethod("POST").map(({ body }) => JSON.parse(body))).toEqual([
      { version: 2 },
    ]);
  });

  it("replaces a reservation with the reviewed draft", async () => {
    const app = setup(reserved);
    const replacementPreview = { ...preview, version: 2 };
    app.route({
      [`POST ${detail}/preview`]: () => json(replacementPreview),
      [`POST ${detail}/corrections`]: () =>
        app.publish({
          ...reserved,
          version: 3,
          change: { ...reserved.change, operation: "replace", reason: "New address label" },
        }),
    });
    await app.open();
    const dialog = await app.action("Replace reservation");
    await app.user.type(dialog.getByRole("textbox", { name: "Reason" }), "New address label");
    await app.user.click(dialog.getByRole("button", { name: "Review changes" }));
    await app.user.click(await dialog.findByRole("button", { name: "Replace reservation" }));
    expect(await screen.findByText(/New address label/)).toBeVisible();
    const [review, confirmation] = app
      .requestsWithMethod("POST")
      .map(({ body }) => JSON.parse(body));
    expect(review).toEqual({ kind: "replace", reason: "New address label", draft });
    expect(confirmation).toEqual({
      ...review,
      version: 2,
      preview_hash: replacementPreview.preview_hash,
    });
  });

  it("records a physical return with partial restocking", async () => {
    const app = setup(issued);
    const first = { ...a, end: 2 };
    const second = { ...a, start: 2 };
    const effect = { kind: "return", returned: [a], restocked: [first] } as const;
    app.route({
      [`POST ${detail}/preview`]: () => json({ ...preview, version: 3, availability: [], effect }),
      [`POST ${detail}/return`]: () =>
        app.publish({
          ...issued,
          version: 4,
          change: {
            ...issued.change,
            operation: "return",
            adjustment: { ...effect, returned: [a], restocked: [first] },
          },
        }),
    });
    await app.open();
    const dialog = await app.action("Record return");
    await app.user.type(dialog.getByRole("textbox", { name: "Reason" }), "One damaged");
    await app.addRange(dialog, 0);
    await app.addRange(dialog, 0);
    const [firstStart, secondStart] = dialog.getAllByRole("spinbutton", { name: "First piece" });
    const [firstEnd] = dialog.getAllByRole("spinbutton", { name: "Last piece" });
    expect(firstStart).toHaveValue(1);
    await app.user.clear(firstEnd);
    await app.user.type(firstEnd, "1");
    await app.user.clear(secondStart);
    await app.user.type(secondStart, "2");
    await app.user.click(dialog.getAllByRole("checkbox", { name: "Return to available stock" })[0]);
    await app.user.click(dialog.getByRole("button", { name: "Review changes" }));
    await app.user.click(await dialog.findByRole("button", { name: "Record return" }));
    expect(await screen.findByRole("heading", { name: "Restocked pieces" })).toBeVisible();
    expect(JSON.parse(app.requestsWithMethod("POST").at(-1)?.body ?? "")).toMatchObject({
      kind: "return",
      returned: [first, second],
      restocked: [first],
      version: 3,
      preview_hash: preview.preview_hash,
    });
    expect(screen.getAllByText("Postage")[0]).toBeVisible();
  });

  it("posts a selected line credit with exact decimal text", async () => {
    const app = setup(issued);
    const effect = {
      kind: "credit",
      credits: [
        {
          line_id: 2,
          allocation: {
            minor_units: "-10",
            method: "original_balance",
            positions: [{ ...b, minor_units_per_position: "-10" }],
          },
        },
      ],
    } satisfies ShipmentPreview["effect"];
    app.route({
      [`POST ${detail}/preview`]: () => json({ ...preview, version: 3, availability: [], effect }),
      [`POST ${detail}/corrections`]: () =>
        app.publish({
          ...issued,
          version: 4,
          credited_minor_units: "10",
          change: { ...issued.change, operation: "credit", adjustment: effect },
        }),
    });
    await app.open();
    const dialog = await app.action("Issue credit");
    await app.user.type(dialog.getByRole("textbox", { name: "Reason" }), "Refund");
    // The credit opens on one line; it names the expense and the pieces it covers.
    await app.user.selectOptions(dialog.getByRole("combobox", { name: "Expense to credit" }), "2");
    await app.user.type(dialog.getByRole("textbox", { name: "Credit amount (optional)" }), "0,10");
    await app.addRange(dialog, 1);
    await app.user.click(dialog.getByRole("button", { name: "Review changes" }));
    expect(await dialog.findByText(/Postage · -€0\.10/)).toBeVisible();
    await app.user.click(dialog.getByRole("button", { name: "Issue credit" }));
    expect(await screen.findByText(/Credited to date: €0\.10/)).toBeVisible();
    expect(JSON.parse(app.requestsWithMethod("POST").at(-1)?.body ?? "")).toMatchObject({
      kind: "credit",
      credits: [{ line_id: 2, positions: [b], amount: "0.10" }],
      version: 3,
      preview_hash: preview.preview_hash,
    });
  });

  it("opens a revision from the next history page", async () => {
    const app = setup(issued, {
      routes: {
        [`GET ${detail}/history?cursor=0`]: () => json({ items: [initial], next_cursor: 1 }),
        [`GET ${detail}/history?cursor=1`]: () => json({ items: [reserved], next_cursor: null }),
      },
    });
    await app.open();
    await app.user.click(await screen.findByRole("button", { name: "Shipment history" }));
    await app.user.click(await screen.findByRole("button", { name: "Load more" }));
    const revision = await screen.findByRole("button", { name: /^Reserved/ });
    await app.user.click(revision);
    expect(revision).toHaveAttribute("aria-pressed", "true");
    expect(await screen.findByRole("heading", { name: "Reserved pieces" })).toBeVisible();
  });

  it("clears every panel cache entry after a server denies an open panel", async () => {
    const app = setup(issued);
    await app.open();
    expect(await screen.findByRole("heading", { name: "Dispatch receipt" })).toBeVisible();
    app.route({ [`GET ${detail}`]: () => json({ detail: "admin_required" }, 403) });
    await app.user.click(screen.getByRole("button", { name: "Refresh shipments" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("access is no longer available");
    expect(screen.queryByText("Order 42")).toBeNull();
    await waitFor(() => expect(app.client.getQueriesData({ queryKey: ["shipments"] })).toEqual([]));
  });

  it("does not fetch shipments for a non-admin", () => {
    const app = setup(issued, { auth: memberSession() });
    expect(screen.queryByRole("heading", { name: "Shipments" })).toBeNull();
    expect(app.requests()).toEqual([]);
  });

  describe("adjustments", () => {
    function returned(version: number, ranges: (typeof a)[]): ShipmentRead {
      return {
        ...issued,
        version,
        change: {
          ...issued.change,
          operation: "return",
          previous_version: version - 1,
          adjustment: { kind: "return", returned: ranges, restocked: [] },
        },
      };
    }

    function withHistory(...revisions: ShipmentRead[]) {
      const current = revisions.at(-1) ?? issued;
      return setup(current, {
        routes: {
          [`GET ${detail}/history`]: () =>
            json({ items: [initial, reserved, issued, ...revisions], next_cursor: null }),
        },
      });
    }

    it("offers only pieces that were not returned before", async () => {
      const app = withHistory(returned(4, [{ lot_id: 11, start: 2, end: 3 }]));
      await app.open();
      const dialog = await app.action("Record return");
      const range = await dialog.findByRole("combobox", { name: "Choose pieces by lot" });
      expect(within(range).getAllByRole("option")).toHaveLength(3);
      await app.addRange(dialog, 0);
      expect(dialog.getByRole("spinbutton", { name: "First piece" })).toHaveValue(1);
      expect(dialog.getByRole("spinbutton", { name: "Last piece" })).toHaveValue(1);
    });

    it("says when every issued piece came back", async () => {
      const app = withHistory(
        returned(4, [
          { lot_id: 11, start: 1, end: 2 },
          { lot_id: 12, start: 1, end: 2 },
        ]),
        returned(5, [{ lot_id: 11, start: 2, end: 3 }]),
      );
      await app.open();
      const dialog = await app.action("Record return");
      expect(await dialog.findByText(shipmentText("noReturnable"))).toBeVisible();
      expect(dialog.queryByRole("button", { name: "Review changes" })).toBeNull();
    });

    it("retries history that could not be read", async () => {
      const app = setup(issued, {
        routes: { [`GET ${detail}/history`]: () => json({}, 500) },
      });
      await app.open();
      const dialog = await app.action("Record return");
      const retry = await dialog.findByRole("button", { name: "Retry" });
      app.route({
        [`GET ${detail}/history`]: () =>
          json({ items: [initial, reserved, issued], next_cursor: null }),
      });
      await app.user.click(retry);
      expect(await dialog.findByRole("combobox", { name: "Choose pieces by lot" })).toBeVisible();
    });

    it("refuses a return whose last piece precedes its first", async () => {
      const app = setup(issued);
      await app.open();
      const dialog = await app.action("Record return");
      await app.user.type(dialog.getByRole("textbox", { name: "Reason" }), "Damaged");
      await app.addRange(dialog, 0);
      const first = dialog.getByRole("spinbutton", { name: "First piece" });
      await app.user.clear(first);
      await app.user.type(first, "2");
      const last = dialog.getByRole("spinbutton", { name: "Last piece" });
      await app.user.clear(last);
      await app.user.type(last, "1");
      await app.user.click(dialog.getByRole("button", { name: "Review changes" }));
      expect(dialog.getByRole("alert")).toHaveTextContent(shipmentText("invalid"));
      expect(app.requestsWithMethod("POST")).toHaveLength(0);
    });

    it("refuses overlapping returned pieces", async () => {
      const app = setup(issued);
      await app.open();
      const dialog = await app.action("Record return");
      await app.user.type(dialog.getByRole("textbox", { name: "Reason" }), "Damaged");
      await app.addRange(dialog, 0);
      await app.addRange(dialog, 0);
      await app.user.click(dialog.getByRole("button", { name: "Review changes" }));
      expect(dialog.getByRole("alert")).toHaveTextContent(shipmentText("invalid"));
      expect(app.requestsWithMethod("POST")).toHaveLength(0);
    });

    it("withholds credit review until every line covers pieces", async () => {
      const app = setup(issued);
      await app.open();
      const dialog = await app.action("Issue credit");
      const review = dialog.getByRole("button", { name: "Review changes" });
      expect(review).toBeDisabled();
      await app.addRange(dialog, 0);
      expect(review).toBeEnabled();
      await app.user.click(dialog.getByRole("button", { name: "Add credit line" }));
      expect(review).toBeDisabled();
      await app.user.click(dialog.getAllByRole("button", { name: /^Remove · / }).at(-1) ?? review);
      expect(review).toBeEnabled();
    });

    it("refuses a credit line whose last piece precedes its first", async () => {
      const app = setup(issued);
      await app.open();
      const dialog = await app.action("Issue credit");
      await app.user.type(dialog.getByRole("textbox", { name: "Reason" }), "Refund");
      await app.addRange(dialog, 0);
      const first = dialog.getByRole("spinbutton", { name: "First piece" });
      await app.user.clear(first);
      await app.user.type(first, "2");
      const last = dialog.getByRole("spinbutton", { name: "Last piece" });
      await app.user.clear(last);
      await app.user.type(last, "1");
      await app.user.click(dialog.getByRole("button", { name: "Review changes" }));
      expect(dialog.getByRole("alert")).toHaveTextContent(shipmentText("invalid"));
      expect(app.requestsWithMethod("POST")).toHaveLength(0);
    });
  });

  describe("review failures", () => {
    it("asks for a new review when the preview reports another version", async () => {
      const app = setup(reserved);
      app.route({ [`POST ${detail}/preview`]: () => json({ ...preview, version: 9 }) });
      await app.open();
      const dialog = await app.action("Dispatch shipment");
      await app.user.click(dialog.getByRole("button", { name: shipmentText("review") }));
      expect(await dialog.findByRole("alert")).toHaveTextContent(shipmentText("stale"));
    });

    it("rereads the shipment after a conflicting preview", async () => {
      const app = setup(reserved);
      app.route({
        [`POST ${detail}/preview`]: () => json({ detail: "shipment_version_conflict" }, 409),
      });
      await app.open();
      const reads = () => app.requests().filter(({ url }) => url === detail).length;
      const before = reads();
      const dialog = await app.action("Dispatch shipment");
      await app.user.click(dialog.getByRole("button", { name: shipmentText("review") }));
      expect(await dialog.findByRole("alert")).toBeVisible();
      await waitFor(() => expect(reads()).toBeGreaterThan(before));
    });
  });
});
