/**
 * What the workshop is doing: the incidents that need a person, most urgent
 * first, then the month's prints. A read that failed never reads as "nothing".
 */
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  AttentionWidget,
  MostPrintedWidget,
  PrinterActivityWidget,
  PrintMonthWidget,
} from "@/features/workshop-home/widgets/workshop";
import type { PrintStatisticsRead, StorageWriteState } from "@/types";
import type { WorkshopIncident } from "@/types/fleet-overview";
import type { WorkshopImport } from "@/types/inbox";
import { aVaultConfig } from "@/test-support/factories";
import {
  adminSession,
  json,
  memberSession,
  renderApp,
  type RouteTable,
} from "@/test-support/render";

const instant = "2026-03-11T12:23:00Z";
const FLEET = "GET /api/v1/fleet/overview";
const INBOX = "GET /api/v1/inbox/attention";
const WRITES = "GET /api/v1/storage/write-state";
const EDITABLE = "GET /api/v1/collections/search";

function incident(kind: WorkshopIncident["kind"], id: number, over = {}): WorkshopIncident {
  return {
    kind,
    updated_at: instant,
    printer: { id, name: `Printer ${id}` },
    job: { id: id + 100, state: "queued", model: { id: 2, name: "Gear", thumbnail_url: null } },
    ...over,
  };
}
const fleet = (attention: WorkshopIncident[]) =>
  json({ has_printers: true, attention, running: [] });
const waiting = (id: number, over: Partial<WorkshopImport> = {}): WorkshopImport => ({
  id,
  display_title: `Import ${id}`,
  state: "review",
  updated_at: instant,
  ...over,
});

const quiet: RouteTable = {
  [FLEET]: fleet([]),
  [INBOX]: json([]),
  [WRITES]: json({ state: "ready" }),
};
const writes = (state: StorageWriteState) => json({ state });

describe("AttentionWidget", () => {
  afterEach(() => vi.useRealTimers());

  function show(routes: RouteTable) {
    return renderApp(<AttentionWidget />, {
      auth: adminSession({ verified: true }),
      routes: { [FLEET]: fleet([]), [INBOX]: json([]), [WRITES]: writes("ready"), ...routes },
    });
  }
  function showMember(editable: string[], state: StorageWriteState = "roots_unconfirmed") {
    return renderApp(<AttentionWidget />, {
      auth: memberSession({ verified: true }),
      routes: {
        [FLEET]: fleet([]),
        [INBOX]: json([]),
        [WRITES]: writes(state),
        [EDITABLE]: json({ items: editable.map((name) => ({ name })), next_cursor: null }),
      },
    });
  }
  const links = async () =>
    (await screen.findAllByRole("link")).map((link) => link.getAttribute("href"));

  it("orders what needs attention by urgency", async () => {
    show({
      [FLEET]: fleet([
        incident("blocked", 5),
        incident("pending_release", 4),
        incident("paused", 3),
        incident("error", 2),
        incident("dispatch_outcome_unknown", 1),
        incident("failure_suspected", 6),
      ]),
      [INBOX]: json([waiting(7)]),
    });

    expect(await screen.findByText("Import 7")).toBeVisible();
    await waitFor(async () =>
      expect(await links()).toEqual([
        "/printers/6",
        "/printers?tab=queue&job=101",
        "/printers/2",
        "/printers/3",
        "/printers?tab=queue&job=104",
        "/printers?tab=queue&job=105",
        "/inbox/7",
      ]),
    );
    expect(screen.getByRole("region", { name: "Requires attention" })).toHaveTextContent(
      /^Requires attention7/,
    );
  });

  it("tells an administrator to confirm the storage folders before anything else", async () => {
    show({ [WRITES]: writes("roots_unconfirmed"), [FLEET]: fleet([incident("error", 2)]) });

    const notice = await screen.findByRole("link", { name: /New uploads are blocked/ });
    expect(notice).toHaveAttribute("href", "/settings?section=storage");
    expect(notice).toHaveTextContent(
      'PrintStash cannot confirm that a storage folder belongs to this installation. Open Storage, check the path and choose "Review and enroll".',
    );
    await waitFor(async () =>
      expect(await links()).toEqual(["/settings?section=storage", "/printers/2"]),
    );
  });

  it.each([
    {
      state: "restart_pending",
      title: "Restart PrintStash to allow uploads",
      help: "New uploads stay blocked until you restart PrintStash.",
    },
    {
      state: "blocked",
      title: "Storage needs attention",
      help: "Open Storage to see why.",
    },
  ] as const)("says what is left to do while storage is $state", async ({ state, title, help }) => {
    show({ [WRITES]: writes(state) });

    const notice = await screen.findByRole("link", { name: new RegExp(title) });
    expect(notice).toHaveTextContent(help);
    expect(screen.queryByText("Nothing needs your attention.")).toBeNull();
  });

  it("drops the notice once storage accepts files again", async () => {
    const app = show({ [WRITES]: writes("restart_pending") });
    await screen.findByRole("link", { name: /Restart PrintStash/ });

    app.route({ [WRITES]: writes("ready") });
    await app.client.refetchQueries({ queryKey: ["storage", "write-state"] });

    expect(await screen.findByText("Nothing needs your attention.")).toBeVisible();
    expect(screen.queryByRole("link", { name: /Restart PrintStash/ })).toBeNull();
  });

  it("clears the notice without a click once PrintStash is back", async () => {
    vi.useFakeTimers();
    const wait = (ms: number) => act(async () => vi.advanceTimersByTimeAsync(ms));
    const app = show({ [WRITES]: writes("restart_pending") });
    await wait(1);
    expect(screen.getByRole("link", { name: /Restart PrintStash/ })).toBeVisible();

    app.route({ [WRITES]: json({ detail: "unavailable" }, 500) });
    await wait(15_000);
    expect(screen.getByText("Upload status is unavailable.")).toBeVisible();

    app.route({ [WRITES]: writes("ready") });
    await wait(15_000);
    expect(screen.getByText("Nothing needs your attention.")).toBeVisible();
  });

  it("stops asking once storage accepts files", async () => {
    vi.useFakeTimers();
    const app = show({});
    await act(async () => vi.advanceTimersByTimeAsync(1));
    expect(screen.getByText("Nothing needs your attention.")).toBeVisible();

    await act(async () => vi.advanceTimersByTimeAsync(60_000));

    expect(app.requests().filter(({ url }) => url === "/api/v1/storage/write-state")).toHaveLength(
      1,
    );
  });

  it("asks again after a read that failed while storage was accepting files", async () => {
    vi.useFakeTimers();
    const wait = (ms: number) => act(async () => vi.advanceTimersByTimeAsync(ms));
    const app = show({});
    await wait(1);

    app.route({ [WRITES]: json({ detail: "unavailable" }, 500) });
    act(() => void app.client.refetchQueries({ queryKey: ["storage", "write-state"] }));
    await wait(1);
    expect(screen.getByText("Upload status is unavailable.")).toBeVisible();

    app.route({ [WRITES]: writes("ready") });
    await wait(15_000);
    expect(screen.getByText("Nothing needs your attention.")).toBeVisible();
  });

  it("waits for the storage answer before calling the workshop quiet", async () => {
    const answer = Promise.withResolvers<Response>();
    const app = show({ [WRITES]: () => answer.promise });
    await waitFor(() => {
      expect(app.requests()).toHaveLength(3);
      expect(app.client.isFetching()).toBe(1);
    });
    expect(screen.queryByText("Nothing needs your attention.")).toBeNull();

    answer.resolve(json({ state: "ready" }));

    expect(await screen.findByText("Nothing needs your attention.")).toBeVisible();
  });

  it.each([
    { state: "roots_unconfirmed", title: "New uploads are blocked" },
    { state: "blocked", title: "Storage needs attention" },
  ] as const)("tells a member to ask an administrator while $state", async ({ state, title }) => {
    showMember(["Workshop"], state);

    const row = await screen.findByRole("listitem");
    expect(row).toHaveTextContent(`${title}An administrator needs to check the storage settings.`);
    expect(within(row).queryByRole("link")).toBeNull();
  });

  it("does not bother a member who cannot upload", async () => {
    const app = showMember([]);

    expect(await screen.findByText("Nothing needs your attention.")).toBeVisible();
    expect(app.requests().some(({ url }) => url === "/api/v1/storage/write-state")).toBe(false);
  });

  it("keeps room for an import behind a long list of incidents", async () => {
    show({
      [WRITES]: writes("blocked"),
      [FLEET]: fleet(Array.from({ length: 14 }, (_, index) => incident("error", index + 1))),
      [INBOX]: json([waiting(7, { state: "failed", display_title: null }), waiting(8)]),
    });

    const link = await screen.findByRole("link", { name: /Pending import/ });
    expect(link).toHaveTextContent("Check why this import failed.");
    await waitFor(() => expect(screen.getAllByRole("listitem")).toHaveLength(12));
    expect(screen.queryByText("Import 8")).toBeNull();
  });

  it("describes an incident with neither printer nor job without a dead link", async () => {
    show({ [FLEET]: fleet([incident("blocked", 1, { printer: null, job: null })]) });

    const row = await screen.findByRole("listitem");
    expect(row).toHaveTextContent("Queued printReview what is blocking this job.");
    expect(within(row).queryByRole("link")).toBeNull();
  });

  it("names a job by its number when its model is gone", async () => {
    show({
      [FLEET]: fleet([incident("error", 1, { job: { id: 88, state: "printing", model: null } })]),
    });

    expect(await screen.findByRole("listitem")).toHaveTextContent(
      "Printer 1Job #88 · Check the printer error.",
    );
  });

  it.each([
    { failing: FLEET, says: "Printer status is unavailable." },
    { failing: INBOX, says: "Inbox attention is unavailable." },
    { failing: WRITES, says: "Upload status is unavailable." },
  ])("does not call the workshop quiet while $failing fails", async ({ failing, says }) => {
    const app = show({ [failing]: json({ detail: "unavailable" }, 500) });

    expect(await screen.findByText(says)).toBeVisible();
    expect(screen.queryByText("Nothing needs your attention.")).toBeNull();

    app.route({ [failing]: quiet[failing] });
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByText("Nothing needs your attention.")).toBeVisible();
  });
});

describe("the month's prints", () => {
  const month: PrintStatisticsRead = {
    period: "30d",
    start_at: "2026-02-09T12:00:00Z",
    end_at: "2026-03-11T12:00:00Z",
    total_prints: 3,
    total_cost: 42.5,
    total_filament_g: 2500,
    avg_filament_g: null,
    total_print_time_s: 36_000,
    top_collections: [],
    top_filaments: [],
    top_models: [],
    top_printers: [],
    cost_over_time: [{ bucket: "2026-03-10", cost: 20, filament_g: null, print_count: 3 }],
    outcomes: { failed: 1, cancelled: 0 },
    left_out: [],
    prints_without_model: 0,
    printer_failures: [],
    data_coverage: {
      recorded_time: 0,
      slicer_time: 0,
      recorded_filament: 0,
      slicer_filament: 0,
      known_cost: 0,
    },
    printer_filaments: [],
  };
  const figure = async (label: string) => (await screen.findByText(label)).parentElement;

  function show(stats: Partial<PrintStatisticsRead>, currency: string | null = "EUR") {
    renderApp(
      <>
        <PrintMonthWidget />
        <PrinterActivityWidget />
      </>,
      {
        auth: adminSession({ verified: true }),
        routes: {
          "GET /api/v1/models/stats/prints": json({ ...month, ...stats }),
          "GET /api/v1/config":
            currency === null
              ? json({ detail: "unavailable" }, 500)
              : json(aVaultConfig({ currency })),
        },
      },
    );
  }

  it("does not price the month in a currency it could not read", async () => {
    show({}, null);

    expect(await figure("Filament cost")).toHaveTextContent("Cost unavailable");
    expect(await figure("Filament used")).toHaveTextContent("2.5 kg");
  });

  it("reads a small month of filament in grams", async () => {
    show({ total_filament_g: 0.72 });

    expect(await figure("Filament used")).toHaveTextContent("0.72 g");
  });

  it("leaves unrecorded totals blank instead of zero", async () => {
    show({ total_cost: null, total_filament_g: null });

    expect(await figure("Filament used")).toHaveTextContent(/^Filament used—$/);
    await waitFor(async () =>
      expect(await figure("Filament cost")).toHaveTextContent(/^Filament cost—$/),
    );
  });

  it("counts prints without a Model instead of denying them", async () => {
    renderApp(<MostPrintedWidget />, {
      auth: adminSession({ verified: true }),
      routes: {
        "GET /api/v1/models/stats/prints": json({ ...month, prints_without_model: 3 }),
        "GET /api/v1/config": json(aVaultConfig()),
      },
    });

    expect(
      await screen.findByText("Completed prints without a Model in the library: 3"),
    ).toBeVisible();
    expect(screen.queryByText("No prints finished in the last 30 days.")).toBeNull();
  });

  it("leaves an unrecorded print time blank", async () => {
    show({ total_print_time_s: 0 });

    expect(await figure("Print time")).toHaveTextContent(/^Print time—$/);
  });

  it("shows seconds of printing", async () => {
    show({
      total_print_time_s: 57,
      data_coverage: { ...month.data_coverage, recorded_time: 1 },
    });

    expect(await figure("Print time")).toHaveTextContent(/^Print time57s$/);
  });

  it("claims no success rate when every job was cancelled", async () => {
    show({ total_prints: 0, outcomes: { failed: 0, cancelled: 2 } });

    expect(await figure("Success rate")).toHaveTextContent(/^Success rate—$/);
  });

  it("ranks a printer that has since been removed without linking to it", async () => {
    show({
      top_printers: [
        { printer_id: 8, name: "Voron", print_count: 5, print_time_s: 3600 },
        { printer_id: null, name: "Old Ender", print_count: 2, print_time_s: 600 },
      ],
    });

    expect(await screen.findByRole("link", { name: /Voron/ })).toHaveAttribute(
      "href",
      "/printers/8",
    );
    expect(screen.getByText("Old Ender")).toBeVisible();
    expect(screen.queryByRole("link", { name: /Old Ender/ })).toBeNull();
  });
});
