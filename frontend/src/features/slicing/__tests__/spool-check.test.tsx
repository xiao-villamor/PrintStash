/** Preview must never promise filament from an old reading or another physical feed. */
import "@testing-library/jest-dom/vitest";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { formatMessage } from "@/lib/locale";
import { defaultQueryApi, QueryApiProvider, type QueryApi } from "@/lib/queries";
import { queryKeys } from "@/lib/query-client";
import { aSlice, sliceCatalog } from "@/test-support/slicing";
import type { FleetSpoolLevel, FleetSpoolLevels } from "@/types/printers";
import type { SliceCatalog, SliceFeed, SlicePlan } from "@/types/slicing";
import english from "../messages/en.json";
import { SpoolCheck } from "../spool-check";
import type { SliceText } from "../text";

const text: SliceText = (key, values) => formatMessage("en", english[key], values);
const printer = sliceCatalog.printers[0];
const feed = { ...printer.feeds[0], id: "manual:ams:0:1", spool_id: 4 };
const level = {
  printer_id: printer.id,
  slot_key: "ams:0:1",
  spool_id: feed.spool_id,
  remaining_weight: 52.4,
  used_weight: 47.6,
} satisfies FleetSpoolLevel;
const stock: FleetSpoolLevels = {
  status: "available",
  read_at: "2027-01-01T10:00:00Z",
  levels: [level],
};

function loaded(...feeds: SliceFeed[]): SliceCatalog {
  return { ...sliceCatalog, printers: [{ ...printer, feeds }] };
}

function snapshot(selected: SliceFeed): SlicePlan {
  const { plan } = aSlice();
  return {
    ...plan,
    configuration: {
      ...plan.configuration,
      printer_id: printer.id,
      feed_id: selected.id,
      spool_id: selected.spool_id,
    },
    target: {
      printer_name: printer.name,
      printer_profile_id: null,
      feed: selected,
      filament: null,
      expenses: null,
    },
  };
}

const preview = { text, plan: snapshot(feed), catalog: loaded(feed), grams: 38 };

function open(props: Partial<Parameters<typeof SpoolCheck>[0]> = {}, seed?: FleetSpoolLevels) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  if (seed) client.setQueryData(queryKeys.fleetSpoolLevels, seed);
  const read = vi.fn<QueryApi["getFleetSpoolLevels"]>().mockResolvedValue(stock);
  const api = { ...defaultQueryApi, getFleetSpoolLevels: read };
  const view = render(<SpoolCheck {...preview} {...props} />, {
    wrapper: ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={client}>
        <QueryApiProvider value={api}>{children}</QueryApiProvider>
      </QueryClientProvider>
    ),
  });
  return { ...view, client, read };
}

describe("SpoolCheck", () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ["Date", "setInterval", "clearInterval"] });
    vi.setSystemTime(new Date("2027-01-01T10:00:30Z"));
  });

  afterEach(() => vi.useRealTimers());

  function dual() {
    const first = { ...feed, id: "manual:ams:0:2", spool_id: 8 };
    const plan = snapshot(first);
    const slot = { profile_id: plan.profile.id, profile_sha256: plan.profile.sha256 };
    plan.configuration.filaments = [
      { ...slot, color: "#FFCC00" },
      { ...slot, color: "#00CCFF", supply: { feed_id: feed.id, spool_id: feed.spool_id } },
    ];
    plan.additional_materials = [{ feed, filament: null }];
    return { plan, catalog: loaded(first, feed), index: 1, grams: 8 };
  }
  it("tracks secondary feeds separately", () => {
    open(dual(), stock);
    expect(screen.getByRole("status")).toHaveTextContent("52.4g left · 8g needed");
  });
  it("ignores a replacement on a secondary feed", () => {
    const props = dual();
    props.catalog = loaded({ ...feed, spool_id: 9 });
    const { read } = open(props, stock);
    expect(read).not.toHaveBeenCalled();
    expect(screen.queryByRole("status")).toBeNull();
  });

  it.each([{ source: "manual" }, { source: "bambu_ams" }])(
    "reads only the matching physical slot for $source",
    ({ source }) => {
      const current = { ...feed, id: source + ":ams:0:1" };
      const inventory = {
        ...stock,
        levels: [
          { ...level, printer_id: 9, remaining_weight: 10 },
          { ...level, slot_key: "1", remaining_weight: 20 },
          level,
        ],
      };

      open({ plan: snapshot(current), catalog: loaded(current) }, inventory);

      expect(screen.getByRole("status")).toHaveTextContent("52.4g left · 38g needed");
    },
  );

  it.each([
    { case: "zero stock", remaining: 0, expected: "Not enough filament · 0g left · 38g needed" },
    { case: "the exact estimate", remaining: 38, expected: "38g left · 38g needed" },
    {
      case: "a fractional shortfall",
      remaining: 37.99,
      expected: "Not enough filament · 37.99 g left · 38 g needed",
    },
  ])("reports $case without blocking the preview", ({ remaining, expected }) => {
    const inventory = { ...stock, levels: [{ ...level, remaining_weight: remaining }] };

    open({}, inventory);

    expect(screen.getByRole("status").textContent).toBe(expected);
    expect(screen.queryByRole("alertdialog")).toBeNull();
  });

  it.each([
    { case: "an offline result", props: { catalog: null } },
    { case: "no printer", props: { plan: aSlice().plan } },
    { case: "an untracked spool", props: { plan: snapshot({ ...feed, spool_id: null }) } },
    {
      case: "an inconsistent snapshot",
      props: {
        plan: { ...preview.plan, configuration: { ...preview.plan.configuration, spool_id: 7 } },
      },
    },
    { case: "a missing printer", props: { catalog: { ...sliceCatalog, printers: [] } } },
    { case: "a changed material", props: { catalog: loaded({ ...feed, material: "PETG" }) } },
    { case: "a stale result", props: { plan: snapshot({ ...feed, stale: true }) } },
    { case: "a stale feed", props: { catalog: loaded({ ...feed, stale: true }) } },
    {
      case: "a different source",
      props: { catalog: loaded({ ...feed, id: "bambu_ams:ams:0:1" }) },
    },
    { case: "a replacement spool", props: { catalog: loaded({ ...feed, spool_id: 5 }) } },
    {
      case: "an ambiguous feed",
      props: { catalog: loaded(feed, { ...feed, id: "bambu_ams:ams:0:1" }) },
    },
    { case: "a missing estimate", props: { grams: Number.NaN } },
    { case: "a nonpositive estimate", props: { grams: 0 } },
    {
      case: "a display-only source",
      props: {
        plan: snapshot({ ...feed, id: "qidi_box:ams:0:1" }),
        catalog: loaded({ ...feed, id: "qidi_box:ams:0:1" }),
      },
    },
  ])("skips inventory for $case", ({ props }) => {
    const { read } = open(props);

    expect(read).not.toHaveBeenCalled();
    expect(screen.queryByRole("status")).toBeNull();
  });

  it.each([
    { case: "no service", data: { status: "not_configured" } },
    { case: "unreachable inventory", data: { status: "unavailable" } },
    { case: "unknown time", data: { read_at: null } },
    { case: "a malformed time", data: { read_at: "invalid" } },
    { case: "a future reading", data: { read_at: "2027-01-01T10:01:00Z" } },
    { case: "a stale reading", data: { read_at: "2027-01-01T09:59:30Z" } },
    { case: "an empty response", data: { levels: [] } },
    { case: "duplicate records", data: { levels: [level, level] } },
    { case: "a different spool", data: { levels: [{ ...level, spool_id: 77 }] } },
    { case: "a different printer", data: { levels: [{ ...level, printer_id: 77 }] } },
    { case: "a different slot", data: { levels: [{ ...level, slot_key: "1" }] } },
    { case: "unknown weight", data: { levels: [{ ...level, remaining_weight: null }] } },
    { case: "a negative weight", data: { levels: [{ ...level, remaining_weight: -1 }] } },
    { case: "a nonfinite weight", data: { levels: [{ ...level, remaining_weight: Infinity }] } },
  ] satisfies { case: string; data: Partial<FleetSpoolLevels> }[])(
    "withholds uncertain inventory for $case",
    ({ data }) => {
      open({}, { ...stock, ...data });

      expect(screen.queryByRole("status")).toBeNull();
    },
  );

  it("withdraws the weight when the spool changes", async () => {
    const { rerender, read } = open();
    expect(await screen.findByRole("status")).toHaveTextContent("52.4g left");

    rerender(<SpoolCheck {...preview} catalog={loaded({ ...feed, spool_id: 9 })} />);

    expect(read).toHaveBeenCalledOnce();
    expect(screen.queryByRole("status")).toBeNull();
  });

  it("expires a reading before the next refresh", async () => {
    open({}, stock);
    expect(screen.getByRole("status")).toBeVisible();

    await act(() => vi.advanceTimersByTimeAsync(30_000));

    expect(screen.queryByRole("status")).toBeNull();
  });

  it("withdraws cached weight after a failed refresh", async () => {
    const { client, read } = open({}, stock);
    expect(screen.getByRole("status")).toBeVisible();
    read.mockRejectedValueOnce(new Error("Inventory unavailable"));

    await act(() => client.invalidateQueries({ queryKey: queryKeys.fleetSpoolLevels }));

    await waitFor(() => expect(screen.queryByRole("status")).toBeNull());
  });
});
