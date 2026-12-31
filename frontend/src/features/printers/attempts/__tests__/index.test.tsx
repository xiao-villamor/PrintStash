/** Attempt history owns lazy, authorized reads and receipt command recovery. */
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type { AttemptReceipt, ProductionAttempt } from "@/lib/api/attempt-receipts";
import { json, memberSession, renderApp, type RenderAppOptions } from "@/test-support/render";
import { printErrorText } from "@/features/printers/print-error";
import type { PrintJobRead } from "@/types";
import { AttemptHistoryAction } from "..";

const jobPath = "/api/v1/print-jobs/12/attempts";
const attemptPath = "/api/v1/production-attempts/41";

const attempt: ProductionAttempt = {
  id: 41,
  job_id: 12,
  ordinal: 1,
  printer_id: 5,
  state: "failed",
  started_at: "2026-06-03T10:00:00Z",
  finished_at: "2026-06-03T10:15:00Z",
  actual_duration_s: 900,
  plate_index: null,
};

const receipt: AttemptReceipt = {
  attempt_id: 41,
  version: 0,
  receipt_id: null,
  previous_id: null,
  state: "provisional",
  currency: "EUR",
  total: null,
  estimated: true,
  missing: ["electricity", "energy_review"],
  breakdown: { material: "0", machine: "1.25", subtotal: "1.25", expenses: "0" },
  energy: {
    source: "power",
    energy_mwh: 0,
    estimated: true,
    requires_review: true,
    counter_mwh: null,
    power_mwh: 0,
    counter_coverage: null,
    power_coverage: 0.6,
    alternatives: { provider: 200_000 },
    diagnostics: ["power_gap"],
    evidence: {},
    tariff_version: null,
    tariff_currency: null,
    tariff_amount: null,
  },
  manual: { currency: null, material: null, machine: null, electricity: null },
  lines: [],
  reason: null,
  preview_hash: "a".repeat(64),
  created_at: null,
};

function setup(options: RenderAppOptions = {}) {
  const app = renderApp(<AttemptHistoryAction jobId={12} />, {
    ...options,
    routes: {
      [`GET ${jobPath}`]: () => json({ items: [attempt], next_cursor: null }),
      [`GET ${attemptPath}/cost`]: () => json(receipt),
      [`GET ${attemptPath}/proposal`]: () => json(null),
      [`GET ${attemptPath}/energy`]: () => json(receipt.energy),
      ...options.routes,
    },
  });
  const user = userEvent.setup({ delay: null });
  return {
    ...app,
    user,
    async open() {
      await user.click(screen.getByRole("button", { name: "Attempt history" }));
      return within(await screen.findByRole("dialog", { name: "Attempt history" }));
    },
    async selectAttempt() {
      await user.click(await screen.findByRole("button", { name: /^Attempt 1 · Failed/ }));
    },
  };
}

describe("AttemptHistoryAction", () => {
  it("reads job pages on demand before fetching a selected receipt", async () => {
    const app = setup({
      routes: {
        [`GET ${jobPath}?cursor=0`]: () => json({ items: [attempt], next_cursor: 41 }),
        [`GET ${jobPath}?cursor=41`]: () =>
          json({
            items: [{ ...attempt, id: 42, ordinal: 2, state: "completed" }],
            next_cursor: null,
          }),
      },
    });
    expect(app.requests()).toEqual([]);
    const dialog = await app.open();
    await dialog.findByRole("button", { name: /^Attempt 1 · Failed/ });
    fireEvent.click(dialog.getByRole("button", { name: "Load more" }));
    await dialog.findByRole("button", { name: /^Attempt 2 · Completed/ });
    expect(app.requests().map(({ url }) => url)).toEqual([
      `${jobPath}?cursor=0`,
      `${jobPath}?cursor=41`,
    ]);

    await app.selectAttempt();
    expect(await dialog.findByText("Known subtotal")).toBeVisible();
    expect(dialog.getByText("Missing or unresolved").parentElement).toHaveTextContent(
      "Electricity · Energy review",
    );
    expect(
      dialog.queryByText(/review the material cost|calculated automatically/i),
    ).not.toBeInTheDocument();
    expect(dialog.getAllByText("0.000 kWh")[0]).toBeVisible();
    expect(dialog.getByText("60%")).toBeVisible();
    fireEvent.click(dialog.getByText("Alternative readings and diagnostics"));
    expect(dialog.getByText("0.200 kWh")).toBeVisible();
    expect(dialog.getByText("Gap in power readings")).toBeVisible();
    expect(
      app
        .requests()
        .map(({ url }) => url)
        .at(-1),
    ).toBe(`${attemptPath}/cost`);
  });

  it.each([
    [
      "material_source_unavailable",
      "The G-code revision is unavailable. Review the material cost.",
    ],
    ["material_source_changed", "The G-code revision or plate changed. Review the material cost."],
    [
      "material_review",
      "The material cost cannot be calculated automatically. Review the quantity, rate, and currency.",
    ],
  ])("explains material review in the receipt for %s", async (code, message) => {
    const app = setup({
      routes: {
        [`GET ${attemptPath}/cost`]: () =>
          json({ ...receipt, missing: [...receipt.missing, code] }),
      },
    });
    const dialog = await app.open();
    await app.selectAttempt();

    expect(await dialog.findByText(message)).toBeVisible();
    expect(dialog.getByText("Missing or unresolved").parentElement).toHaveTextContent(
      "Electricity · Energy review",
    );
    expect(dialog.queryByText(code, { exact: false })).not.toBeInTheDocument();
  });

  it("exposes energy alone to members", async () => {
    const app = setup({
      auth: memberSession(),
      routes: {
        [`GET ${attemptPath}/cost`]: () => json({ ...receipt, missing: ["material_review"] }),
      },
    });
    const dialog = await app.open();
    await app.selectAttempt();
    expect(await dialog.findByText("Energy evidence")).toBeVisible();
    expect(dialog.queryByText("Cost breakdown")).not.toBeInTheDocument();
    expect(dialog.queryByRole("button", { name: "Reconcile attempt" })).not.toBeInTheDocument();
    expect(app.requests().map(({ url }) => url)).toEqual([
      `${jobPath}?cursor=0`,
      `${attemptPath}/energy`,
    ]);
  });

  it("retries a failed list without reporting it as empty", async () => {
    const app = setup({
      routes: { [`GET ${jobPath}`]: () => json({ detail: "unavailable" }, 503) },
    });
    const dialog = await app.open();
    expect(await dialog.findByRole("alert")).toHaveTextContent("Could not load this print record.");
    app.route({ [`GET ${jobPath}`]: () => json({ items: [], next_cursor: null }) });
    await app.user.click(dialog.getByRole("button", { name: "Retry" }));
    expect(await dialog.findByText("No start recorded for this job.")).toBeVisible();
  });

  it("closes a receipt from a manual correction draft", async () => {
    const closed: AttemptReceipt = {
      ...receipt,
      version: 1,
      receipt_id: 31,
      state: "closed",
      total: "1.30",
      missing: [],
      reason: "Meter log",
      energy: { ...receipt.energy, source: "manual", evidence: { original: receipt.energy } },
    };
    const app = setup({
      routes: {
        [`POST ${attemptPath}/reconcile`]: () => {
          app.route({ [`GET ${attemptPath}/cost`]: () => json(closed) });
          return json(closed);
        },
      },
    });
    const dialog = await app.open();
    await app.selectAttempt();
    fireEvent.click(await dialog.findByRole("button", { name: "Reconcile attempt" }));
    fireEvent.change(dialog.getByRole("textbox", { name: "Manual energy (kWh)" }), {
      target: { value: "0,125001" },
    });
    fireEvent.change(dialog.getByRole("textbox", { name: "Electricity cost override" }), {
      target: { value: "0.05" },
    });
    fireEvent.change(dialog.getByRole("combobox", { name: "Receipt action" }), {
      target: { value: "closed" },
    });
    fireEvent.click(dialog.getByRole("checkbox", { name: "Accept estimated amounts if present" }));
    fireEvent.click(dialog.getByRole("button", { name: "Close receipt" }));
    expect(app.requestsWithMethod("POST")).toHaveLength(0);
    fireEvent.change(dialog.getByRole("textbox", { name: "Reason (required)" }), {
      target: { value: "Meter log" },
    });
    fireEvent.click(dialog.getByRole("button", { name: "Close receipt" }));

    expect(await dialog.findByText("Saved receipt revision 1.")).toBeVisible();
    expect(dialog.getByText("Previous energy reading")).toBeVisible();
    expect(JSON.parse(app.requestsWithMethod("POST")[0].body)).toEqual({
      version: 0,
      preview_hash: "a".repeat(64),
      manual: { electricity: "0.05" },
      energy_kwh: "0.125001",
      reason: "Meter log",
      close: true,
      archive: false,
      accept_estimates: true,
    });
  });

  it("requires a reason to archive an incomplete receipt", async () => {
    const archived: AttemptReceipt = {
      ...receipt,
      version: 1,
      receipt_id: 31,
      state: "incomplete",
      reason: "Meter offline",
    };
    const app = setup({
      routes: {
        [`POST ${attemptPath}/reconcile`]: () => {
          app.route({ [`GET ${attemptPath}/cost`]: () => json(archived) });
          return json(archived);
        },
      },
    });
    const dialog = await app.open();
    await app.selectAttempt();
    fireEvent.click(await dialog.findByRole("button", { name: "Reconcile attempt" }));
    fireEvent.change(dialog.getByRole("combobox", { name: "Receipt action" }), {
      target: { value: "incomplete" },
    });
    fireEvent.click(dialog.getByRole("button", { name: "Archive as incomplete" }));
    expect(app.requestsWithMethod("POST")).toHaveLength(0);
    fireEvent.change(dialog.getByRole("textbox", { name: "Reason (required)" }), {
      target: { value: "Meter offline" },
    });
    fireEvent.click(dialog.getByRole("button", { name: "Archive as incomplete" }));
    expect(await dialog.findByText("Archived incomplete")).toBeVisible();
    expect(JSON.parse(app.requestsWithMethod("POST")[0].body)).toMatchObject({
      close: false,
      archive: true,
      reason: "Meter offline",
    });
  });

  it("replays the exact command after an uncertain save", async () => {
    const commands: { url: string; key: string | null; body: string }[] = [];
    const app = setup({
      routes: {
        [`POST ${attemptPath}/reconcile`]: (url, init) => {
          commands.push({
            url,
            key: new Headers(init?.headers).get("Idempotency-Key"),
            body: String(init?.body),
          });
          return commands.length === 1
            ? json(null, 503)
            : json({ ...receipt, version: 1, receipt_id: 31 });
        },
      },
    });
    const dialog = await app.open();
    await app.selectAttempt();
    await app.user.click(await dialog.findByRole("button", { name: "Reconcile attempt" }));
    await app.user.click(dialog.getByRole("button", { name: "Save reconciliation" }));
    expect(await dialog.findByRole("alert")).toHaveTextContent("The save result is unknown.");
    await app.user.click(dialog.getByRole("button", { name: "Retry save" }));
    expect(await dialog.findByText("Saved receipt revision 1.")).toBeVisible();
    expect(commands).toHaveLength(2);
    expect(commands[0].key).toBeTruthy();
    expect(commands[1]).toEqual(commands[0]);
  });

  it("uses only the selected per-job field with its reason", async () => {
    const field = {
      key: "b".repeat(64),
      provider: "moonraker",
      name: "plug",
      unit: "Wh",
      energy_mwh: 340,
    };
    const app = setup({
      routes: {
        [`GET ${attemptPath}/cost`]: () => json({ ...receipt, energy_fields: [field] }),
        [`POST ${attemptPath}/reconcile`]: () => json({ ...receipt, version: 1 }),
      },
    });
    const dialog = await app.open();
    await app.selectAttempt();
    await app.user.click(await dialog.findByRole("button", { name: "Reconcile attempt" }));
    await app.user.selectOptions(
      dialog.getByRole("combobox", { name: "Printer energy field" }),
      field.key,
    );
    expect(dialog.queryByLabelText("Manual energy (kWh)")).toBeNull();
    await app.user.type(
      dialog.getByRole("textbox", { name: "Reason (required)" }),
      "Plug verified",
    );
    await app.user.click(dialog.getByRole("button", { name: "Save reconciliation" }));
    expect(await dialog.findByText("Saved receipt revision 1.")).toBeVisible();
    const input = JSON.parse(app.requestsWithMethod("POST")[0].body);
    expect(input).toMatchObject({ energy_field: field.key, reason: "Plug verified" });
    expect(input).not.toHaveProperty("energy_kwh");
  });

  it("accepts a reviewed proposal by its own hash on a correction", async () => {
    const closed = { ...receipt, receipt_id: 31, version: 1, state: "closed" };
    const proposed = { ...closed, preview_hash: "d".repeat(64) };
    const app = setup({
      routes: {
        [`GET ${attemptPath}/cost`]: () => json(closed),
        [`GET ${attemptPath}/proposal`]: () => json(proposed),
        "POST /api/v1/cost-receipts/31/corrections": () => json({ ...closed, version: 2 }),
      },
    });
    const dialog = await app.open();
    await app.selectAttempt();
    await app.user.click(await dialog.findByRole("button", { name: "Correct receipt" }));
    await app.user.click(await dialog.findByText("Review new evidence"));
    await app.user.click(dialog.getByRole("checkbox", { name: "Use the reviewed update" }));
    await app.user.type(
      dialog.getByRole("textbox", { name: "Reason (required)" }),
      "Late readings",
    );
    await app.user.click(dialog.getByRole("button", { name: "Save corrected receipt" }));
    expect(await dialog.findByText("Saved receipt revision 2.")).toBeVisible();
    expect(JSON.parse(app.requestsWithMethod("POST")[0].body)).toMatchObject({
      preview_hash: closed.preview_hash,
      proposal_hash: proposed.preview_hash,
    });
  });

  it("keeps a correction draft while reviewing a stale version", async () => {
    const old: AttemptReceipt = { ...receipt, receipt_id: 31, version: 1, state: "closed" };
    const newer: AttemptReceipt = {
      ...old,
      receipt_id: 32,
      version: 2,
      preview_hash: "b".repeat(64),
      reason: "Another operator",
    };
    const app = setup({
      routes: {
        [`GET ${attemptPath}/cost`]: () => json(old),
        "POST /api/v1/cost-receipts/31/corrections": () =>
          json({ detail: "attempt_cost_changed" }, 409),
        "POST /api/v1/cost-receipts/32/corrections": () =>
          json({ ...newer, version: 3, receipt_id: 33 }),
      },
    });
    const dialog = await app.open();
    await app.selectAttempt();
    await app.user.click(await dialog.findByRole("button", { name: "Correct receipt" }));
    await app.user.type(
      dialog.getByRole("textbox", { name: "Reason (required)" }),
      "Operator correction",
    );
    await app.user.click(dialog.getByRole("button", { name: "Save corrected receipt" }));
    expect(await dialog.findByRole("alert")).toHaveTextContent("The receipt changed.");
    app.route({ [`GET ${attemptPath}/cost`]: () => json(newer) });
    await app.user.click(dialog.getByRole("button", { name: "Review latest receipt" }));
    expect(await dialog.findByText("Another operator")).toBeVisible();
    expect(dialog.getByRole("textbox", { name: "Reason (required)" })).toHaveValue(
      "Operator correction",
    );
    await app.user.click(dialog.getByRole("button", { name: "Save corrected receipt" }));
    expect(await dialog.findByText("Saved receipt revision 3.")).toBeVisible();
    const [first, second] = app.requestsWithMethod("POST");
    expect(first.url).toBe("/api/v1/cost-receipts/31/corrections");
    expect(second.url).toBe("/api/v1/cost-receipts/32/corrections");
    expect(JSON.parse(second.body)).toMatchObject({
      version: 2,
      preview_hash: "b".repeat(64),
      reason: "Operator correction",
      close: true,
    });
  });

  it("opens a paginated saved revision on demand", async () => {
    const older: AttemptReceipt = {
      ...receipt,
      version: 1,
      receipt_id: 31,
      reason: "Original meter log",
    };
    const current: AttemptReceipt = {
      ...older,
      version: 2,
      receipt_id: 32,
      reason: "Updated meter log",
    };
    const app = setup({
      routes: {
        [`GET ${attemptPath}/cost`]: () => json(current),
        "GET /api/v1/cost-receipts/32/history": () => json({ items: [current], next_cursor: 32 }),
        "GET /api/v1/cost-receipts/32/history?cursor=32": () =>
          json({ items: [older], next_cursor: null }),
      },
    });
    const dialog = await app.open();
    await app.selectAttempt();
    const history = await dialog.findByRole("button", { name: "Receipt history" });
    expect(app.requests().map(({ url }) => url)).toEqual([
      `${jobPath}?cursor=0`,
      `${attemptPath}/cost`,
    ]);
    await app.user.click(history);
    await app.user.click(await dialog.findByRole("button", { name: "Load more" }));
    await app.user.click(await dialog.findByRole("button", { name: /^Revision 1 ·/ }));
    expect(dialog.getByText("Original meter log")).toBeVisible();
  });

  describe("receipt command failures", () => {
    async function saveFailing(status: number, detail: string) {
      const app = setup({
        routes: { [`POST ${attemptPath}/reconcile`]: () => json({ detail }, status) },
      });
      const dialog = await app.open();
      await app.selectAttempt();
      await app.user.click(await dialog.findByRole("button", { name: "Reconcile attempt" }));
      await app.user.click(dialog.getByRole("button", { name: "Save reconciliation" }));
      return dialog.findByRole("alert");
    }

    it.each([
      [409, "proposal_changed", "The receipt changed."],
      [409, "energy_field_changed", "The receipt changed."],
      [409, "closed_receipt_requires_correction", "The receipt changed."],
      [409, "correction_requires_current_receipt", "The receipt changed."],
      [409, "idempotency_key_conflict", "The receipt changed."],
      [409, "attempt_cost_incomplete", "Resolve the missing items before closing the receipt."],
      [409, "accept_estimates_required", "Accept estimated amounts before closing the receipt."],
      [422, "currency_mismatch", "The currency must match the recorded costs or tariff."],
      [
        422,
        "combined_machine_requires_replacement",
        "Enter a machine cost excluding electricity before adding a separate electricity cost.",
      ],
      [403, "unknown", "Access to this print record was denied."],
      [400, "unknown", "Check the entered amounts and expense lines."],
      [422, "unknown", "Check the entered amounts and expense lines."],
      [404, "unknown", "Could not save the receipt."],
    ])("explains a %i %s refusal", async (status, detail, message) => {
      expect(await saveFailing(status, detail)).toHaveTextContent(message);
    });

    it("keeps the draft when the latest receipt cannot be read", async () => {
      const app = setup({
        routes: {
          [`POST ${attemptPath}/reconcile`]: () => json({ detail: "proposal_changed" }, 409),
        },
      });
      const dialog = await app.open();
      await app.selectAttempt();
      await app.user.click(await dialog.findByRole("button", { name: "Reconcile attempt" }));
      await app.user.click(dialog.getByRole("button", { name: "Save reconciliation" }));
      expect(await dialog.findByRole("alert")).toHaveTextContent("The receipt changed.");
      app.route({ [`GET ${attemptPath}/cost`]: () => json({ detail: "boom" }, 500) });
      await app.user.click(dialog.getByRole("button", { name: "Review latest receipt" }));
      expect(await dialog.findByText("Could not load this print record.")).toBeVisible();
    });
  });

  it("asks for the currency of a receipt without one", async () => {
    const app = setup({
      routes: {
        [`GET ${attemptPath}/cost`]: () => json({ ...receipt, currency: null }),
        [`POST ${attemptPath}/reconcile`]: () => json({ ...receipt, version: 1 }),
      },
    });
    const dialog = await app.open();
    await app.selectAttempt();
    await app.user.click(await dialog.findByRole("button", { name: "Reconcile attempt" }));
    await app.user.type(dialog.getByRole("textbox", { name: "Currency" }), "usd");
    expect(dialog.getByRole("textbox", { name: "Currency" })).toHaveValue("USD");
    await app.user.type(dialog.getByRole("textbox", { name: "Reason (required)" }), "Invoice");
    await app.user.click(dialog.getByRole("button", { name: "Save reconciliation" }));
    expect(await dialog.findByText("Saved receipt revision 1.")).toBeVisible();
    expect(JSON.parse(app.requestsWithMethod("POST")[0].body)).toMatchObject({
      manual: { currency: "USD" },
    });
  });
});

describe("the duration of an attempt", () => {
  it.each([
    {
      run: "a completed run",
      window: { started_at: "2026-12-30T07:32:54Z", finished_at: "2026-12-30T07:33:33Z" },
      state: "completed" as const,
      shown: "39s",
    },
    {
      run: "a cancelled run",
      window: { started_at: "2026-12-30T07:34:55Z", finished_at: "2026-12-30T07:43:10Z" },
      state: "cancelled" as const,
      shown: "8m 15s",
    },
    {
      run: "a run whose start is unknown",
      window: { started_at: null, finished_at: "2026-12-30T07:43:10Z" },
      state: "completed" as const,
      shown: "Not recorded",
    },
  ])("shows $shown for $run", async ({ window, state, shown }) => {
    const recorded = { ...attempt, ...window, state, actual_duration_s: null };
    const app = setup({
      routes: { [`GET ${jobPath}`]: () => json({ items: [recorded], next_cursor: null }) },
    });
    const dialog = await app.open();

    await app.user.click(await dialog.findByRole("button", { name: /Attempt 1/ }));

    const label = await dialog.findByText("Duration");
    expect(label.parentElement).toHaveTextContent(`Duration${shown}`);
  });

  it.each([
    {
      run: "an end noticed two days later",
      evidence: { elapsed_known: false, actual_duration_s: null },
      shown: "Not recorded",
    },
    {
      run: "an unwatched end with a measured zero",
      evidence: { elapsed_known: false, actual_duration_s: 0 },
      shown: "0s",
    },
    {
      run: "a watched two-day run",
      evidence: { elapsed_known: true, actual_duration_s: null },
      shown: "48h 0m",
    },
  ])("keeps the dates of $run beside $shown", async ({ evidence, shown }) => {
    const recorded = {
      ...attempt,
      state: "completed" as const,
      started_at: "2026-12-28T12:00:00Z",
      finished_at: "2026-12-30T12:00:00Z",
      ...evidence,
    };
    const app = setup({
      routes: { [`GET ${jobPath}`]: () => json({ items: [recorded], next_cursor: null }) },
    });
    const dialog = await app.open();

    await app.user.click(await dialog.findByRole("button", { name: /Attempt 1/ }));

    const label = await dialog.findByText("Duration");
    expect(label.parentElement).toHaveTextContent(`Duration${shown}`);
    expect(dialog.getByText("Started").parentElement).toHaveTextContent("Dec 28");
    expect(dialog.getByText("Finished").parentElement).toHaveTextContent("Dec 30");
  });
});

describe("the targets a job tried before", () => {
  const earlier: NonNullable<PrintJobRead["earlier_attempts"]> = [
    {
      printer_id: 7,
      printer_name: "P2S",
      error: "file_blob_missing",
      failed_at: "2026-12-30T12:16:09Z",
    },
    { printer_id: 8, printer_name: "H2S", error: null, failed_at: "2026-12-30T12:20:00Z" },
  ];

  async function openWith(items: ProductionAttempt[], targets = earlier) {
    renderApp(<AttemptHistoryAction jobId={12} earlier={targets} />, {
      routes: { [`GET ${jobPath}`]: json({ items, next_cursor: null }) },
    });
    await userEvent.click(screen.getByRole("button", { name: "Attempt history" }));
    return within(await screen.findByRole("dialog", { name: "Attempt history" }));
  }

  it("lists when each printer failed, with its reason, beside the starts", async () => {
    const dialog = await openWith([attempt]);
    const list = within(await dialog.findByRole("list", { name: "Earlier attempts" }));
    const [first, second] = list.getAllByRole("listitem");

    expect(first).toHaveTextContent(/P2S.*Dec 30, 2026/);
    expect(first).toHaveTextContent(printErrorText("file_blob_missing"));
    expect(second).toHaveTextContent(/H2S.*Dec 30, 2026/);
    expect(second).toHaveTextContent(
      "The reason was not received. Check the printer's screen and log.",
    );
    expect(await dialog.findByRole("button", { name: /Attempt 1/ })).toBeVisible();
  });

  it("does not name a printer the reader may not see", async () => {
    const hidden = { ...earlier[0], printer_id: null, printer_name: null };
    const dialog = await openWith([], [hidden]);
    const list = within(await dialog.findByRole("list", { name: "Earlier attempts" }));

    expect(list.getByRole("listitem")).toHaveTextContent(/^PrinterDec 30, 2026/);
  });

  it("lists them for a job that never started", async () => {
    const dialog = await openWith([]);

    expect(await dialog.findByRole("list", { name: "Earlier attempts" })).toBeVisible();
    await waitFor(() => expect(dialog.queryByRole("status")).not.toBeInTheDocument());
    expect(dialog.queryByText("No start recorded for this job.")).not.toBeInTheDocument();
  });
});
