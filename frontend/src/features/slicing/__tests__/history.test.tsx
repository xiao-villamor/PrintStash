/** Slice history retains older results and compares only authorized native preview links. */
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { formatMessage } from "@/lib/locale";
import { json, renderApp, type RouteTable } from "@/test-support/render";
import { aSlice, sliceDefaults, sliceModel } from "@/test-support/slicing";
import type { SliceComparison, SliceStatus } from "@/types/slicing";
import { History } from "../history";
import english from "../messages/en.json";

const root = "/api/v1/slicing";
const page = root + "/requests?model_id=1&limit=50";
const next = page + "&before=before%2B%2F%3D";
const older = aSlice({ id: "older", stage: "saved", revision_file_id: 53 });
const local = aSlice();

function history(items: SliceStatus[], next_cursor: string | null = null) {
  return json({
    items: items.map((item) => ({ ...item, settings: sliceDefaults, material: "PLA" })),
    next_cursor,
  });
}
function comparison(left: SliceStatus, right: SliceStatus, values: Partial<SliceComparison> = {}) {
  return json({
    left,
    right,
    changed_settings: [],
    changed_objects: [],
    artifact_changed:
      left.model_id !== right.model_id || left.source_file_id !== right.source_file_id,
    source_changed:
      left.model_id !== right.model_id || left.source_file_id !== right.source_file_id,
    profile_changed: false,
    placement_changed: false,
    placement_pairs: [],
    seconds_delta: 0,
    grams_delta: 0,
    cost_delta: 0,
    ...values,
  } satisfies SliceComparison);
}
async function start(routes: RouteTable = {}, current: SliceStatus | null = null) {
  const user = userEvent.setup();
  const view = renderApp(
    <History
      model={sliceModel}
      current={current}
      text={(key, values) => formatMessage("en", english[key], values)}
      disabled={false}
      openSlice={vi.fn<() => void>()}
    />,
    { routes: { [`GET ${page}`]: history([local]), ...routes } },
  );
  await user.click(await screen.findByRole("button", { name: "Slice history" }));
  const modal = within(await screen.findByRole("dialog"));
  const button = (name: string) => modal.findByRole("button", { name });
  const reads = () => view.requestsWithMethod("GET").map((request) => request.url);
  return { view, modal, user, button, reads };
}

afterEach(() => vi.unstubAllGlobals());

describe("Slice history", () => {
  it("reaches saved slices beyond fifty cancelled attempts", async () => {
    const cancelled = Array.from({ length: 50 }, (_, index) =>
      aSlice({ id: `cancelled${index}`, stage: "cancelled", result: null }),
    );
    const { modal, user, button, reads } = await start({
      [`GET ${page}`]: history(cancelled, "before+/="),
      [`GET ${next}`]: history([local, older]),
      [`GET ${root}/compare`]: comparison(older, local),
    });
    const load = await button("Load older slices");
    expect(modal.getAllByRole("listitem")).toHaveLength(50);
    expect(modal.queryByRole("button", { name: "Compare slices" })).toBeNull();
    await user.click(load);
    const compare = await button("Compare slices");
    expect(modal.getAllByRole("listitem")).toHaveLength(52);
    expect(modal.queryByRole("button", { name: "Load older slices" })).toBeNull();
    await user.click(compare);
    expect(await modal.findByRole("table", { name: "Compare slices" })).toBeVisible();
    expect(reads()).toEqual([page, next, root + "/compare?left=older&right=slice1"]);
  });

  it("retries an unavailable history page in place", async () => {
    const { modal, user, view, button, reads } = await start({
      [`GET ${page}`]: history([local], "before+/="),
      [`GET ${next}`]: json({ detail: "slicing_unavailable" }, 503),
    });
    await user.click(await button("Load older slices"));
    const retry = await button("Retry");
    expect(modal.getByRole("listitem")).toBeVisible();
    view.route({ [`GET ${next}`]: history([older]) });
    await user.click(retry);
    await waitFor(() => expect(modal.getAllByRole("listitem")).toHaveLength(2));
    expect(reads()).toEqual([page, next, next]);
  });

  it("hides previously loaded rows on a forbidden continuation", async () => {
    const { modal, user, button } = await start({
      [`GET ${page}`]: history([local], "before+/="),
      [`GET ${next}`]: json({ detail: "slicing_not_found" }, 403),
    });
    await user.click(await button("Load older slices"));
    expect(await button("Retry")).toBeVisible();
    expect(modal.queryByRole("listitem")).toBeNull();
    expect(modal.queryByRole("button", { name: "Compare slices" })).toBeNull();
  });

  it("keeps the active review selectable beyond the current page", async () => {
    const { user, button, modal, reads } = await start(
      {
        [`GET ${page}`]: history([local], "before+/="),
        [`GET ${root}/compare`]: comparison(local, older),
      },
      older,
    );
    await user.click(await button("Compare slices"));
    expect(await modal.findByRole("table")).toBeVisible();
    expect(reads()).toEqual([page, root + "/compare?left=slice1&right=older"]);
  });
});

const linked = aSlice({
  id: "0123456789abcdef0123456789abcdef",
  model_id: 2,
  source_file_id: 19,
  plan: { ...local.plan, model_id: 2, source_file_id: 19 },
});
const path = `/models/2?slice=1&artifact=19&sliceId=${linked.id}`;
const lookup = `${root}/requests/${linked.id}`;
const pair = `${root}/compare?left=${linked.id}&right=${local.id}`;
const reversed = `${root}/compare?left=${local.id}&right=${linked.id}`;

async function fromLink(routes: RouteTable = {}) {
  const view = await start({
    [`GET ${lookup}`]: json(linked),
    [`GET ${pair}`]: comparison(linked, local),
    [`GET ${reversed}`]: comparison(local, linked),
    ...routes,
  });
  const button = await view.button("Compare slices");
  button.focus();
  await view.user.keyboard("{Enter}");
  const input = view.modal.getByRole("textbox", { name: "First slice" });
  expect(input).toHaveFocus();
  return { ...view, input };
}

describe("Compare from a preview link", () => {
  it("compares a preview link from another model with the keyboard", async () => {
    const { modal, user, button, reads } = await fromLink();
    await user.paste(window.location.origin + path);
    await user.keyboard("{Enter}");
    expect(await modal.findByRole("table", { name: "Compare slices" })).toBeVisible();
    const first = modal.getByRole("combobox", { name: "First slice" });
    expect(first).toHaveValue(linked.id);
    expect(first).toHaveDisplayValue(/Model 2/);
    expect(first).toHaveFocus();
    expect(reads()).toEqual([page, lookup, pair]);
    await user.click(await button("Swap slices"));
    expect(await modal.findByRole("table")).toBeVisible();
    expect(modal.getByRole("combobox", { name: "Second slice" })).toHaveValue(linked.id);
    expect(reads()).toEqual([page, lookup, pair, reversed]);
  });

  it.each([
    { label: "other server", url: "https://example.invalid" + path },
    { label: "credentials", url: window.location.origin.replace("//", "//name@") + path },
    { label: "non-HTTP", url: "blob:" + window.location.origin + path },
    { label: "wrong path", url: path.replace("/models/", "/printers/") },
    { label: "not a preview", url: path.replace("slice=1", "slice=0") },
    { label: "invalid ID", url: path.replace(linked.id, "bad%2Fpart") },
    { label: "duplicate ID", url: path + "&sliceId=another" },
    { label: "duplicate source", url: path + "&artifact=121" },
    { label: "malformed URL", url: "https://[" },
  ])("rejects unsafe preview links before reading a slice ($label)", async ({ url }) => {
    const { modal, user, reads } = await fromLink();
    await user.paste(url);
    await user.keyboard("{Enter}");
    expect(await modal.findByRole("alert")).toHaveTextContent("from this server");
    expect(reads()).toEqual([page]);
    expect(modal.queryByRole("table")).toBeNull();
  });

  it.each([
    { label: "wrong model", change: { model_id: 3 } },
    { label: "wrong artifact", change: { source_file_id: 44 } },
    { label: "wrong slice", change: { id: "unrelated" } },
    { label: "failed", change: { stage: "failed", result: null } },
    { label: "expired", change: { stage: "expired" } },
  ])("rejects a mismatched or unavailable result ($label)", async ({ change }) => {
    const { modal, user, reads } = await fromLink({
      [`GET ${lookup}`]: json({ ...linked, ...change }),
    });
    await user.paste(path);
    await user.keyboard("{Enter}");
    expect(await modal.findByRole("alert")).toHaveTextContent(/preview link|completed or saved/);
    expect(reads()).toEqual([page, lookup]);
    expect(modal.queryByRole("table")).toBeNull();
  });

  it("retries a forbidden linked slice after access returns", async () => {
    const { modal, user, view, input, button, reads } = await fromLink({
      [`GET ${lookup}`]: json({ detail: "forbidden" }, 403),
    });
    await user.paste(path);
    await user.keyboard("{Enter}");
    expect(await modal.findByRole("alert")).toHaveTextContent("You don’t have access");
    expect(input).toHaveValue(path);
    expect(modal.getByRole("combobox", { name: "Second slice" })).toHaveValue(local.id);
    expect(reads()).toEqual([page, lookup]);
    view.route({ [`GET ${lookup}`]: json(linked) });
    await user.click(await button("Use link"));
    expect(await modal.findByRole("table")).toBeVisible();
    expect(reads()).toEqual([page, lookup, lookup, pair]);
  });

  it("returns to local choices after cancelling a link by keyboard", async () => {
    const { modal, user, button } = await start({
      [`GET ${page}`]: history([local, older]),
      [`GET ${root}/compare`]: comparison(older, local),
    });
    await user.click(await button("Compare slices"));
    expect(await modal.findByRole("table")).toBeVisible();
    const second = modal.getByRole("combobox", { name: "Second slice" });
    await user.selectOptions(second, "From a preview link…");
    expect(modal.getByRole("textbox", { name: "Second slice" })).toHaveFocus();
    await user.keyboard("{Escape}");
    const restored = modal.getByRole("combobox", { name: "Second slice" });
    expect(restored).toHaveFocus();
    expect(restored).toHaveValue(local.id);
    expect(await modal.findByRole("table")).toBeVisible();
  });

  it("cancels an outstanding link lookup on leaving comparison", async () => {
    const deferred = Promise.withResolvers<Response>();
    const started = Promise.withResolvers<AbortSignal | null | undefined>();
    const { modal, user, button, reads } = await fromLink({
      [`GET ${lookup}`]: (_, init) => {
        started.resolve(init?.signal);
        return deferred.promise;
      },
    });
    await user.paste(path);
    await user.keyboard("{Enter}");
    const signal = await started.promise;
    await user.click(await button("Slice history"));
    expect(signal?.aborted).toBe(true);
    await act(async () => deferred.resolve(json(linked)));
    expect(modal.getByRole("heading", { name: "Slice history" })).toBeVisible();
    expect(reads()).toEqual([page, lookup]);
  });

  it("refuses to compare a slice with itself", async () => {
    const { modal, user, reads } = await fromLink();
    await user.paste("/models/1?slice=1&artifact=9&sliceId=slice1");
    await user.keyboard("{Enter}");
    expect(await modal.findByRole("alert")).toHaveTextContent("Choose a different slice.");
    expect(reads()).toEqual([page]);
  });

  it("withholds stale comparison data after a forbidden lookup", async () => {
    const { modal, user, view, button, reads } = await fromLink();
    await user.paste(path);
    await user.keyboard("{Enter}");
    expect(await modal.findByRole("table")).toBeVisible();
    await user.click(await button("Swap slices"));
    expect(await modal.findByRole("table")).toBeVisible();
    view.route({ [`GET ${pair}`]: json({ detail: "slicing_not_found" }, 403) });
    await user.click(await button("Swap slices"));
    expect(await modal.findByText("Couldn’t compare these slices")).toBeVisible();
    expect(modal.queryByRole("table")).toBeNull();
    expect(reads()).toEqual([page, lookup, pair, reversed, pair]);
  });
});

async function inspect(right = local, changes: Partial<SliceComparison> = {}) {
  const view = await start({
    [`GET ${page}`]: history([right, older]),
    [`GET ${root}/compare`]: comparison(older, right, changes),
  });
  await view.user.click(await view.button("Compare slices"));
  return {
    ...view,
    table: within(await view.modal.findByRole("table", { name: "Compare slices" })),
  };
}

describe("Slice comparison details", () => {
  it("describes changed parts within the same source file", async () => {
    const { modal } = await inspect(local, { source_changed: true });
    expect(modal.getByText("The parts on this plate changed.")).toBeVisible();
    expect(modal.queryByText("The source artifact changed.")).toBeNull();
  });
  it("labels the source without assuming an STL", async () => {
    const { table, button, user } = await inspect();
    await user.click(await button("Slicing profile"));
    expect(table.getByText("Source file")).toBeVisible();
    expect(table.queryByText("Source STL")).toBeNull();
  });
  it("keeps matching profile rows behind one disclosure", async () => {
    const { user, table, button } = await inspect();
    const profile = await button("Slicing profile");
    expect(profile).toHaveAttribute("aria-expanded", "false");
    expect(table.getByText("Production cost")).toBeVisible();
    expect(table.queryByText("Source file")).toBeNull();
    expect(table.queryByText("OrcaSlicer 2.5.3")).toBeNull();
    await user.click(profile);
    expect(profile).toHaveAttribute("aria-expanded", "true");
    expect(table.getAllByText("OrcaSlicer 2.5.3")).toHaveLength(2);
    expect(table.getAllByText("Bracket.stl")).toHaveLength(2);
    expect(table.queryByText("Inventory material")).toBeNull();
    await user.click(profile);
    expect(table.queryByText("Source file")).toBeNull();
  });

  it("distinguishes same-name presets by their installed IDs", async () => {
    const another = structuredClone(local);
    another.plan.profile.id = "x1c-textured";
    another.plan.configuration.profile_id = another.plan.profile.id;
    another.plan.profile.sha256 = "f".repeat(64);
    another.plan.configuration.profile_sha256 = another.plan.profile.sha256;
    const { table } = await inspect(another, { profile_changed: true });
    expect(table.getByText("x1c-standard")).toBeVisible();
    expect(table.getByText("x1c-textured")).toBeVisible();
    expect(table.queryByText("0.20 mm Standard")).toBeNull();
  });

  it("distinguishes replaced builds under the same identifiers", async () => {
    const rebuilt = structuredClone(local);
    rebuilt.plan.profile.sha256 = "f".repeat(64);
    rebuilt.plan.configuration.profile_sha256 = rebuilt.plan.profile.sha256;
    rebuilt.plan.engine.binary_sha256 = "a".repeat(64);
    const { table } = await inspect(rebuilt, { profile_changed: true });
    expect(table.getByText("x1c-standard · cccccccccccc")).toBeVisible();
    expect(table.getByText("x1c-standard · ffffffffffff")).toBeVisible();
    expect(table.getByText("OrcaSlicer 2.5.3 · dddddddddddd")).toBeVisible();
    expect(table.getByText("OrcaSlicer 2.5.3 · aaaaaaaaaaaa")).toBeVisible();
  });

  it("scopes matching source identifiers to their own models", async () => {
    const remote = structuredClone(linked);
    remote.source_file_id = local.source_file_id;
    remote.plan.source_file_id = local.source_file_id;
    const { modal, user } = await fromLink({
      [`GET ${lookup}`]: json(remote),
      [`GET ${pair}`]: comparison(remote, local),
    });
    await user.paste(path.replace("artifact=19", "artifact=9"));
    await user.keyboard("{Enter}");
    const table = within(await modal.findByRole("table"));
    expect(modal.getByText("The source artifact changed.")).toBeVisible();
    expect(table.getByText("Model 1 · Bracket.stl")).toBeVisible();
    const external = table.getByText(/^Model 2 · /);
    expect(external).not.toHaveTextContent("Bracket.stl");
  });

  it("lists only changed profile fields initially", async () => {
    const changed = structuredClone(local);
    changed.plan.profile.machine = "M1";
    changed.plan.profile.process = "0.16 mm Fine";
    const { table } = await inspect(changed, { profile_changed: true });
    expect(table.getByText("M1")).toBeVisible();
    expect(table.getByText("0.16 mm Fine")).toBeVisible();
    expect(table.queryByText("PLA Basic")).toBeNull();
  });

  it("signs production cost differences in both views", async () => {
    const changed = structuredClone(local);
    if (!changed.result) throw new Error("Missing test result");
    changed.result.cost = {
      ...changed.result.cost,
      total: 1.33,
      material: 1.01,
      electricity: 0.04,
    };
    const { user, button, table } = await inspect(changed, { cost_delta: 0.21 });
    expect(table.getByText("+$0.21")).toBeVisible();
    await user.click(await button("Cost breakdown"));
    expect(table.getByText("+$0.25")).toBeVisible();
    expect(table.getByText("-$0.04")).toBeVisible();
    const equipment = table.getByRole("row", { name: /Equipment and upkeep/ });
    expect(within(equipment).getByRole("cell", { name: "$0.00" })).toBeVisible();
    expect(table.queryByText("OrcaSlicer 2.5.3")).toBeNull();
  });

  it("avoids a monetary delta across currencies", async () => {
    const changed = structuredClone(local);
    if (!changed.result) throw new Error("Missing test result");
    changed.result.cost.currency = "EUR";
    const { user, button, table, modal } = await inspect(changed, { cost_delta: null });
    expect(modal.getByText(/same currency/)).toBeVisible();
    await user.click(await button("Cost breakdown"));
    for (const name of [/Production cost/, /Inventory material/]) {
      const row = table.getByRole("row", { name });
      expect(within(row).getByRole("cell", { name: "—" })).toBeVisible();
    }
  });
});
