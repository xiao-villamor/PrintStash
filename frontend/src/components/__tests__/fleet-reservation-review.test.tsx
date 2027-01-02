/** Fleet stock review sends deliberate, conditional decisions through real reservation transport. */
import "@testing-library/jest-dom/vitest";
import { focusManager } from "@tanstack/react-query";
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { FleetReservationReview } from "@/components/fleet-reservation-review";
import { retirePrivateSessionScope } from "@/lib/auth-store";
import { getSessionVersion } from "@/lib/session-transport";
import { queryKeys } from "@/lib/query-client";
import { aSpool, aSpoolmanStatus } from "@/test-support/factories";
import { adminSession, json, renderApp, type RouteTable } from "@/test-support/render";
import type {
  ReservationAccountingItem,
  ReservationQueueReview,
  ReservationQueueRow,
  ReservationRoll,
} from "@/types/spool-reservations";

const path = "/api/v1/spoolman/reservations";
const target = "spoolman-target-e00000000000000000000000000000000-v1";
const otherTarget = "spoolman-target-e00000000000000000000000000000000-v2";
const tag = '"spool-reservation-job-41-e00000000000000000000000000000000-v1"';
const newerTag = tag.replace("v1", "v2");
const marginTag = '"spool-reservation-margin-e00000000000000000000000000000000-v1"';
const attemptTag = '"spool-reservation-attempt-52-e00000000000000000000000000000000-v1"';
const beforeDeadline = "2026-01-01T10:00:00Z";
const deadline = "2026-01-01T10:01:00Z";
const freshObservation = {
  state: "fresh",
  observed_at: beforeDeadline,
  fresh_until: deadline,
} satisfies ReservationQueueReview["observation"];

const roll: ReservationRoll = {
  stock: {
    spool_id: 6,
    filament_id: 8,
    name: "Red PLA",
    material: "PLA",
    color_hex: null,
    location: "Shelf A",
    observed_g: "100",
    pending_g: "60",
    margin_g: "0",
    free_g: "40",
  },
  tool_indexes: [0],
  demand_g: "60",
  shortage_g: "20",
  replacements: [
    {
      spool_id: 9,
      spool_filament_id: 8,
      spool_selection_target: target,
      name: "Replacement PLA",
      material: "PLA",
      color_hex: null,
      location: "Shelf B",
      free_g: "80",
      loading: { printer_id: 4, slot_key: "Feed 2", tool_indexes: [0] },
    },
  ],
};

const whole = { tool_index: null, spool_id: 6, spool_filament_id: 8, spool_name: "Red PLA" };
const preservedRole = (tool_index: number | null) => ({
  tool_index,
  material: "pla",
  color_hex: "#FF0000",
});
const toolRequirements = {
  kind: "per_tool" as const,
  tool_indexes: [0, 1],
  demand_ready: true,
  preserved: [preservedRole(0), preservedRole(1)],
};
const job: ReservationQueueRow = {
  job_id: 41,
  printer_id: 4,
  printer_name: "Station 1",
  file_id: 17,
  plate_index: 2,
  held: true,
  state: "shortage",
  reason: "insufficient_stock",
  rolls: [roll],
  actions: ["reselect"],
  etag: tag,
  selection_target: target,
  planned: [whole],
  plan_requirements: {
    kind: "whole",
    tool_indexes: [0],
    demand_ready: true,
    preserved: [preservedRole(null)],
  },
};
const fit: ReservationQueueRow = {
  ...job,
  state: "fits",
  reason: null,
  actions: ["reselect", "release"],
  rolls: [],
};
const attempt: ReservationAccountingItem = {
  attempt_id: 52,
  job_id: null,
  file_id: null,
  printer_id: null,
  printer_name: null,
  plate_index: null,
  spool_ids: [6, 9],
  receipt_id: null,
  can_account: true,
  etag: attemptTag,
};

function review(overrides: Partial<ReservationQueueReview> = {}): ReservationQueueReview {
  return {
    observation: { state: "fresh", observed_at: null, fresh_until: null },
    margin: { margin_g: "0", etag: marginTag },
    total_jobs: 1,
    held_jobs: 1,
    first_shortage: null,
    jobs: [job],
    spools: [],
    accounting: [],
    next_offset: null,
    ...overrides,
  };
}

function inventoryAt(selectionTarget: string) {
  return [
    aSpool({
      id: 6,
      filament_id: 8,
      filament_name: "Red PLA",
      location: "Shelf A",
      selection_target: selectionTarget,
    }),
    aSpool({
      id: 9,
      filament_id: 8,
      filament_name: "Replacement PLA",
      location: "Shelf B",
      selection_target: selectionTarget,
    }),
    aSpool({
      id: 11,
      filament_id: 7,
      filament_name: "Other tool PLA",
      location: "Shelf C",
      selection_target: selectionTarget,
    }),
  ];
}

function renderReview({
  data = review(),
  routes = {},
  jobId,
  inventoryTarget = target,
  cachedInventoryTarget,
}: {
  data?: ReservationQueueReview;
  routes?: RouteTable;
  jobId?: number;
  inventoryTarget?: string;
  cachedInventoryTarget?: string;
} = {}) {
  const panel = () => (
    <FleetReservationReview
      session={getSessionVersion()}
      jobId={jobId}
      printers={[]}
      jobs={[]}
      onClose={() => {}}
    />
  );
  // renderApp's session is installed before mounting the supplied tree.
  const Subject = panel;
  return renderApp(<Subject />, {
    auth: adminSession({ verified: true }),
    seed: [
      [queryKeys.spoolmanStatus, aSpoolmanStatus()],
      ...(cachedInventoryTarget
        ? [
            [queryKeys.spools, inventoryAt(cachedInventoryTarget)] satisfies [
              readonly string[],
              ReturnType<typeof inventoryAt>,
            ],
          ]
        : []),
    ],
    routes: {
      [`GET ${path}/queue`]: json(data),
      "GET /api/v1/spoolman/spools": json(inventoryAt(inventoryTarget)),
      ...routes,
    },
  });
}

function writtenBody(app: ReturnType<typeof renderReview>, method: "POST" | "PUT") {
  return JSON.parse(app.requestsWithMethod(method).at(-1)?.body ?? "null");
}

async function pickReplacement(
  user: ReturnType<typeof userEvent.setup>,
  label: string,
  name: string,
) {
  const picker = await screen.findByRole("button", { name: label });
  await waitFor(() => expect(picker).toBeEnabled());
  await user.click(picker);
  await user.click(await screen.findByRole("option", { name: new RegExp(name) }));
}

function startBeforeDeadline() {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date(beforeDeadline));
}

function resumeAtDeadline() {
  act(() => {
    vi.setSystemTime(new Date(deadline));
    fireEvent(document, new Event("visibilitychange"));
  });
}

describe("FleetReservationReview", () => {
  afterEach(() => {
    vi.useRealTimers();
    focusManager.setFocused(undefined);
  });

  it("withdraws stock facts when the open observation expires", async () => {
    startBeforeDeadline();
    const user = userEvent.setup();
    renderReview({
      data: review({ first_shortage: job, spools: [roll.stock], observation: freshObservation }),
    });
    await user.click(await screen.findByRole("button", { name: "Spool balances" }));
    expect(screen.getAllByText("40 g")).toHaveLength(2);
    expect(screen.getByText("20 g short")).toBeVisible();
    resumeAtDeadline();
    expect(screen.getByRole("status")).toHaveTextContent("Stock check expired.");
    expect(screen.queryByText("40 g")).toBeNull();
    expect(screen.queryByText("20 g short")).toBeNull();
    expect(screen.queryByText(/Shelf B/)).toBeNull();
    expect(screen.getByText("Station 1", { exact: false })).toBeVisible();
  });

  it("expires an open review without a provider request", async () => {
    startBeforeDeadline();
    focusManager.setFocused(false);
    const app = renderReview({ jobId: 41, data: review({ observation: freshObservation }) });
    await screen.findByRole("button", { name: "Reselect spools" });
    resumeAtDeadline();
    await act(async () => focusManager.setFocused(true));
    expect(
      app.requests().filter(({ url }) => url.includes("/spoolman/reservations/")),
    ).toHaveLength(1);
    expect(app.requests().filter(({ url }) => url.endsWith("/spoolman/spools"))).toHaveLength(0);
  });

  it("rechecks an expired release confirmation", async () => {
    startBeforeDeadline();
    const user = userEvent.setup();
    let reads = 0;
    const app = renderReview({
      jobId: 41,
      routes: {
        [`GET ${path}/queue`]: () => {
          reads += 1;
          return json(
            review({
              observation:
                reads === 1
                  ? freshObservation
                  : {
                      ...freshObservation,
                      fresh_until: "2026-01-01T10:02:00Z",
                    },
              jobs: [{ ...fit, etag: reads === 1 ? tag : newerTag }],
            }),
          );
        },
      },
    });
    await user.click(await screen.findByRole("button", { name: "Release hold" }));
    const confirmation = within(screen.getByRole("dialog", { name: "Release hold?" }));
    const release = confirmation.getByRole("button", { name: "Release hold" });
    resumeAtDeadline();
    expect(release).toBeDisabled();
    expect(confirmation.getByText("Stock check expired.")).toBeVisible();
    expect(app.requestsWithMethod("POST")).toHaveLength(0);
    await user.click(confirmation.getByRole("button", { name: "Recheck stock" }));
    await waitFor(() => expect(release).toBeEnabled());
    expect(confirmation.getByRole("button", { name: "Cancel" })).toHaveFocus();
  });

  it("keeps the replacement choice after expiry", async () => {
    startBeforeDeadline();
    const user = userEvent.setup();
    let reads = 0;
    const app = renderReview({
      jobId: 41,
      routes: {
        [`GET ${path}/queue`]: () => {
          reads += 1;
          return json(
            review({
              observation:
                reads === 1
                  ? freshObservation
                  : {
                      ...freshObservation,
                      fresh_until: "2026-01-01T10:02:00Z",
                    },
              jobs: [{ ...job, held: false, etag: reads === 1 ? tag : newerTag }],
            }),
          );
        },
        [`POST ${path}/queue/41/decision`]: (_url, init) => {
          expect(new Headers(init?.headers).get("If-Match")).toBe(newerTag);
          return json({ job_id: 41, held: true, etag: newerTag });
        },
      },
    });
    await user.click(await screen.findByRole("button", { name: "Reselect spools" }));
    await pickReplacement(user, "Spool for the whole print", "Replacement PLA");
    const save = screen.getByRole("button", { name: "Save replacement" });
    resumeAtDeadline();
    expect(save).toBeDisabled();
    expect(screen.getByRole("button", { name: "Spool for the whole print" })).toHaveTextContent(
      "Replacement PLA",
    );
    await user.click(screen.getByRole("button", { name: "Recheck stock" }));
    await waitFor(() => expect(save).toBeEnabled());
    expect(app.requestsWithMethod("POST")).toHaveLength(0);
    await user.click(save);
    expect(app.requestsWithMethod("POST")).toHaveLength(1);
  });

  it("blocks replacement when a current read withdraws reselect", async () => {
    const user = userEvent.setup();
    let reads = 0;
    const app = renderReview({
      jobId: 41,
      routes: {
        [`GET ${path}/queue`]: () =>
          json(review({ jobs: [++reads === 1 ? job : { ...job, actions: [] }] })),
      },
    });
    await user.click(await screen.findByRole("button", { name: "Reselect spools" }));
    await pickReplacement(user, "Spool for the whole print", "Replacement PLA");
    await user.click(screen.getByRole("button", { name: "Recheck stock" }));
    await screen.findByText("Review the current record before making another change.");
    const save = screen.getByRole("button", { name: "Save replacement" });
    expect(save).toBeDisabled();
    expect(screen.getByRole("button", { name: "Spool for the whole print" })).toHaveTextContent(
      "Replacement PLA",
    );
    await user.click(save);
    expect(app.requestsWithMethod("POST")).toHaveLength(0);
  });

  it("leaves an editor closed after Cancel during Recheck", async () => {
    const user = userEvent.setup();
    let reads = 0;
    const response = Promise.withResolvers<Response>();
    renderReview({
      routes: {
        [`GET ${path}/queue`]: () => (++reads === 1 ? json(review()) : response.promise),
      },
    });
    await user.click(await screen.findByRole("button", { name: "Edit margin" }));
    await user.click(screen.getByRole("button", { name: "Recheck stock" }));
    await waitFor(() => expect(reads).toBe(2));
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    await act(async () => response.resolve(json(review())));
    await waitFor(() => expect(screen.getByRole("button", { name: "Edit margin" })).toBeEnabled());
    expect(screen.queryByRole("textbox", { name: "Margin (g)" })).toBeNull();
  });

  it("keeps local policy input across expiry", async () => {
    startBeforeDeadline();
    const user = userEvent.setup();
    renderReview({ data: review({ observation: freshObservation }) });
    await user.click(await screen.findByRole("button", { name: "Edit margin" }));
    const input = screen.getByRole("textbox", { name: "Margin (g)" });
    await user.clear(input);
    await user.type(input, "2.75");
    resumeAtDeadline();
    expect(input).toHaveValue("2.75");
    expect(screen.getByRole("button", { name: "Save margin" })).toBeDisabled();
  });

  it("preserves decisions after an ambiguous accounting failure", async () => {
    const user = userEvent.setup();
    const app = renderReview({
      data: review({ accounting: [attempt] }),
      routes: {
        [`POST ${path}/attempts/52/accounting`]: () =>
          Promise.reject(new TypeError("Failed to fetch")),
      },
    });
    await user.click(await screen.findByRole("button", { name: "Review accounting" }));
    const first = screen.getByRole("combobox", { name: "Spool 6" });
    const second = screen.getByRole("combobox", { name: "Spool 9" });
    await user.selectOptions(first, "already_accounted");
    await user.selectOptions(second, "no_adjustment_needed");
    await user.click(screen.getByRole("button", { name: "Save accounting" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "The change could not be confirmed.",
    );
    expect(first).toHaveValue("already_accounted");
    expect(second).toHaveValue("no_adjustment_needed");
    expect(screen.getByRole("button", { name: "Save accounting" })).toBeDisabled();
    expect(app.requestsWithMethod("POST")).toHaveLength(1);
  });

  it("preserves a terminal accounting edit when stock expires", async () => {
    startBeforeDeadline();
    const user = userEvent.setup();
    renderReview({ data: review({ accounting: [attempt], observation: freshObservation }) });
    await user.click(await screen.findByRole("button", { name: "Review accounting" }));
    const first = screen.getByRole("combobox", { name: "Spool 6" });
    const second = screen.getByRole("combobox", { name: "Spool 9" });
    await user.selectOptions(first, "already_accounted");
    await user.selectOptions(second, "no_adjustment_needed");
    resumeAtDeadline();
    expect(first).toHaveValue("already_accounted");
    expect(second).toHaveValue("no_adjustment_needed");
    expect(screen.getByRole("button", { name: "Save accounting" })).toBeDisabled();
  });

  it("focuses Recheck after the accounting submit becomes unavailable", async () => {
    const user = userEvent.setup();
    renderReview({
      data: review({ accounting: [{ ...attempt, spool_ids: [6] }] }),
      routes: {
        [`POST ${path}/attempts/52/accounting`]: json({ detail: "edit_conflict" }, 412),
      },
    });
    await user.click(await screen.findByRole("button", { name: "Review accounting" }));
    await user.selectOptions(
      screen.getByRole("combobox", { name: "Spool 6" }),
      "already_accounted",
    );
    screen.getByRole("button", { name: "Save accounting" }).focus();
    await user.keyboard("{Enter}");
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Recheck stock" })).toHaveFocus(),
    );
  });

  it("returns focus to the job opener on Back", async () => {
    const user = userEvent.setup();
    renderReview();
    await user.click(await screen.findByRole("button", { name: "Review job #41" }));
    await screen.findByRole("button", { name: "Reselect spools" });
    await user.click(screen.getByRole("button", { name: "Back to stock review" }));
    const opener = await screen.findByRole("button", { name: "Review job #41" });
    await waitFor(() => expect(opener).toHaveFocus());
  });

  it("cancels the active draft on Escape", async () => {
    const user = userEvent.setup();
    renderReview();
    await user.click(await screen.findByRole("button", { name: "Edit margin" }));
    await user.keyboard("{Escape}");
    const opener = await screen.findByRole("button", { name: "Edit margin" });
    expect(opener).toHaveFocus();
    expect(screen.queryByRole("textbox", { name: "Margin (g)" })).toBeNull();
    expect(screen.getByRole("dialog", { name: "Review stock" })).toBeVisible();
  });

  it("keeps local actions usable without a stock observation", async () => {
    const user = userEvent.setup();
    renderReview({
      data: review({
        observation: { state: "disabled", observed_at: null, fresh_until: beforeDeadline },
      }),
    });
    await user.click(await screen.findByRole("button", { name: "Edit margin" }));
    expect(screen.getByRole("button", { name: "Save margin" })).toBeEnabled();
    expect(screen.queryByText("Stock check expired.")).toBeNull();
  });

  it("places replacement actions in the same row", async () => {
    const user = userEvent.setup();
    renderReview({ jobId: 41 });
    await user.click(await screen.findByRole("button", { name: "Reselect spools" }));
    const save = screen.getByRole("button", { name: "Save replacement" });
    expect(save.parentElement).toContainElement(screen.getByRole("button", { name: "Cancel" }));
  });

  it("keeps keyboard focus on the spool balances toggle", async () => {
    const user = userEvent.setup();
    const app = renderReview({ data: review({ spools: [roll.stock] }) });
    const toggle = await screen.findByRole("button", { name: "Spool balances" });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    const list = document.getElementById(toggle.getAttribute("aria-controls")!);
    expect(list).not.toBeVisible();
    toggle.focus();
    await user.keyboard(" ");
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    expect(within(list!).getByText("40 g")).toBeVisible();
    await user.keyboard("{Enter}");
    expect(list).not.toBeVisible();
    expect(toggle).toHaveFocus();
    expect(app.requestsWithMethod("POST")).toHaveLength(0);
    expect(app.requestsWithMethod("PUT")).toHaveLength(0);
  });

  it("explains why a revoked requester cannot resume a held print", async () => {
    renderReview({
      jobId: 41,
      data: review({
        jobs: [{ ...fit, state: "needs_review", reason: "requester_access_revoked", actions: [] }],
      }),
    });

    expect(await screen.findByText(/requester access revoked/i)).toBeVisible();
    expect(screen.queryByRole("button", { name: "Release hold" })).not.toBeInTheDocument();
  });

  it("shows the earliest shortage with its manual loading destination", async () => {
    renderReview({ data: review({ first_shortage: job }) });

    const first = await screen.findByRole("region", { name: "First stock shortage" });
    expect(within(first).getByText("20 g short")).toBeVisible();
    expect(within(first).getByText("Shelf B", { exact: false })).toBeVisible();
    expect(within(first).getByText(/Free 80 g/)).toBeVisible();
    expect(within(first).getByText("Load the replacement on Station 1 · Feed 2")).toBeVisible();
    expect(within(first).getByText("100 g")).toBeVisible();
    expect(within(first).getAllByText("60 g")).toHaveLength(1);
    expect(within(first).getByText("40 g")).toBeVisible();
  });

  it("saves a complete explicit plan for two shortages without recommendations", async () => {
    const user = userEvent.setup();
    const choices = inventoryAt(target).map((spool) =>
      spool.id === 9 ? { ...spool, location: null } : spool,
    );
    const second = {
      ...roll,
      stock: { ...roll.stock, spool_id: 11 },
      tool_indexes: [1],
      replacements: [],
    };
    const app = renderReview({
      jobId: 41,
      data: review({
        jobs: [
          {
            ...job,
            rolls: [
              {
                ...roll,
                replacements: [],
                loading: { printer_id: 4, slot_key: "ams:0:1", tool_indexes: [0] },
              },
              second,
            ],
            plan_requirements: toolRequirements,
            planned: [
              { ...whole, tool_index: 0 },
              { ...whole, tool_index: 1, spool_id: 11, spool_filament_id: 7 },
            ],
          },
        ],
      }),
      routes: {
        "GET /api/v1/spoolman/spools": json(choices),
        [`POST ${path}/queue/41/decision`]: json({ job_id: 41, held: true, etag: newerTag }),
      },
    });

    expect(await screen.findByText("Load the replacement on Station 1 · AMS A2")).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Reselect spools" }));
    await pickReplacement(user, "Spool for tool 0", "Replacement PLA");
    await pickReplacement(user, "Spool for tool 1", "Red PLA");
    const plan = screen.getByRole("list", { name: "Replacement plan" });
    expect(within(plan).getAllByText("Changed")).toHaveLength(2);
    expect(within(plan).getByText(/Replacement PLA/)).toBeVisible();
    expect(within(plan).getByText(/Spoolman location unknown/i)).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Save replacement" }));
    expect(writtenBody(app, "POST")).toMatchObject({
      action: "reselect",
      spool_selection_target: target,
      spool_plan: [
        { tool_index: 0, spool_id: 9, spool_filament_id: 8 },
        { tool_index: 1, spool_id: 6, spool_filament_id: 8 },
      ],
    });
    expect(await screen.findByText("Replacement saved. The job is still held.")).toBeVisible();
  });

  it.each([
    ["material_changed", /choose a spool that matches/i],
    ["feed_spool_mapping_conflict", /one spool per feed/i],
  ] as const)(
    "keeps the explicit draft editable after a definite %s refusal",
    async (code, advice) => {
      const user = userEvent.setup();
      renderReview({
        jobId: 41,
        routes: {
          [`POST ${path}/queue/41/decision`]: json({ detail: code }, 409),
        },
      });
      await user.click(await screen.findByRole("button", { name: "Reselect spools" }));
      await pickReplacement(user, "Spool for the whole print", "Replacement PLA");
      await user.click(screen.getByRole("button", { name: "Save replacement" }));
      expect(await screen.findByRole("alert")).toHaveTextContent(advice);
      expect(screen.getByRole("button", { name: "Spool for the whole print" })).toBeEnabled();
      expect(screen.getByRole("list", { name: "Replacement plan" })).toHaveTextContent(
        "Replacement PLA",
      );
    },
  );

  it("preserves unknown weights", async () => {
    renderReview({
      data: review({
        first_shortage: {
          ...job,
          rolls: [
            { ...roll, demand_g: null, stock: { ...roll.stock, observed_g: null, free_g: null } },
          ],
        },
      }),
    });

    const first = await screen.findByRole("region", { name: "First stock shortage" });
    expect(within(first).getByText("Required Unknown")).toBeVisible();
    expect(within(first).getAllByText("Unknown")).toHaveLength(2);
  });

  it("saves a whole-print replacement under the original job tag", async () => {
    const user = userEvent.setup();
    const app = renderReview({
      jobId: 41,
      routes: {
        [`POST ${path}/queue/41/decision`]: (_url, init) => {
          expect(new Headers(init?.headers).get("If-Match")).toBe(tag);
          return json({ job_id: 41, held: true, etag: newerTag });
        },
      },
    });

    await user.click(await screen.findByRole("button", { name: "Reselect spools" }));
    const picker = await screen.findByRole("button", { name: "Spool for the whole print" });
    await waitFor(() => expect(picker).toBeEnabled());
    picker.focus();
    await user.keyboard("{Enter}");
    await user.type(await screen.findByRole("combobox", { name: "Search" }), "Replacement PLA");
    await user.keyboard("{Enter}");
    expect(picker).toHaveFocus();
    await user.click(screen.getByRole("button", { name: "Save replacement" }));
    expect(writtenBody(app, "POST")).toMatchObject({
      action: "reselect",
      spool_selection_target: target,
      spool_plan: [{ tool_index: null, spool_id: 9, spool_filament_id: 8 }],
    });
    expect(await screen.findByText("Replacement saved. The job is still held.")).toBeVisible();
    expect(app.requestsWithMethod("POST")).toHaveLength(1);
  });

  it.each([
    { label: "preserves a verified unrelated tool", inventoryTarget: target, stale: false },
    {
      label: "requires a new choice for every stale tool",
      inventoryTarget: otherTarget,
      stale: true,
    },
  ])("$label", async ({ inventoryTarget, stale }) => {
    const user = userEvent.setup();
    const app = renderReview({
      jobId: 41,
      inventoryTarget,
      cachedInventoryTarget: stale ? target : undefined,
      data: review({
        jobs: [
          {
            ...job,
            reason: stale ? "selection_changed" : job.reason,
            plan_requirements: toolRequirements,
            planned: [
              { ...whole, tool_index: 0 },
              { tool_index: 1, spool_id: 11, spool_filament_id: 7, spool_name: "Other tool PLA" },
            ],
          },
        ],
      }),
      routes: {
        [`POST ${path}/queue/41/decision`]: json({ job_id: 41, held: true, etag: newerTag }),
      },
    });

    await user.click(await screen.findByRole("button", { name: "Reselect spools" }));
    await pickReplacement(user, "Spool for tool 0", "Replacement PLA");
    expect(app.requests().filter(({ url }) => url.endsWith("/spoolman/spools"))).toHaveLength(1);
    const save = screen.getByRole("button", { name: "Save replacement" });
    expect(save).toHaveProperty("disabled", stale);
    if (stale) await pickReplacement(user, "Spool for tool 1", "Other tool PLA");
    await user.click(save);
    expect(writtenBody(app, "POST")).toMatchObject({
      action: "reselect",
      spool_selection_target: inventoryTarget,
      spool_plan: [
        { tool_index: 0, spool_id: 9, spool_filament_id: 8 },
        { tool_index: 1, spool_id: 11, spool_filament_id: 7 },
      ],
    });
  });

  it.each([{ missing: [5] }, { missing: [5, 9] }])(
    "requires each missing tool choice ($missing)",
    async ({ missing }) => {
      const user = userEvent.setup();
      const app = renderReview({
        jobId: 41,
        data: review({
          jobs: [
            {
              ...job,
              state: "needs_review",
              reason: "demand_unverified",
              rolls: [],
              planned: [{ ...whole, tool_index: 2 }],
              plan_requirements: {
                kind: "per_tool",
                tool_indexes: [2, ...missing],
                demand_ready: true,
                preserved: [preservedRole(2)],
              },
            },
          ],
        }),
        routes: {
          [`POST ${path}/queue/41/decision`]: (_url, init) => {
            expect(new Headers(init?.headers).get("If-Match")).toBe(tag);
            return json({ job_id: 41, held: true, etag: newerTag });
          },
        },
      });

      await user.click(await screen.findByRole("button", { name: "Reselect spools" }));
      const save = screen.getByRole("button", { name: "Save replacement" });
      for (const index of missing) {
        expect(save).toBeDisabled();
        await pickReplacement(user, `Spool for tool ${index}`, "Other tool PLA");
      }
      await user.click(save);
      expect(writtenBody(app, "POST")).toMatchObject({
        action: "reselect",
        spool_selection_target: target,
        spool_plan: [
          { tool_index: 2, spool_id: 6, spool_filament_id: 8 },
          ...missing.map((tool_index) => ({ tool_index, spool_id: 11, spool_filament_id: 7 })),
        ],
      });
    },
  );

  it("leaves per-tool choices empty for an old whole-print plan", async () => {
    const user = userEvent.setup();
    const app = renderReview({
      jobId: 41,
      data: review({
        jobs: [
          {
            ...job,
            plan_requirements: { ...toolRequirements, preserved: [] },
          },
        ],
      }),
    });

    await user.click(await screen.findByRole("button", { name: "Reselect spools" }));
    const first = await screen.findByRole("button", { name: "Spool for tool 0" });
    const second = await screen.findByRole("button", { name: "Spool for tool 1" });
    await waitFor(() => expect(first).toBeEnabled());
    expect(first).toHaveTextContent("No spool");
    expect(second).toHaveTextContent("No spool");
    expect(screen.queryByRole("button", { name: "Spool for the whole print" })).toBeNull();
    expect(app.requestsWithMethod("POST")).toHaveLength(0);
  });

  it("preserves an unaffected role when a same-target spool changes identity", async () => {
    const user = userEvent.setup();
    const app = renderReview({
      jobId: 41,
      data: review({
        jobs: [
          {
            ...job,
            reason: "selection_changed",
            rolls: [],
            planned: [
              { ...whole, tool_index: 0 },
              { ...whole, tool_index: 1, spool_id: 11, spool_filament_id: 7 },
            ],
            plan_requirements: { ...toolRequirements, preserved: [preservedRole(1)] },
          },
        ],
      }),
      routes: {
        [`POST ${path}/queue/41/decision`]: json({ job_id: 41, held: true, etag: newerTag }),
      },
    });

    await user.click(await screen.findByRole("button", { name: "Reselect spools" }));
    await pickReplacement(user, "Spool for tool 0", "Replacement PLA");
    await user.click(screen.getByRole("button", { name: "Save replacement" }));
    expect(writtenBody(app, "POST")).toMatchObject({
      spool_plan: [
        { tool_index: 0, spool_id: 9, spool_filament_id: 8 },
        { tool_index: 1, spool_id: 11, spool_filament_id: 7 },
      ],
    });
  });

  it("blocks save while the estimate is unverified", async () => {
    const user = userEvent.setup();
    const app = renderReview({
      jobId: 41,
      data: review({
        jobs: [
          {
            ...job,
            reason: "demand_unverified",
            rolls: [],
            planned: [
              { ...whole, tool_index: 0 },
              { ...whole, tool_index: 1, spool_id: 11, spool_filament_id: 7 },
            ],
            plan_requirements: {
              ...toolRequirements,
              demand_ready: false,
              preserved: [preservedRole(0)],
            },
          },
        ],
      }),
    });

    await user.click(await screen.findByRole("button", { name: "Reselect spools" }));
    await pickReplacement(user, "Spool for tool 1", "Other tool PLA");
    const save = screen.getByRole("button", { name: "Save replacement" });
    expect(save).toBeDisabled();
    await user.click(save);
    expect(app.requestsWithMethod("POST")).toHaveLength(0);
  });

  it("shows exact tool roles after rechecking unpublished evidence", async () => {
    const user = userEvent.setup();
    let requirement: ReservationQueueRow["plan_requirements"] = {
      kind: "unknown",
      tool_indexes: [],
      demand_ready: false,
      preserved: [],
    };
    const app = renderReview({
      jobId: 41,
      routes: {
        [`GET ${path}/queue`]: () =>
          json(
            review({
              jobs: [
                {
                  ...job,
                  state: "needs_review",
                  reason: "demand_unverified",
                  rolls: [],
                  plan_requirements: requirement,
                },
              ],
            }),
          ),
      },
    });

    await user.click(await screen.findByRole("button", { name: "Reselect spools" }));
    expect(screen.getByText("Filament demand could not be verified.")).toBeVisible();
    expect(screen.queryByRole("button", { name: "Save replacement" })).toBeNull();
    expect(app.requests().filter(({ url }) => url.endsWith("/spoolman/spools"))).toHaveLength(0);

    requirement = { ...toolRequirements, tool_indexes: [2, 5], preserved: [] };
    await user.click(screen.getByRole("button", { name: "Recheck stock" }));
    expect(await screen.findByRole("button", { name: "Spool for tool 2" })).toBeVisible();
    expect(screen.getByRole("button", { name: "Spool for tool 5" })).toBeVisible();
    expect(screen.getByRole("button", { name: "Save replacement" })).toBeDisabled();
  });

  it("requires a separate release confirmation", async () => {
    const user = userEvent.setup();
    const app = renderReview({
      jobId: 41,
      data: review({ jobs: [fit] }),
      routes: {
        [`POST ${path}/queue/41/decision`]: (_url, init) => {
          expect(new Headers(init?.headers).get("If-Match")).toBe(tag);
          return json({ job_id: 41, held: false, etag: newerTag });
        },
      },
    });

    await user.click(await screen.findByRole("button", { name: "Release hold" }));
    const confirmation = screen.getByRole("dialog", { name: "Release hold?" });
    expect(within(confirmation).getByRole("button", { name: "Cancel" })).toHaveFocus();
    expect(app.requestsWithMethod("POST")).toEqual([]);
    await user.click(within(confirmation).getByRole("button", { name: "Release hold" }));
    expect(writtenBody(app, "POST")).toEqual({ action: "release" });
  });

  it("shows actionable focused feed advice", async () => {
    renderReview({
      jobId: 41,
      data: review({
        jobs: [
          {
            ...fit,
            actions: ["reselect"],
            release_blocker: { code: "feed_slot_empty", slot_key: "ams:0:1" },
          },
        ],
      }),
    });

    expect(await screen.findByText(/AMS A2/)).toBeVisible();
    expect(screen.getByText(/Load the assigned feed, then recheck stock/)).toBeVisible();
    expect(screen.queryByRole("button", { name: "Release hold" })).not.toBeInTheDocument();
  });

  it.each([
    ["feed_slot_empty", "Load the assigned feed"],
    ["material_mismatch_confirmation_required", "Review the printer setup in Fleet"],
  ] as const)("requires a new confirmation after %s", async (code, advice) => {
    const user = userEvent.setup();
    let reads = 0;
    let writes = 0;
    const app = renderReview({
      jobId: 41,
      routes: {
        [`GET ${path}/queue`]: () => {
          reads += 1;
          return json(
            review({
              jobs: [
                reads === 2
                  ? {
                      ...fit,
                      actions: ["reselect"],
                      release_blocker: { code, slot_key: null },
                    }
                  : fit,
              ],
            }),
          );
        },
        [`POST ${path}/queue/41/decision`]: (_url, init) => {
          expect(new Headers(init?.headers).get("If-Match")).toBe(tag);
          writes += 1;
          return writes === 1
            ? json({ detail: code }, 409)
            : json({ job_id: 41, held: false, etag: newerTag });
        },
      },
    });

    await user.click(await screen.findByRole("button", { name: "Release hold" }));
    const confirm = screen.getByRole("dialog", { name: "Release hold?" });
    const release = within(confirm).getByRole("button", { name: "Release hold" });
    await user.click(release);
    expect(await within(confirm).findByText(new RegExp(advice))).toBeVisible();
    const recheck = within(confirm).getByRole("button", { name: "Recheck stock" });
    await user.click(recheck);
    await waitFor(() => expect(recheck).toBeEnabled());
    expect(within(confirm).getByText(new RegExp(advice))).toBeVisible();
    expect(release).toBeDisabled();
    await user.click(recheck);
    await waitFor(() =>
      expect(screen.queryByRole("dialog", { name: "Release hold?" })).not.toBeInTheDocument(),
    );
    expect(app.requestsWithMethod("POST")).toHaveLength(1);
    await user.click(await screen.findByRole("button", { name: "Release hold" }));
    const next = screen.getByRole("dialog", { name: "Release hold?" });
    await user.click(within(next).getByRole("button", { name: "Release hold" }));
    expect(app.requestsWithMethod("POST")).toHaveLength(2);
  });

  it("keeps a refused release blocked after Cancel", async () => {
    const user = userEvent.setup();
    const app = renderReview({
      jobId: 41,
      data: review({ jobs: [fit] }),
      routes: {
        [`POST ${path}/queue/41/decision`]: () => json({ detail: "feed_slot_empty" }, 409),
      },
    });

    await user.click(await screen.findByRole("button", { name: "Release hold" }));
    const confirmation = within(screen.getByRole("dialog", { name: "Release hold?" }));
    await user.click(confirmation.getByRole("button", { name: "Release hold" }));
    await confirmation.findByText(/Load the assigned feed/);
    await user.click(confirmation.getByRole("button", { name: "Cancel" }));

    const focused = within(screen.getByRole("dialog", { name: "Review stock" }));
    expect(await focused.findByText(/Load the assigned feed/)).toBeVisible();
    expect(focused.queryByRole("button", { name: "Release hold" })).not.toBeInTheDocument();
    await user.click(focused.getByRole("button", { name: "Recheck stock" }));
    expect(await focused.findByRole("button", { name: "Release hold" })).toBeEnabled();
    expect(app.requestsWithMethod("POST")).toHaveLength(1);
  });

  it.each([412, 503, 0])("requires recheck after a %s decision failure", async (status) => {
    const user = userEvent.setup();
    const seen: (string | null)[] = [];
    let reads = 0;
    renderReview({
      jobId: 41,
      routes: {
        [`GET ${path}/queue`]: () =>
          json(review({ jobs: [{ ...fit, etag: ++reads === 1 ? tag : newerTag }] })),
        [`POST ${path}/queue/41/decision`]: (_url, init) => {
          seen.push(new Headers(init?.headers).get("If-Match"));
          if (seen.length > 1) return json({ job_id: 41, held: false, etag: newerTag });
          if (status === 0) return Promise.reject(new TypeError("Failed to fetch"));
          return json({ detail: "edit_conflict" }, status);
        },
      },
    });

    await user.click(await screen.findByRole("button", { name: "Release hold" }));
    const confirm = screen.getByRole("dialog", { name: "Release hold?" });
    await user.click(within(confirm).getByRole("button", { name: "Release hold" }));
    const recheck = await within(confirm).findByRole("button", { name: "Recheck stock" });
    expect(within(confirm).getByRole("button", { name: "Release hold" })).toBeDisabled();
    expect(seen).toEqual([tag]);
    await user.click(recheck);
    await waitFor(() =>
      expect(within(confirm).getByRole("button", { name: "Release hold" })).toBeEnabled(),
    );
    await user.click(within(confirm).getByRole("button", { name: "Release hold" }));
    expect(seen).toEqual([tag, newerTag]);
  });

  it("links receipt-backed attempts to Settings", async () => {
    const app = renderReview({
      data: review({ jobs: [], accounting: [{ ...attempt, receipt_id: 7 }] }),
    });

    const link = await screen.findByRole("link", { name: "Review receipt in Settings" });
    expect(link).toHaveAttribute("href", "/settings?section=spoolman");
    expect(screen.queryByRole("button", { name: "Review accounting" })).toBeNull();
    expect(app.requestsWithMethod("POST")).toEqual([]);
  });

  it("withdraws terminal accounting when a receipt becomes available", async () => {
    const user = userEvent.setup();
    let reads = 0;
    const app = renderReview({
      routes: {
        [`GET ${path}/queue`]: () =>
          json(
            review({
              jobs: [],
              accounting: [++reads === 1 ? attempt : { ...attempt, receipt_id: 7 }],
            }),
          ),
      },
    });

    await user.click(await screen.findByRole("button", { name: "Review accounting" }));
    expect(screen.getByRole("button", { name: "Save accounting" })).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Recheck stock" }));
    await screen.findByRole("link", { name: "Review receipt in Settings" });

    expect(screen.queryByRole("button", { name: "Save accounting" })).toBeNull();
    expect(app.requestsWithMethod("POST")).toEqual([]);
  });

  it("submits each measured share with its roll revision", async () => {
    const user = userEvent.setup();
    const app = renderReview({
      data: review({
        jobs: [],
        accounting: [
          {
            ...attempt,
            local_rolls: {
              6: { name: "Copper", remaining_g: 50, revision: 3 },
              9: { name: "Silver", remaining_g: 40, revision: 2 },
            },
          },
        ],
      }),
      routes: {
        [`POST ${path}/attempts/52/accounting`]: json({ attempt_id: 52, etag: attemptTag }),
      },
    });
    await user.click(await screen.findByRole("button", { name: "Review accounting" }));
    for (const id of [6, 9])
      await user.selectOptions(screen.getByRole("combobox", { name: `Spool ${id}` }), "deduct");
    const save = screen.getByRole("button", { name: "Save accounting" });
    const silver = screen.getByRole("textbox", { name: /Silver/ });
    await user.type(screen.getByRole("textbox", { name: /Copper/ }), "2.5");
    await user.type(silver, "41");
    expect(save).toBeDisabled();
    await user.clear(silver);
    await user.type(silver, "3");
    await user.click(save);
    expect(writtenBody(app, "POST")).toEqual({
      spools: [
        { spool_id: 6, resolution: "deduct", revision: 3, grams: 2.5 },
        { spool_id: 9, resolution: "deduct", revision: 2, grams: 3 },
      ],
    });
  });

  it("submits one explicit accounting decision for every affected spool", async () => {
    const user = userEvent.setup();
    const app = renderReview({
      data: review({ jobs: [], accounting: [attempt] }),
      routes: {
        [`POST ${path}/attempts/52/accounting`]: (_url, init) => {
          expect(new Headers(init?.headers).get("If-Match")).toBe(attemptTag);
          return json({ attempt_id: 52, etag: attemptTag });
        },
      },
    });

    await user.click(await screen.findByRole("button", { name: "Review accounting" }));
    const save = screen.getByRole("button", { name: "Save accounting" });
    await user.selectOptions(
      screen.getByRole("combobox", { name: "Spool 6" }),
      "already_accounted",
    );
    expect(save).toBeDisabled();
    await user.selectOptions(
      screen.getByRole("combobox", { name: "Spool 9" }),
      "no_adjustment_needed",
    );
    await user.click(save);
    expect(writtenBody(app, "POST")).toEqual({
      spools: [
        { spool_id: 6, resolution: "already_accounted" },
        { spool_id: 9, resolution: "no_adjustment_needed" },
      ],
    });
  });

  it("saves a finite decimal margin under the policy tag", async () => {
    const user = userEvent.setup();
    const app = renderReview({
      routes: {
        [`PUT ${path}/margin`]: (_url, init) => {
          expect(new Headers(init?.headers).get("If-Match")).toBe(marginTag);
          return json({ margin_g: "2.5", etag: marginTag });
        },
      },
    });

    await user.click(await screen.findByRole("button", { name: "Edit margin" }));
    const input = screen.getByRole("textbox", { name: "Margin (g)" });
    const save = screen.getByRole("button", { name: "Save margin" });
    await user.clear(input);
    await user.type(input, "-1");
    expect(save).toBeDisabled();
    await user.clear(input);
    await user.type(input, "2.5");
    await user.click(save);
    expect(writtenBody(app, "PUT")).toEqual({ margin_g: "2.5" });
  });

  it("keeps the typed margin after a write conflict", async () => {
    const user = userEvent.setup();
    const seen: (string | null)[] = [];
    let reads = 0;
    const updatedMarginTag = marginTag.replace("v1", "v2");
    const app = renderReview({
      routes: {
        [`GET ${path}/queue`]: () =>
          json(
            review({
              margin:
                ++reads === 1
                  ? { margin_g: "0", etag: marginTag }
                  : { margin_g: "1", etag: updatedMarginTag },
            }),
          ),
        [`PUT ${path}/margin`]: (_url, init) => {
          seen.push(new Headers(init?.headers).get("If-Match"));
          return seen.length === 1
            ? json({ detail: "edit_conflict" }, 412)
            : json({ margin_g: "2.5", etag: updatedMarginTag });
        },
      },
    });

    await user.click(await screen.findByRole("button", { name: "Edit margin" }));
    const input = screen.getByRole("textbox", { name: "Margin (g)" });
    const save = screen.getByRole("button", { name: "Save margin" });
    await user.clear(input);
    await user.type(input, "2.5");
    await user.click(save);
    await screen.findByText("The change could not be confirmed.", { exact: false });
    expect(input).toHaveValue("2.5");
    expect(save).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "Recheck stock" }));
    await waitFor(() => expect(save).toBeEnabled());
    await user.click(save);

    expect(seen).toEqual([marginTag, updatedMarginTag]);
    expect(writtenBody(app, "PUT")).toEqual({ margin_g: "2.5" });
  });

  it("hides protected review after a write is refused", async () => {
    const user = userEvent.setup();
    renderReview({
      jobId: 41,
      data: review({ jobs: [fit] }),
      routes: {
        [`POST ${path}/queue/41/decision`]: json({ detail: "forbidden" }, 403),
      },
    });

    await user.click(await screen.findByRole("button", { name: "Release hold" }));
    await user.click(
      within(screen.getByRole("dialog", { name: "Release hold?" })).getByRole("button", {
        name: "Release hold",
      }),
    );
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Stock review access is unavailable.",
    );
    expect(screen.queryByText("Station 1", { exact: false })).toBeNull();
    expect(screen.getByRole("button", { name: "Close" })).toBeEnabled();
  });

  it("retires the review on session change", async () => {
    const user = userEvent.setup();
    let signal: AbortSignal | null | undefined;
    let finishRefresh = (_response: Response) => {};
    const response = new Promise<Response>((resolve) => {
      finishRefresh = resolve;
    });
    let reads = 0;
    renderReview({
      routes: {
        [`GET ${path}/queue`]: (_url, init) => {
          if (++reads === 1) return json(review({ first_shortage: job }));
          signal = init?.signal;
          return response;
        },
      },
    });
    await screen.findByRole("region", { name: "First stock shortage" });
    await user.click(screen.getByRole("button", { name: "Recheck stock" }));
    await waitFor(() => expect(reads).toBe(2));

    act(() => retirePrivateSessionScope());
    expect(signal?.aborted).toBe(true);
    await act(async () => finishRefresh(json(review({ first_shortage: job }))));

    expect(screen.queryByRole("region", { name: "First stock shortage" })).toBeNull();
  });

  it("uses the server offset when advancing the review page", async () => {
    const user = userEvent.setup();
    const app = renderReview({
      data: review({ first_shortage: job, next_offset: 25 }),
      routes: {
        [`GET ${path}/queue?offset=25`]: json(review({ jobs: [{ ...job, job_id: 48 }] })),
      },
    });

    await user.click(await screen.findByRole("button", { name: "Next page" }));
    await screen.findByRole("button", { name: "Review job #48" });

    expect(app.requests().some(({ url }) => url.endsWith("?offset=25"))).toBe(true);
  });

  it("opens the server shortage outside the current page", async () => {
    const user = userEvent.setup();
    const app = renderReview({
      data: review({ first_shortage: job, jobs: [], next_offset: 25 }),
      routes: {
        [`GET ${path}/queue?job_id=41`]: json(review()),
      },
    });

    await user.click(await screen.findByRole("button", { name: "Review job #41" }));
    await waitFor(() =>
      expect(app.requests().some(({ url }) => url.endsWith("?job_id=41"))).toBe(true),
    );
  });
});
