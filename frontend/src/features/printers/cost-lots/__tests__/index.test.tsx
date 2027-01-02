/** Administrative lot workflows use server evidence and replay the submitted intent on response loss. */
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { describe, expect, it } from "vitest";
import type {
  CostLot,
  CostLotCandidate,
  CostLotPreview,
  CostLotReceipt,
} from "@/lib/api/cost-lots";
import {
  adminSession,
  json,
  memberSession,
  renderApp,
  type RenderAppOptions,
  type RouteTable,
} from "@/test-support/render";
import { useRouter, useSearchParams } from "@/lib/navigation";
import { AuthContext } from "@/lib/auth-context";
import { lotText } from "../text";
import { CostLotsPanel } from "..";

const path = "/api/v1/cost-lots";
const lotPath = `${path}/12`;
const first = `${path}?cursor=0&limit=50`;
const candidatesPath = `${path}/candidates?cursor=0&limit=50`;
const moment = "2026-06-03T10:15:00Z";
const failure: CostLotCandidate = {
  id: 41,
  historical_job_id: 7,
  ordinal: 1,
  model_id: 5,
  model_name: "Bracket",
  remote_filename: "bracket.gcode",
  printer_id: 2,
  printer_name: "Workshop SV08",
  state: "failed",
  outcome_unknown: false,
  finished_at: moment,
  build_id: null,
};
const retry: CostLotCandidate = { ...failure, id: 42, ordinal: 2, state: "completed" };
const draft: CostLot = {
  id: 12,
  reference: "Workshop run",
  currency: "EUR",
  state: "draft",
  version: 1,
  accepted_units: 0,
  total: null,
  cost_per_unit: null,
  available_units: null,
  build_id: null,
  closed_at: null,
  created_at: moment,
  attempt_ids: [41, 42],
  lot_lines: [],
  piece_lines: [],
  confirmation: null,
  receipt: null,
  attempt_labels: [
    {
      attempt_id: 41,
      model_name: "Bracket",
      printer_name: "Workshop SV08",
      file_name: "bracket.gcode",
    },
    {
      attempt_id: 42,
      model_name: "Bracket",
      printer_name: "Workshop SV08",
      file_name: "bracket.gcode",
    },
  ],
};

const pending: CostLotPreview = {
  id: 12,
  version: 1,
  reference: draft.reference,
  currency: "EUR",
  currency_exponent: 2,
  calculation_version: 1,
  allocation_version: 1,
  allocation_method: "quotient_remainder",
  preview_hash: "a".repeat(64),
  evidence: {
    attempts: [
      {
        attempt_id: 41,
        historical_job_id: 7,
        ordinal: 1,
        model_id: 5,
        file_id: 8,
        printer_id: 2,
        plate_index: 1,
        state: "failed",
        outcome_unknown: false,
        started_at: null,
        finished_at: moment,
      },
      {
        attempt_id: 42,
        historical_job_id: 7,
        ordinal: 2,
        model_id: 5,
        file_id: 8,
        printer_id: 2,
        plate_index: 1,
        state: "completed",
        outcome_unknown: false,
        started_at: null,
        finished_at: moment,
      },
    ],
    assembly: null,
    blockers: [],
  },
  output_confirmed: false,
  produced_units: null,
  accepted_units: null,
  rejected_units: null,
  attempts: [
    {
      attempt_id: 41,
      version: 1,
      currency: "EUR",
      total: "3.000000",
      estimated: false,
      missing: [],
      breakdown: {
        material: "2.000000",
        machine: "1.000000",
        electricity: "0.000000",
        subtotal: "3.000000",
      },
    },
    {
      attempt_id: 42,
      version: 2,
      currency: "EUR",
      total: "5.000000",
      estimated: true,
      missing: [],
      breakdown: {
        material: "3.000000",
        machine: "1.000000",
        electricity: "1.000000",
        subtotal: "5.000000",
      },
    },
  ],
  lot_lines: [],
  piece_lines: [
    { line: { kind: "fixed", label: "Bag", category: "packaging", amount: "0.10" }, amount: null },
  ],
  missing: ["cost_lot_output_unconfirmed"],
  known_subtotal: "8.000000",
  total: null,
  estimated: true,
  loss: false,
  cost_per_unit: null,
  positions: [],
  posted_minor_units: null,
  rounding_adjustment: null,
};
const reviewed: CostLotPreview = {
  ...pending,
  version: 2,
  preview_hash: "b".repeat(64),
  output_confirmed: true,
  produced_units: 5,
  accepted_units: 4,
  rejected_units: 1,
  lot_lines: [
    {
      line: { kind: "fixed", label: "Setup", category: "labor", amount: "1.00" },
      amount: "1.000000",
    },
  ],
  piece_lines: [
    {
      line: { kind: "fixed", label: "Bag", category: "packaging", amount: "0.10" },
      amount: "0.400000",
    },
  ],
  missing: [],
  known_subtotal: "9.400000",
  total: "9.400000",
  cost_per_unit: "2.350000",
  positions: [{ start: 1, end: 5, minor_units_per_position: "235" }],
  posted_minor_units: "940",
  rounding_adjustment: "0.000000",
};
const confirmed: CostLot = {
  ...draft,
  version: 2,
  accepted_units: 4,
  confirmation: {
    produced_units: 5,
    accepted_units: 4,
    rejected_units: 1,
    confirmed_by: 1,
    confirmed_at: moment,
    evidence: reviewed.evidence,
  },
};
const receipt: CostLotReceipt = {
  ...reviewed,
  closed_at: moment,
  closed_by: 1,
  accepted_estimates: true,
};
const closed: CostLot = {
  ...confirmed,
  version: 3,
  state: "closed",
  closed_at: moment,
  total: reviewed.total,
  cost_per_unit: reviewed.cost_per_unit,
  available_units: 4,
  receipt,
};
const completedPrint = /^bracket\.gcode · Bracket · Workshop SV08 · Completed/;
const failedPrint = /^bracket\.gcode · Bracket · Workshop SV08 · Failed/;

/** The reading under a headline figure of the lot. */
function headline(label: string) {
  return screen.getAllByTitle(label)[0]?.nextElementSibling;
}

function setup({ children, ...options }: RenderAppOptions & { children?: ReactNode } = {}) {
  const panel = (
    <>
      <CostLotsPanel />
      {children}
    </>
  );
  const app = renderApp(panel, {
    ...options,
    routes: {
      [`GET ${first}`]: () => json({ items: [draft], next_cursor: null }),
      [`GET ${lotPath}`]: () => json(draft),
      [`GET ${candidatesPath}`]: () => json({ items: [retry, failure], next_cursor: null }),
      [`POST ${lotPath}/preview`]: () => json(pending),
      ...options.routes,
    },
  });
  const user = userEvent.setup({ delay: null });
  return {
    ...app,
    user,
    async open() {
      await user.click(await screen.findByRole("button", { name: /^Workshop run/ }));
      await screen.findByRole("button", { name: /^(Preview lot|Refresh preview)$/ });
    },
    /** Waits for the preview a draft loads on entry, or asks for one when none is shown. */
    async preview() {
      const button = await screen.findByRole("button", {
        name: /^(Preview lot|Refresh preview)$/,
      });
      await waitFor(() => expect(button).toBeEnabled());
      if (button.textContent === "Preview lot") await user.click(button);
      await waitFor(() =>
        expect(screen.getByRole("button", { name: "Refresh preview" })).toBeEnabled(),
      );
    },
  };
}

describe("CostLotsPanel", () => {
  it("uses server cursors for lot pagination", async () => {
    const app = setup({
      routes: {
        [`GET ${first}`]: () => json({ items: [draft], next_cursor: 12 }),
        [`GET ${path}?cursor=12&limit=50`]: () =>
          json({ items: [{ ...closed, id: 20, reference: "Second lot" }], next_cursor: null }),
      },
    });
    await app.user.click(await screen.findByRole("button", { name: "Load more lots" }));
    expect(await screen.findByRole("row", { name: /^Second lot/ })).toHaveTextContent("Closed");
    expect(screen.getByRole("row", { name: /^Second lot/ })).toHaveTextContent("4 / 4");
    expect(screen.getByRole("button", { name: /^Workshop run/ })).toBeVisible();
    expect(screen.queryByRole("button", { name: "Load more lots" })).not.toBeInTheDocument();
  });

  it("keeps physical attempts selected after searching another candidate page", async () => {
    const app = setup({
      routes: {
        [`GET ${candidatesPath}`]: () => json({ items: [retry], next_cursor: 42 }),
        [`GET ${path}/candidates?cursor=42&limit=50`]: () =>
          json({ items: [failure], next_cursor: null }),
        [`GET ${candidatesPath}&q=filter`]: () => json({ items: [], next_cursor: null }),
        [`POST ${path}`]: () => json(draft, 201),
      },
    });
    await app.user.click(screen.getByRole("button", { name: "New lot" }));
    await app.user.type(screen.getByRole("textbox", { name: "Lot reference" }), draft.reference);
    await app.user.clear(screen.getByRole("textbox", { name: "Currency code" }));
    await app.user.type(screen.getByRole("textbox", { name: "Currency code" }), "eur");
    await app.user.click(await screen.findByRole("checkbox", { name: completedPrint }));
    await app.user.click(screen.getByRole("button", { name: "Load more prints" }));
    await app.user.click(await screen.findByRole("checkbox", { name: failedPrint }));
    await app.user.type(screen.getByRole("searchbox", { name: "Search prints" }), "filter{Enter}");
    expect(await screen.findByText("No finished prints match this search.")).toBeVisible();
    expect(screen.getByText("Selected prints (2)")).toBeVisible();
    await app.user.click(screen.getByRole("button", { name: "Save draft" }));
    expect(await screen.findByRole("heading", { name: draft.reference })).toBeVisible();
    expect(JSON.parse(app.requestsWithMethod("POST")[0].body)).toEqual({
      reference: draft.reference,
      currency: "EUR",
      build_id: null,
      lot_lines: [],
      piece_lines: [],
      attempt_ids: [41, 42],
    });
  });

  it("uses confirmed yield to close the reviewed server costs with express estimate consent", async () => {
    let saved = draft;
    const app = setup({
      routes: {
        [`GET ${lotPath}`]: () => json(saved),
        [`POST ${lotPath}/preview`]: () => json(saved.version === 1 ? pending : reviewed),
        [`POST ${lotPath}/confirm-output`]: () => {
          saved = confirmed;
          return json(saved);
        },
        [`POST ${lotPath}/close`]: () => {
          saved = closed;
          return json(saved);
        },
      },
    });
    await app.open();
    await app.preview();
    // Each print reads by its file, printer, outcome and cost.
    expect(screen.getByRole("row", { name: /Failed/ })).toHaveTextContent(
      /^bracket\.gcode · Plate 1Workshop SV08.*Failed2\.001\.000\.003\.00$/,
    );
    expect(screen.getByRole("row", { name: /Completed/ })).toHaveTextContent(
      /Completed3\.001\.001\.005\.00Estimated$/,
    );
    await app.user.type(screen.getByRole("textbox", { name: "Produced" }), "5");
    await app.user.type(screen.getByRole("textbox", { name: "Accepted" }), "6");
    expect(screen.getByRole("button", { name: "Confirm quantities" })).toBeDisabled();
    await app.user.clear(screen.getByRole("textbox", { name: "Accepted" }));
    await app.user.type(screen.getByRole("textbox", { name: "Accepted" }), "4");
    await app.user.click(screen.getByRole("button", { name: "Confirm quantities" }));
    await screen.findByText("Output confirmed. Review the updated costs before closing.");
    const confirmation = app
      .requestsWithMethod("POST")
      .findLast(({ url }) => url.endsWith("/confirm-output"));
    expect(JSON.parse(confirmation?.body ?? "")).toEqual({
      version: 1,
      preview_hash: pending.preview_hash,
      produced_units: 5,
      accepted_units: 4,
    });
    await app.preview();
    expect(headline("Cost per accepted piece")).toHaveTextContent("€2.35");
    expect(screen.getByRole("row", { name: /^Bag/ })).toHaveTextContent(/0\.40$/);
    expect(screen.getByRole("button", { name: "Close lot" })).toBeDisabled();
    await app.user.click(
      screen.getByRole("checkbox", { name: "I accept the estimated costs in this preview." }),
    );
    await app.user.click(screen.getByRole("button", { name: "Close lot" }));
    const dialog = within(screen.getByRole("dialog", { name: "Close lot" }));
    await app.user.click(dialog.getByRole("button", { name: "Close lot" }));
    expect(await screen.findByText("Estimates accepted at closing.")).toBeVisible();
    expect(screen.getByRole("heading", { name: draft.reference }).parentElement).toHaveTextContent(
      "Closed",
    );
    expect(screen.queryByRole("button", { name: "Close lot" })).toBeNull();
    expect(JSON.parse(app.requestsWithMethod("POST").at(-1)?.body ?? "")).toEqual({
      version: 2,
      preview_hash: reviewed.preview_hash,
      accept_estimates: true,
    });
  });

  it("allows explicit loss closure without cost per piece or positions", async () => {
    const loss = {
      ...reviewed,
      produced_units: 0,
      accepted_units: 0,
      rejected_units: 0,
      total: "8.000000",
      cost_per_unit: null,
      estimated: false,
      loss: true,
      positions: [],
      posted_minor_units: null,
    };
    let saved = { ...confirmed, accepted_units: 0 };
    const app = setup({
      routes: {
        [`GET ${lotPath}`]: () => json(saved),
        [`POST ${lotPath}/preview`]: () => json(loss),
        [`POST ${lotPath}/close`]: () => {
          saved = {
            ...closed,
            accepted_units: 0,
            receipt: { ...receipt, ...loss, accepted_estimates: false },
          };
          return json(saved);
        },
      },
    });
    await app.open();
    await app.preview();
    // A loss has no cost per piece: the whole lot cost reads as the loss.
    expect(screen.queryByTitle("Cost per accepted piece")).toBeNull();
    expect(headline("Loss")).toHaveTextContent("€8.00");
    await app.user.click(screen.getByRole("button", { name: "Close as loss" }));
    await app.user.click(
      within(screen.getByRole("dialog", { name: "Close as loss" })).getByRole("button", {
        name: "Close as loss",
      }),
    );
    await waitFor(() => expect(screen.queryByRole("button", { name: "Close as loss" })).toBeNull());
    expect(screen.getByText(lotText("loss"))).toBeVisible();
  });

  it("links an assembly explicitly when selecting attempts for multiple component models", async () => {
    const app = setup({
      routes: {
        [`GET ${candidatesPath}`]: () =>
          json({
            items: [
              { ...retry, build_id: 9 },
              { ...failure, model_id: 8, build_id: 9, remote_filename: "fastener.gcode" },
            ],
            next_cursor: null,
          }),
        "GET /api/v1/multipart-builds/9": () => json({ id: 9, name: "Bracket assembly" }),
        [`POST ${path}`]: () => json({ ...draft, build_id: 9 }, 201),
      },
    });
    await app.user.click(screen.getByRole("button", { name: "New lot" }));
    await app.user.type(screen.getByRole("textbox", { name: "Lot reference" }), draft.reference);
    await app.user.clear(screen.getByRole("textbox", { name: "Currency code" }));
    await app.user.type(screen.getByRole("textbox", { name: "Currency code" }), "EUR");
    const selector = (await screen.findAllByRole("button", { name: lotText("assemblySelect") }))[0];
    await app.user.click(selector);
    expect(await screen.findByText("Bracket assembly")).toBeVisible();
    await app.user.click(screen.getByRole("checkbox", { name: /fastener.gcode/ }));
    await app.user.click(screen.getByRole("button", { name: "Save draft" }));
    await screen.findByRole("heading", { name: draft.reference });
    expect(JSON.parse(app.requestsWithMethod("POST")[0].body)).toMatchObject({
      build_id: 9,
      attempt_ids: [41, 42],
    });
  });

  it("blocks assembly quantities until components are confirmed", async () => {
    const assembly = {
      build_id: 9,
      version: 1,
      requested_units: 4,
      max_complete_units: 0,
      components: [
        {
          id: 1,
          name: "Bracket",
          units_per_object: 2,
          valid_units: 0,
          attempts: [
            {
              id: 1,
              historical_job_id: 7,
              physical_attempt_id: 42,
              version: 1,
              planned_units: 4,
              valid_units: null,
              confirmed_at: null,
            },
          ],
        },
      ],
    };
    let preview = {
      ...pending,
      evidence: {
        ...pending.evidence,
        assembly,
        blockers: ["cost_lot_build_components_unconfirmed"],
      },
      missing: ["cost_lot_build_components_unconfirmed"],
    };
    const app = setup({ routes: { [`POST ${lotPath}/preview`]: () => json(preview) } });
    await app.open();
    await app.preview();
    expect(screen.getByText("Bracket")).toBeVisible();
    expect(screen.getByText(/confirmation pending/)).toBeVisible();
    expect(screen.getByRole("textbox", { name: "Produced" })).toBeDisabled();
    preview = {
      ...preview,
      missing: [],
      evidence: {
        ...preview.evidence,
        blockers: [],
        assembly: { ...assembly, max_complete_units: 2 },
      },
    };
    await app.user.click(screen.getByRole("button", { name: "Refresh preview" }));
    await waitFor(() => expect(screen.getByRole("textbox", { name: "Produced" })).toBeEnabled());
    await app.user.type(screen.getByRole("textbox", { name: "Produced" }), "3");
    await app.user.type(screen.getByRole("textbox", { name: "Accepted" }), "2");
    expect(screen.getByText("Produced units exceed the confirmed assembly maximum.")).toBeVisible();
    expect(screen.getByRole("button", { name: "Confirm quantities" })).toBeDisabled();
  });

  it.each([
    { unknown: false, outcome: "Failed", failed: true },
    { unknown: true, outcome: "Print outcome unknown", failed: false },
  ])("counts a print as failed only when its end is known: $outcome", async (row) => {
    const [first, ...rest] = reviewed.evidence.attempts;
    const attempts = [{ ...first, outcome_unknown: row.unknown }, ...rest];
    const app = setup({
      routes: {
        [`GET ${lotPath}`]: () => json(confirmed),
        [`POST ${lotPath}/preview`]: () =>
          json({ ...reviewed, evidence: { ...reviewed.evidence, attempts } }),
      },
    });
    await app.open();
    await app.preview();
    expect(screen.getByText(row.outcome)).toBeVisible();
    expect(screen.queryByText(/1 failed/) !== null).toBe(row.failed);
  });

  it("preserves partial costs without closing for a missing attempt cost", async () => {
    const app = setup({
      routes: {
        [`GET ${lotPath}`]: () => json(confirmed),
        [`POST ${lotPath}/preview`]: () =>
          json({
            ...reviewed,
            total: null,
            known_subtotal: "0.000000",
            cost_per_unit: null,
            positions: [],
            missing: ["cost_lot_attempt_cost_missing", "electricity"],
            attempts: [
              {
                ...pending.attempts[0],
                total: null,
                missing: ["electricity"],
                breakdown: { material: "0.000000", subtotal: "0.000000" },
              },
            ],
          }),
      },
    });
    await app.open();
    await app.preview();
    expect(headline("Known cost so far")).toHaveTextContent("€0.00");
    // The print's own step names the missing cost and where to set it.
    expect(screen.getByText("1 print has no electricity cost.")).toBeVisible();
    expect(screen.getByRole("link", { name: "Set an electricity tariff" })).toBeVisible();
    expect(screen.queryByRole("button", { name: "Close lot" })).not.toBeInTheDocument();
  });

  it("replays the exact close command after losing the response", async () => {
    const calls: { key: string | null; body: RequestInit["body"] }[] = [];
    let saved = confirmed;
    const app = setup({
      routes: {
        [`GET ${lotPath}`]: () => json(saved),
        [`POST ${lotPath}/preview`]: () => json(reviewed),
        [`POST ${lotPath}/close`]: (_url, init) => {
          calls.push({ key: new Headers(init?.headers).get("Idempotency-Key"), body: init?.body });
          saved = closed;
          if (calls.length === 1) throw new TypeError("Connection lost");
          return json(saved);
        },
      },
    });
    await app.open();
    await app.preview();
    await app.user.click(
      screen.getByRole("checkbox", { name: "I accept the estimated costs in this preview." }),
    );
    await app.user.click(screen.getByRole("button", { name: "Close lot" }));
    await app.user.click(
      within(screen.getByRole("dialog", { name: "Close lot" })).getByRole("button", {
        name: "Close lot",
      }),
    );
    await app.user.click(await screen.findByRole("button", { name: "Retry original request" }));
    await waitFor(() => expect(screen.queryByRole("button", { name: "Close lot" })).toBeNull());
    expect(calls[0].key).toMatch(/^[a-f0-9]{32}$/);
    expect(calls[1]).toEqual(calls[0]);
  });

  it("retains quantity inputs when review evidence changes", async () => {
    const app = setup({
      routes: {
        [`POST ${lotPath}/confirm-output`]: () => json({ detail: "cost_lot_preview_changed" }, 409),
      },
    });
    await app.open();
    await app.preview();
    await app.user.type(screen.getByRole("textbox", { name: "Produced" }), "2");
    await app.user.type(screen.getByRole("textbox", { name: "Accepted" }), "1");
    await app.user.click(screen.getByRole("button", { name: "Confirm quantities" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Request a new preview");
    await app.preview();
    expect(screen.getByRole("textbox", { name: "Accepted" })).toHaveValue("1");
  });

  it("rebases a rejected edit onto a reviewed version without overwriting untouched fields", async () => {
    let saved = draft;
    const app = setup({
      routes: {
        [`GET ${lotPath}`]: () => json(saved),
        [`PATCH ${lotPath}`]: () => {
          if (saved.version === 1) {
            saved = { ...draft, currency: "USD", version: 2 };
            return json({ detail: "cost_lot_version_conflict" }, 409);
          }
          saved = { ...saved, reference: "Updated run", version: 3 };
          return json(saved);
        },
      },
    });
    await app.open();
    await app.user.click(screen.getByRole("button", { name: "Edit draft" }));
    const reference = screen.getByRole("textbox", { name: "Lot reference" });
    await app.user.clear(reference);
    await app.user.type(reference, "Updated run");
    await app.user.click(screen.getByRole("button", { name: "Save draft" }));
    const rebase = await screen.findByRole("button", { name: lotText("keepEdits") });
    expect(reference).toHaveValue("Updated run");
    expect(screen.getByRole("button", { name: "Save draft" })).toBeDisabled();
    await app.user.click(rebase);
    expect(screen.getByRole("textbox", { name: "Currency code" })).toHaveValue("USD");
    await app.user.click(screen.getByRole("button", { name: "Save draft" }));
    expect(await screen.findByRole("heading", { name: "Updated run" })).toBeVisible();
    expect(app.requestsWithMethod("PATCH").map(({ body }) => JSON.parse(body))).toEqual([
      { version: 1, reference: "Updated run" },
      { version: 2, reference: "Updated run" },
    ]);
  });

  it("archives a draft only after confirmation", async () => {
    let saved = draft;
    const app = setup({
      routes: {
        [`GET ${lotPath}`]: () => json(saved),
        [`POST ${lotPath}/archive`]: () => {
          saved = { ...draft, version: 2, state: "archived" };
          return json(saved);
        },
      },
    });
    await app.open();
    const archives = () =>
      app.requestsWithMethod("POST").filter(({ url }) => url.endsWith("/archive"));
    await app.user.click(screen.getByRole("button", { name: "Archive draft" }));
    expect(archives()).toHaveLength(0);
    await app.user.click(
      within(screen.getByRole("dialog", { name: "Archive draft" })).getByRole("button", {
        name: "Archive lot",
      }),
    );
    await waitFor(() =>
      expect(
        screen.getByRole("heading", { name: draft.reference }).parentElement,
      ).toHaveTextContent("Archived"),
    );
    expect(screen.queryByRole("button", { name: "Archive draft" })).not.toBeInTheDocument();
    expect(JSON.parse(archives()[0]?.body ?? "")).toEqual({ version: 1 });
  });

  it("does not fetch private lots for a member", () => {
    const app = setup({ auth: memberSession() });
    expect(screen.queryByRole("heading", { name: "Production lots" })).not.toBeInTheDocument();
    expect(app.requests()).toEqual([]);
  });

  it("drops the private cache when the account loses admin access", async () => {
    const tree = (auth: ReturnType<typeof adminSession>) => (
      <AuthContext.Provider value={auth}>
        <CostLotsPanel />
      </AuthContext.Provider>
    );
    let complete: (response: Response) => void = () => {};
    const response = new Promise<Response>((resolve) => {
      complete = resolve;
    });
    const app = renderApp(tree(adminSession()), {
      routes: {
        [`GET ${first}`]: () => json({ items: [draft], next_cursor: null }),
        [`GET ${lotPath}`]: () => response,
      },
    });
    const user = userEvent.setup({ delay: null });
    await user.click(await screen.findByRole("button", { name: /^Workshop run/ }));
    await waitFor(() => expect(app.requests().some(({ url }) => url === lotPath)).toBe(true));
    app.rerender(tree(memberSession()));
    await act(async () => complete(json(draft)));
    expect(screen.queryByRole("heading", { name: "Production lots" })).not.toBeInTheDocument();
    await waitFor(() => expect(app.client.getQueriesData({ queryKey: ["cost-lots"] })).toEqual([]));
  });

  it("purges private content on a revoked write", async () => {
    const app = setup({
      routes: {
        [`POST ${lotPath}/confirm-output`]: () => json({ detail: "admin_required" }, 403),
      },
    });
    await app.open();
    await app.preview();
    await app.user.type(screen.getByRole("textbox", { name: "Produced" }), "1");
    await app.user.type(screen.getByRole("textbox", { name: "Accepted" }), "1");
    await app.user.click(screen.getByRole("button", { name: "Confirm quantities" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Access to cost lots was denied.");
    expect(screen.queryByText("Workshop run")).not.toBeInTheDocument();
    expect(app.client.getQueriesData({ queryKey: ["cost-lots"] })).toEqual([]);
    expect(app.client.getMutationCache().getAll()).toHaveLength(0);
  });

  describe("review failures", () => {
    /** Opening a draft with prints asks for its preview on its own. */
    async function requestPreview(app: ReturnType<typeof setup>) {
      await app.open();
    }

    it("asks for a new preview when the draft moved during review", async () => {
      const app = setup({
        routes: { [`POST ${lotPath}/preview`]: () => json({ ...pending, version: 9 }) },
      });
      await requestPreview(app);
      expect(await screen.findByRole("alert")).toBeVisible();
      expect(screen.queryByRole("button", { name: "Confirm quantities" })).toBeNull();
    });

    it("reports a preview the server could not build", async () => {
      const app = setup({
        routes: { [`POST ${lotPath}/preview`]: () => json({ detail: "boom" }, 500) },
      });
      await requestPreview(app);
      expect(await screen.findByRole("alert")).toBeVisible();
    });

    it("rereads a draft whose preview conflicts", async () => {
      const app = setup({
        routes: {
          [`POST ${lotPath}/preview`]: () => json({ detail: "cost_lot_version_conflict" }, 409),
        },
      });
      await requestPreview(app);
      expect(await screen.findByRole("alert")).toBeVisible();
      await waitFor(() =>
        expect(app.requests().filter(({ url }) => url === lotPath).length).toBeGreaterThan(1),
      );
    });

    it("withholds closure while confirmed output is being changed", async () => {
      const app = setup({
        routes: {
          [`GET ${lotPath}`]: () => json(confirmed),
          [`POST ${lotPath}/preview`]: () => json(reviewed),
        },
      });
      await app.open();
      await app.preview();
      const produced = screen.getByRole("textbox", { name: "Produced" });
      await app.user.clear(produced);
      await app.user.type(produced, "x");
      expect(screen.getByText(lotText("outputUnconfirmed"))).toBeVisible();
      expect(
        screen.getByRole("checkbox", { name: "I accept the estimated costs in this preview." }),
      ).toBeDisabled();
    });
  });

  describe("draft editing", () => {
    it("discards changed edits only after confirmation", async () => {
      const app = setup();
      await app.open();
      await app.user.click(screen.getByRole("button", { name: "Edit draft" }));
      await app.user.type(screen.getByRole("textbox", { name: "Lot reference" }), " B");
      await app.user.click(screen.getByRole("button", { name: "Cancel" }));
      const dialog = screen.getByRole("dialog", { name: lotText("discard") });
      await app.user.click(within(dialog).getByRole("button", { name: lotText("discard") }));
      expect(screen.queryByRole("textbox", { name: "Lot reference" })).toBeNull();
      expect(screen.getByRole("button", { name: "Edit draft" })).toBeVisible();
    });

    describe("leaving with unsaved edits", () => {
      function Elsewhere() {
        const router = useRouter();
        return (
          <>
            <output aria-label="Address">{useSearchParams().toString()}</output>
            {["view=shipments", "view=lots&lot=13"].map((search) => (
              <button
                key={search}
                type="button"
                onClick={() => router.replace(`/statistics?tab=costs&${search}`)}
              >
                {search}
              </button>
            ))}
            <button type="button" onClick={() => router.back()}>
              Browser back
            </button>
          </>
        );
      }
      async function edit(routes: RouteTable = {}) {
        const app = setup({
          at: "/statistics?tab=costs&view=lots&lot=12",
          routes,
          children: <Elsewhere />,
        });
        await app.user.click(await screen.findByRole("button", { name: "Edit draft" }));
        await app.user.type(screen.getByRole("textbox", { name: "Lot reference" }), " B");
        return app;
      }
      const address = () => screen.getByLabelText("Address").textContent;
      const question = () =>
        screen.findByRole("dialog", { name: "Save your changes before leaving?" });

      it.each([
        { place: "another tab", target: "view=shipments" },
        { place: "another lot", target: "view=lots&lot=13" },
      ])("asks before opening $place", async ({ target }) => {
        const app = await edit();
        await app.user.click(screen.getByRole("button", { name: target }));
        await app.user.click(
          within(await question()).getByRole("button", { name: "Keep editing" }),
        );

        expect(address()).toBe("tab=costs&view=lots&lot=12");
        expect(screen.getByRole("textbox", { name: "Lot reference" })).toHaveValue(
          "Workshop run B",
        );
      });

      it("drops the edits when told to", async () => {
        const app = await edit();
        await app.user.click(screen.getByRole("button", { name: "view=shipments" }));
        await app.user.click(
          within(await question()).getByRole("button", { name: "Discard changes" }),
        );

        await waitFor(() => expect(address()).toBe("tab=costs&view=shipments"));
        expect(app.requestsWithMethod("PATCH")).toHaveLength(0);
      });

      it("saves the edits, then leaves", async () => {
        const app = await edit({
          [`PATCH ${lotPath}`]: () => json({ ...draft, version: 2, reference: "Workshop run B" }),
        });
        await app.user.click(screen.getByRole("button", { name: "view=shipments" }));
        await app.user.click(
          within(await question()).getByRole("button", { name: "Save and leave" }),
        );

        await waitFor(() => expect(address()).toBe("tab=costs&view=shipments"));
        expect(JSON.parse(app.requestsWithMethod("PATCH")[0].body)).toEqual({
          version: 1,
          reference: "Workshop run B",
        });
      });

      it("stays with the edits when the save fails", async () => {
        const app = await edit({
          [`PATCH ${lotPath}`]: () => json({ detail: "cost_lot_invalid_expenses" }, 422),
        });
        await app.user.click(screen.getByRole("button", { name: "view=shipments" }));
        await app.user.click(
          within(await question()).getByRole("button", { name: "Save and leave" }),
        );

        expect(
          await screen.findByText("Review the expense labels, amounts and currency."),
        ).toBeVisible();
        await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
        expect(address()).toBe("tab=costs&view=lots&lot=12");
        expect(screen.getByRole("textbox", { name: "Lot reference" })).toHaveValue(
          "Workshop run B",
        );
      });

      it("opens a new lot after its first save without asking", async () => {
        const app = setup({
          at: "/statistics?tab=costs&view=lots&lot=new",
          routes: { [`POST ${path}`]: () => json(draft, 201) },
          children: <Elsewhere />,
        });
        await app.user.type(await screen.findByRole("textbox", { name: "Lot reference" }), "Run");
        const currency = screen.getByRole("textbox", { name: lotText("currency") });
        await app.user.clear(currency);
        await app.user.type(currency, "EUR");
        await app.user.click(screen.getByRole("button", { name: "Save draft" }));

        await waitFor(() => expect(address()).toBe("tab=costs&view=lots&lot=12"));
        expect(screen.queryByRole("dialog")).toBeNull();
      });
    });

    it("leaves an unchanged edit at once", async () => {
      const app = setup();
      await app.open();
      await app.user.click(screen.getByRole("button", { name: "Edit draft" }));
      await app.user.click(screen.getByRole("button", { name: "Cancel" }));
      expect(screen.queryByRole("dialog")).toBeNull();
      expect(screen.queryByRole("textbox", { name: "Lot reference" })).toBeNull();
    });

    it("rereads candidates when an attempt was assigned elsewhere", async () => {
      const app = setup({
        routes: { [`PATCH ${lotPath}`]: () => json({ detail: "cost_lot_attempt_assigned" }, 409) },
      });
      await app.open();
      await app.user.click(screen.getByRole("button", { name: "Edit draft" }));
      await app.user.type(screen.getByRole("textbox", { name: "Lot reference" }), " B");
      const candidateReads = () =>
        app.requests().filter(({ url }) => url.startsWith(`${path}/candidates`)).length;
      const before = candidateReads();
      await app.user.click(screen.getByRole("button", { name: "Save draft" }));
      expect(await screen.findByRole("alert")).toBeVisible();
      await waitFor(() => expect(candidateReads()).toBeGreaterThan(before));
    });
  });

  describe("attempt picker", () => {
    async function newLot(app: ReturnType<typeof setup>) {
      await app.user.click(screen.getByRole("button", { name: "New lot" }));
    }

    it("marks attempts of another model unavailable", async () => {
      const unnamed: CostLotCandidate = {
        ...failure,
        id: 43,
        ordinal: 3,
        model_id: 99,
        remote_filename: "",
      };
      const app = setup({
        routes: {
          [`GET ${candidatesPath}`]: () => json({ items: [retry, unnamed], next_cursor: null }),
        },
      });
      await newLot(app);
      await app.user.click(await screen.findByRole("checkbox", { name: completedPrint }));
      const other = screen.getByRole("checkbox", {
        name: new RegExp(`^${lotText("untitledPrint")}`),
      });
      expect(other).toBeDisabled();
      expect(screen.getByText(new RegExp(lotText("otherProduct")))).toBeVisible();
      await app.user.click(screen.getByRole("checkbox", { name: completedPrint }));
      expect(other).toBeEnabled();
    });

    it("retries candidates that could not be read", async () => {
      const app = setup({ routes: { [`GET ${candidatesPath}`]: () => json({}, 500) } });
      await newLot(app);
      expect(await screen.findByText(lotText("candidatesFailed"))).toBeVisible();
      app.route({
        [`GET ${candidatesPath}`]: () => json({ items: [retry], next_cursor: null }),
      });
      await app.user.click(screen.getByRole("button", { name: "Retry" }));
      expect(await screen.findByRole("checkbox", { name: completedPrint })).toBeVisible();
    });

    it("shows every candidate again when the search is cleared", async () => {
      const app = setup({
        routes: { [`GET ${candidatesPath}&q=none`]: () => json({ items: [], next_cursor: null }) },
      });
      await newLot(app);
      const search = await screen.findByRole("searchbox", { name: "Search prints" });
      await app.user.type(search, "none{Enter}");
      expect(await screen.findByText(lotText("candidatesEmpty"))).toBeVisible();
      await app.user.clear(search);
      expect(await screen.findByRole("checkbox", { name: completedPrint })).toBeVisible();
    });
  });

  describe("draft facts", () => {
    const linked: CostLot = {
      ...draft,
      build_id: 9,
      attempt_ids: [],
      lot_lines: [{ kind: "fixed", label: "Setup", category: "labor", amount: "1.00" }],
      piece_lines: [{ kind: "fixed", label: "Bag", category: "packaging", amount: "0.10" }],
    };

    it("lists the assembly, lines, or missing attempts of a draft", async () => {
      const app = setup({
        routes: {
          [`GET ${lotPath}`]: () => json(linked),
          "GET /api/v1/multipart-builds/9": () => json({ id: 9, name: "Bracket assembly" }),
        },
      });
      await app.user.click(await screen.findByRole("button", { name: /^Workshop run/ }));
      expect(await screen.findByText("Bracket assembly")).toBeVisible();
      expect(screen.getByText(lotText("noSelection"))).toBeVisible();
      expect(screen.getByText("Setup")).toBeVisible();
      expect(screen.getByText("Bag")).toBeVisible();
    });

    it("shows the saved lines of a draft that changed during an edit", async () => {
      let saved = draft;
      const app = setup({
        routes: {
          [`GET ${lotPath}`]: () => json(saved),
          [`PATCH ${lotPath}`]: () => {
            saved = { ...linked, version: 2 };
            return json({ detail: "cost_lot_version_conflict" }, 409);
          },
          "GET /api/v1/multipart-builds/9": () => json({ id: 9, name: "Bracket assembly" }),
        },
      });
      await app.open();
      await app.user.click(screen.getByRole("button", { name: "Edit draft" }));
      await app.user.type(screen.getByRole("textbox", { name: "Lot reference" }), " B");
      await app.user.click(screen.getByRole("button", { name: "Save draft" }));
      expect(await screen.findByRole("heading", { name: lotText("currentDraft") })).toBeVisible();
      expect(screen.getAllByDisplayValue("Setup")[0]).toBeDisabled();
      expect(screen.getAllByDisplayValue("Bag")[0]).toBeDisabled();
    });
  });
});
