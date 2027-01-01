/** Model access, profile selection, durable jobs and revision saving share the real HTTP client. */
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { aRevision } from "@/test-support/factories";
import { setEventSocketFactory } from "@/lib/events";
import { useSearchParams } from "@/lib/navigation";
import {
  aSlice,
  sliceCatalog,
  sliceDefaults,
  sliceEngine,
  sliceFile,
  sliceModel,
  sliceProfile,
} from "@/test-support/slicing";
import { bracketSoup } from "@/test-support/meshes";
import { json, renderApp, type RouteTable } from "@/test-support/render";
import type { SliceInput, SliceRequest, SliceStatus } from "@/types/slicing";
import { origin, atPose } from "../placement";
import SlicingWorkspace from "../workspace";

const root = "/api/v1/slicing";
const disabled = { enabled: false, engines: [] };
const initial = atPose({ name: "Bracket.stl", positions: bracketSoup(), file: null }, origin);
const queued = aSlice({ stage: "queued", result: null });

function Address() {
  return <output aria-label="Slice address">{useSearchParams().toString()}</output>;
}

function open(
  routes: RouteTable = {},
  replay: SliceStatus | null = null,
  at?: string,
  model = sliceModel,
) {
  return renderApp(
    <>
      <SlicingWorkspace model={model} />
      {at && <Address />}
    </>,
    {
      at: at ?? "/models/1?slice=1&artifact=9" + (replay ? "&sliceId=" + replay.id : ""),
      routes: {
        "GET /api/v1/slicing/engines": json({ enabled: true, engines: [sliceEngine] }),
        "GET /api/v1/slicing/profiles": json(sliceCatalog),
        "GET /api/v1/slicing/requests/slice1/gcode": json({ detail: "slicing_expired" }, 410),
        "GET /api/v1/slicing/requests/slice1": json(replay ?? queued),
        "POST /api/v1/slicing/validate": json({
          plan: queued.plan,
          validation_token: "bound-plan",
        }),
        "POST /api/v1/slicing/requests": json(queued, 202),
        ...routes,
      },
      seed: [
        [
          ["slicing", "plate", sliceFile.id, sliceFile.sha256, replay?.id ?? null],
          [{ number: 1, items: [initial] }],
        ],
      ],
    },
  );
}

function button(name: string) {
  return screen.getByRole("button", { name });
}
function tab(name: string) {
  return screen.getByRole("tab", { name });
}
async function advancedStrength(user: ReturnType<typeof userEvent.setup>) {
  await user.click(await screen.findByRole("radio", { name: "Advanced" }));
  await user.click(tab("Strength"));
}

function input(name: string) {
  return screen.getByRole("spinbutton", { name });
}

beforeEach(() => {
  window.localStorage.removeItem("printstash.slicing.detail");
  vi.stubGlobal("scrollTo", () => {});
  setEventSocketFactory(async () => ({
    onopen: null,
    onclose: null,
    onmessage: null,
    send() {},
    close() {},
  }));
});
afterEach(() => vi.unstubAllGlobals());

describe("SlicingWorkspace", () => {
  it("reports an unavailable engine", async () => {
    open({ "GET /api/v1/slicing/engines": json(disabled) });
    expect(await screen.findByText("Slicing is optional")).toBeVisible();
    expect(screen.getByRole("link", { name: "Installation guide" })).toHaveAttribute(
      "href",
      expect.stringContaining("docs/slicers.md#slice-in-printstash"),
    );
    expect(screen.queryByText("Slice plate")).not.toBeInTheDocument();
  });
  it("offers a desktop handoff with the server engine disabled", async () => {
    const user = userEvent.setup();
    const view = open({ "GET /api/v1/slicing/engines": json(disabled) });
    await screen.findByText("Slicing is optional");
    expect(screen.queryByText(/VAULT_SLICING/)).not.toBeInTheDocument();
    await user.click(button("Open in slicer"));
    expect(await screen.findByRole("menuitem", { name: "OrcaSlicer" })).toBeVisible();
    expect(view.requestsWithMethod("POST")).toHaveLength(0);
  });

  it("prevents discovery of a disabled provider", async () => {
    const view = open({
      "GET /api/v1/slicing/engines": json({ enabled: false, engines: [sliceEngine] }),
    });
    expect(await screen.findByText("Slicing is optional")).toBeVisible();
    expect(view.requestsWithMethod("GET").map((item) => item.url)).toEqual([root + "/engines"]);
  });
  it("retries a failed catalog read", async () => {
    const user = userEvent.setup();
    const view = open({
      "GET /api/v1/slicing/profiles": json({ detail: "slicing_unavailable" }, 503),
    });
    await screen.findByRole("button", { name: "Retry" });
    view.route({ "GET /api/v1/slicing/profiles": json(sliceCatalog) });
    await user.click(button("Retry"));
    expect(await screen.findByRole("button", { name: "Slice plate" })).toBeEnabled();
  });
  it("keeps access control when opening the editor", async () => {
    const view = renderApp(<SlicingWorkspace model={{ ...sliceModel, effective_role: "view" }} />, {
      at: "/models/1?slice=1&artifact=9",
    });
    expect(await screen.findByText(/Sign in with edit access/)).toBeVisible();
    expect(view.requests()).toEqual([]);
  });
  it("slices the selected plate while retaining independent edits on other plates", async () => {
    const user = userEvent.setup();
    const view = open();
    await user.click(await screen.findByRole("button", { name: "Duplicate" }));
    await advancedStrength(user);
    fireEvent.change(input("Wall loops"), { target: { value: "4" } });
    await user.click(button("Add plate"));
    expect(tab("Plate 2")).toHaveAttribute("aria-selected", "true");
    expect(screen.queryByRole("group", { name: "Objects on plate" })).not.toBeInTheDocument();
    fireEvent.change(input("Wall loops"), { target: { value: "3" } });
    await user.click(tab("Plate 1"));
    expect(input("Wall loops")).toHaveValue(4);
    expect(screen.getByRole("group", { name: "Objects on plate" })).toBeVisible();
    await user.click(tab("Plate 2"));
    expect(input("Wall loops")).toHaveValue(3);
    await user.click(button("Slice plate"));
    await screen.findByText("Queued for slicing");
    expect(tab("Plate 1")).toBeDisabled();
    expect(button("Add plate")).toBeDisabled();
    const [validate, submit] = view.requestsWithMethod("POST");
    const { configuration }: SliceInput = JSON.parse(validate.body);
    expect(configuration.plate_number).toBe(2);
    expect(configuration.settings.wall_loops).toBe(3);
    expect(configuration.objects).toEqual([{ ...origin, source: 0 }]);
    expect(configuration.other_plates[0].number).toBe(1);
    expect(configuration.other_plates[0].settings.wall_loops).toBe(4);
    expect(configuration.other_plates[0].objects).toHaveLength(2);
    expect(JSON.parse(submit.body).input.configuration).toEqual(configuration);
  });
  it("requires confirmation to discard a duplicate plate", async () => {
    const user = userEvent.setup();
    const view = open();
    await user.click(await screen.findByRole("button", { name: "Plate options" }));
    await user.click(screen.getByRole("menuitem", { name: "Duplicate plate" }));
    expect(tab("Plate 2")).toHaveAttribute("aria-selected", "true");
    await user.click(button("Plate options"));
    await user.click(screen.getByRole("menuitem", { name: "Remove plate" }));
    await user.click(button("Cancel"));
    expect(tab("Plate 2")).toBeVisible();
    await user.click(button("Plate options"));
    await user.click(screen.getByRole("menuitem", { name: "Remove plate" }));
    await user.click(button("Remove plate"));
    expect(screen.queryByRole("tab", { name: "Plate 2" })).not.toBeInTheDocument();
    expect(view.requestsWithMethod("POST")).toHaveLength(0);
  });
  it("keeps a completed preview on its own plate", async () => {
    const user = userEvent.setup();
    const view = open({}, aSlice());
    await user.click(await screen.findByRole("button", { name: "Add plate" }));
    expect(button("Preview")).toBeDisabled();
    expect(screen.queryByText("240 layers")).not.toBeInTheDocument();
    await user.click(tab("Plate 1"));
    await user.click(button("Preview"));
    expect(await screen.findByText("240 layers")).toBeVisible();
    expect(view.requestsWithMethod("POST")).toHaveLength(0);
  });
  it("sends exact settings to the server provider", async () => {
    const user = userEvent.setup();
    const view = open();
    await screen.findByText("Ready to slice");
    await user.click(button("Move"));
    await user.clear(input("X position in mm"));
    await user.type(input("X position in mm"), "12");
    await user.tab();
    await advancedStrength(user);
    fireEvent.change(input("Sparse infill density"), { target: { value: "25" } });
    await user.click(button("Slice plate"));
    await screen.findByText("Queued for slicing");
    const expected = {
      model_id: 1,
      source_file_id: 9,
      source_sha256: sliceFile.sha256,
      design_version_id: 52,
      extras: [],
      configuration: {
        ...queued.plan.configuration,
        settings: { ...sliceDefaults, sparse_infill_density: 25 },
        objects: [{ ...origin, x: 12, source: 0 }],
      },
    };
    const [validate, submit] = view.requestsWithMethod("POST");
    expect(validate.url).toBe(root + "/validate");
    expect(JSON.parse(validate.body)).toEqual(expected);
    expect(submit.url).toBe(root + "/requests");
    const request: SliceRequest = JSON.parse(submit.body);
    expect(request.idempotency_key).toMatch(/^[a-f0-9]{32}$/);
    expect(request).toEqual({
      input: expected,
      validation_token: "bound-plan",
      idempotency_key: request.idempotency_key,
    });
    expect(screen.getByRole("progressbar")).toBeVisible();
  });
  it("cancels an active request", async () => {
    const user = userEvent.setup();
    const view = open(
      { "POST /api/v1/slicing/requests/slice1/cancel": json({ ...queued, stage: "cancelled" }) },
      queued,
    );
    await user.click(await screen.findByRole("button", { name: "Cancel" }));
    expect(await screen.findByText("Slice cancelled")).toBeVisible();
    expect(view.requestsWithMethod("POST").map((item) => item.url)).toEqual([
      root + "/requests/slice1/cancel",
    ]);
    expect(button("Slice plate")).toBeEnabled();
  });
  it("never runs a job for validation alone", async () => {
    const user = userEvent.setup();
    const view = open();
    await user.click(await screen.findByRole("button", { name: "Validate" }));
    expect(await screen.findByText("Configuration validated")).toBeVisible();
    expect(view.requestsWithMethod("POST").map((item) => item.url)).toEqual([root + "/validate"]);
  });
  it("reuses a submission key after a lost reply", async () => {
    const user = userEvent.setup();
    const view = open({
      "POST /api/v1/slicing/requests": () => {
        throw new TypeError("Failed to fetch");
      },
    });
    await user.click(await screen.findByRole("button", { name: "Slice plate" }));
    await screen.findByText(/didn’t confirm the request/);
    view.route({ "POST /api/v1/slicing/requests": json(queued, 202) });
    await user.click(button("Slice plate"));
    await screen.findByText("Queued for slicing");
    const calls = view.requestsWithMethod("POST").map((item) => item.body);
    expect(calls).toHaveLength(3);
    expect(calls[2]).toBe(calls[1]);
  });
  it("refuses a stale completion", async () => {
    const deferred = Promise.withResolvers<Response>();
    const user = userEvent.setup();
    const view = open({ "POST /api/v1/slicing/requests": () => deferred.promise });
    await user.click(await screen.findByRole("button", { name: "Slice plate" }));
    await waitFor(() => expect(view.requestsWithMethod("POST")).toHaveLength(2));
    view.unmount();
    await act(async () => {
      deferred.resolve(json(aSlice(), 202));
      await deferred.promise;
    });
    expect(view.client.getQueryData(["slicing", "requests", "slice1"])).toBeUndefined();
  });
  it("keeps revision actions out of an unsliced plate", async () => {
    open();
    await screen.findByText("Ready to slice");
    expect(screen.queryByText("View revisions")).not.toBeInTheDocument();
    expect(screen.queryByText(/New revisions need testing/)).not.toBeInTheDocument();
    expect(screen.queryByRole("group", { name: "Objects on plate" })).not.toBeInTheDocument();
    expect(screen.getByText("Bracket.stl")).toBeVisible();
    expect(button("Slice plate")).toBeEnabled();
  });

  it("preserves a named draft across workspace changes", async () => {
    const user = userEvent.setup();
    const view = open({}, aSlice());
    await user.type(await screen.findByLabelText("Revision name"), "Review this");
    expect(screen.queryByRole("button", { name: "Validate" })).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Layer height")).not.toBeInTheDocument();
    await user.click(tab("Cost breakdown"));
    expect(screen.getByText("$0.76")).toBeVisible();
    expect(button("Save revision")).toBeEnabled();
    await user.click(button("Prepare"));
    expect(screen.queryByRole("button", { name: "Save revision" })).not.toBeInTheDocument();
    expect(screen.getByLabelText("Layer height")).toBeEnabled();
    await user.click(button("Preview"));
    expect(screen.getByLabelText("Revision name")).toHaveValue("Review this");
    expect(tab("Cost breakdown")).toHaveAttribute("aria-selected", "true");
    expect(view.requestsWithMethod("POST")).toHaveLength(0);
  });

  it("remembers the last process tab across preview", async () => {
    const user = userEvent.setup();
    open({}, aSlice());
    await user.click(await screen.findByRole("button", { name: "Prepare" }));
    await advancedStrength(user);
    await user.click(button("Preview"));
    await user.click(button("Prepare"));
    expect(tab("Strength")).toHaveAttribute("aria-selected", "true");
    expect(input("Wall loops")).toHaveValue(2);
  });

  it("keeps selection available for multiple objects", async () => {
    const user = userEvent.setup();
    open();
    await user.click(await screen.findByRole("button", { name: "Duplicate" }));
    const objects = screen.getByRole("group", { name: "Objects on plate" });
    const [first, second] = within(objects).getAllByRole("button");
    expect(second).toHaveAttribute("aria-pressed", "true");
    await user.click(first);
    expect(first).toHaveAttribute("aria-pressed", "true");
    await user.click(button("Undo"));
    expect(screen.queryByRole("group", { name: "Objects on plate" })).not.toBeInTheDocument();
  });

  it("recovers an existing request", async () => {
    const user = userEvent.setup();
    const view = open({}, aSlice());
    expect(await screen.findByText("240 layers")).toBeVisible();
    expect(button("Preview")).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByText("$1.12")).toBeVisible();
    await user.click(tab("Cost breakdown"));
    expect(screen.getByText("$0.76")).toBeVisible();
    expect(screen.getByText("$0.08")).toBeVisible();
    expect(screen.getByText("$0.25")).toBeVisible();
    expect(screen.getByText("$0.03")).toBeVisible();
    expect(view.requestsWithMethod("POST")).toEqual([]);
  });
  it("opens an earlier design version from a request link", async () => {
    const model = {
      ...sliceModel,
      active_design_version_id: 53,
      files: [sliceFile, { ...sliceFile, id: 10, design_version_id: 53 }],
    };
    const view = renderApp(<SlicingWorkspace model={model} />, {
      at: "/models/1?slice=1&sliceId=slice1",
      routes: {
        "GET /api/v1/slicing/requests/slice1": json(aSlice()),
        "GET /api/v1/slicing/engines": json(disabled),
      },
      seed: [
        [
          ["slicing", "plate", sliceFile.id, sliceFile.sha256, "slice1"],
          [{ number: 1, items: [initial] }],
        ],
      ],
    });
    expect(await screen.findByText("240 layers")).toBeVisible();
    expect(view.requestsWithMethod("POST")).toHaveLength(0);
  });
  it("rejects conflicting source selectors", async () => {
    const view = open({}, aSlice({ source_file_id: 15 }));
    expect(await screen.findByText("Couldn’t open this slice")).toBeVisible();
    expect(view.requestsWithMethod("GET").map((item) => item.url)).toEqual([
      root + "/requests/slice1",
    ]);
  });
  it("changes the slice engine without moving objects", async () => {
    const user = userEvent.setup();
    const companion = { ...sliceEngine, id: "local", name: "Desktop" };
    const view = open(
      {
        "GET /api/v1/slicing/engines": json({ enabled: true, engines: [sliceEngine, companion] }),
        "GET /api/v1/slicing/profiles?engine_id=local": json({
          ...sliceCatalog,
          profiles: [sliceCatalog.profiles[1]],
        }),
      },
      aSlice(),
    );
    await user.click(await screen.findByRole("button", { name: "Prepare" }));
    await user.click(button("Move"));
    await user.clear(input("X position in mm"));
    await user.type(input("X position in mm"), "14");
    await user.tab();
    await user.selectOptions(screen.getByLabelText("Engine"), "local");
    await waitFor(() => expect(screen.getByLabelText("Process")).toHaveValue("fine"));
    expect(button("Preview")).toBeDisabled();
    await user.click(button("Validate"));
    await screen.findByText("Configuration validated");
    expect(JSON.parse(view.requestsWithMethod("POST")[0].body)).toMatchObject({
      configuration: {
        engine_id: "local",
        profile_id: "fine",
        objects: [{ ...origin, x: 14, source: 0 }],
      },
    });
  });
  it("shows effective settings in Preview after a print goal overrides the preset", async () => {
    const status = aSlice();
    status.plan.configuration.settings = {
      ...sliceDefaults,
      layer_height: 0.16,
      wall_loops: 4,
      sparse_infill_density: 25,
      enable_support: true,
      support_type: "tree(auto)",
    };
    open({}, status);
    await screen.findByText("240 layers");
    const recipe = screen.getByText("0.16 mm · 4 walls · 25% infill · Tree (auto)");
    expect(recipe).toBeVisible();
    expect(recipe).toHaveAttribute("title", status.plan.profile.process);
  });

  it("displays the price inputs captured during slicing", async () => {
    const user = userEvent.setup();
    const old = aSlice();
    old.plan.target = {
      printer_name: "Archive printer",
      printer_profile_id: 11,
      expenses: null,
      feed: { ...sliceCatalog.printers[0].feeds[0], spool_name: "Archive spool" },
      filament: null,
    };
    old.plan.configuration.printer_id = 14;
    old.plan.configuration.feed_id = "external:1";
    open({}, old);
    await user.click(await screen.findByRole("tab", { name: "Cost breakdown" }));
    const breakdown = within(screen.getByRole("tabpanel", { name: "Cost breakdown" }));
    expect(breakdown.getByText("Archive printer")).toBeVisible();
    expect(breakdown.getByText("Archive spool")).toBeVisible();
    await user.click(button("Prepare"));
    expect(button("Slice plate")).toBeDisabled();
  });
  it("withholds stale output after editing", async () => {
    const user = userEvent.setup();
    open({}, aSlice());
    await screen.findByText("240 layers");
    await user.click(button("Prepare"));
    await user.selectOptions(screen.getByLabelText("Process"), "fine");
    expect(button("Preview")).toBeDisabled();
    expect(button("Prepare")).toHaveAttribute("aria-pressed", "true");
    expect(screen.queryByRole("button", { name: "Save revision" })).not.toBeInTheDocument();
    expect(screen.getByLabelText("Layer height")).toHaveValue("0.16");
  });
  it("keeps a rejected save editable", async () => {
    const user = userEvent.setup();
    open(
      { "POST /api/v1/slicing/requests/slice1/save": json({ detail: "slicing_stale" }, 409) },
      aSlice(),
    );
    await user.type(await screen.findByLabelText("Revision name"), "Fine");
    await user.click(button("Save revision"));
    expect(await screen.findByText(/source or configuration changed/)).toBeVisible();
    expect(screen.getByLabelText("Revision name")).toHaveValue("Fine");
  });
  it("exports a saved slice by its verified request identity", async () => {
    const user = userEvent.setup();
    const saved = aSlice({ revision_file_id: 123, stage: "saved" });
    const view = open({}, saved);
    const download = await screen.findByRole("button", { name: "Export G-code" });
    await user.click(download);
    expect(view.requestsWithMethod("GET").at(-1)?.url).toBe(root + "/requests/slice1/gcode");
    expect(view.requestsWithMethod("GET").map((request) => request.url)).not.toContain(
      "/api/v1/files/123/download",
    );
  });
  it("saves after explicit operator confirmation", async () => {
    const user = userEvent.setup();
    const saved = aSlice({ revision_file_id: 123, stage: "saved" });
    const view = open({ "POST /api/v1/slicing/requests/slice1/save": json(saved) }, aSlice());
    await user.type(await screen.findByLabelText("Revision name"), "Trial");
    expect(view.requestsWithMethod("POST")).toHaveLength(0);
    view.route({ "GET /api/v1/slicing/requests/slice1": json(saved) });
    await user.click(button("Save revision"));
    expect(await screen.findByText("Revision saved")).toBeVisible();
    expect(view.requestsWithMethod("POST").map(({ url, body }) => ({ url, body }))).toEqual([
      { url: root + "/requests/slice1/save", body: JSON.stringify({ revision_label: "Trial" }) },
    ]);
    expect(screen.queryByRole("button", { name: "Save revision" })).not.toBeInTheDocument();
  });
  it("disables revision saving on mixed plates", async () => {
    const status = aSlice();
    status.plan.extras = [
      { filename: "fixture.stl", size_bytes: 150, sha256: "c".repeat(64), token: "b".repeat(32) },
    ];
    open({}, status);
    expect(await screen.findByText(/Export this mixed plate/)).toBeVisible();
    expect(button("Export G-code")).toBeEnabled();
    expect(screen.queryByText("Save revision")).not.toBeInTheDocument();
  });
  it("shows earlier versions read-only with no engine", async () => {
    open({ "GET /api/v1/slicing/engines": json(disabled) }, aSlice());
    expect(await screen.findByText(/Slicing is off/)).toBeVisible();
    await userEvent.click(button("Prepare"));
    expect(button("Slice plate")).toBeDisabled();
    expect(button("Add plate")).toBeDisabled();
    expect(button("Plate options")).toBeDisabled();
    expect(screen.getByLabelText("Process")).toBeDisabled();
    expect(button("Preview")).toBeEnabled();
  });
  it("distinguishes earlier slices by settings in history", async () => {
    const user = userEvent.setup();
    const saved = aSlice();
    open({
      "GET /api/v1/slicing/requests?": json({
        items: [{ ...saved, settings: { ...sliceDefaults, wall_loops: 4 }, material: "PLA" }],
        next_cursor: null,
      }),
    });
    await user.click(await screen.findByRole("button", { name: "Slice history" }));
    const history = within(screen.getByRole("dialog"));
    expect(await history.findByText(/0.20 mm · 4 walls · 15% infill/)).toBeVisible();
    expect(history.getByText("$1.12")).toBeVisible();
    expect(history.getByText(/38g/)).toBeVisible();
  });

  it("compares earlier results", async () => {
    const user = userEvent.setup();
    const left = aSlice({ id: "old" });
    left.plan.configuration.settings = {
      ...sliceDefaults,
      wall_loops: 4,
      enable_support: true,
      layer_height: 0.16,
      support_type: "normal(auto)",
      outer_wall_speed: 120,
      sparse_infill_density: 25,
    };
    const right = aSlice();
    const view = open(
      {
        "GET /api/v1/slicing/requests?": json({
          items: [
            { ...right, settings: right.plan.configuration.settings, material: "PLA" },
            { ...left, settings: left.plan.configuration.settings, material: "PLA" },
          ],
          next_cursor: null,
        }),
        "GET /api/v1/slicing/compare": json({
          left,
          right,
          changed_settings: [
            "wall_loops",
            "enable_support",
            "layer_height",
            "support_type",
            "outer_wall_speed",
            "sparse_infill_density",
          ],
          source_changed: false,
          profile_changed: false,
          placement_changed: true,
          seconds_delta: -30,
          grams_delta: -1,
          cost_delta: null,
        }),
      },
      right,
    );
    await user.click(await screen.findByRole("button", { name: "Slice history" }));
    await user.click(await screen.findByRole("button", { name: "Compare slices" }));
    const modal = within(screen.getByRole("dialog"));
    expect(await modal.findByText("The plate layout changed.")).toBeVisible();
    expect(modal.getByText("Wall loops")).toBeVisible();
    expect(modal.getByText("-30 s")).toBeVisible();
    expect(modal.getByText("0.16 mm")).toBeVisible();
    expect(modal.getByText("120 mm/s")).toBeVisible();
    expect(modal.getByText("Normal (auto)")).toBeVisible();
    expect(modal.getByText("Off")).toBeVisible();
    expect(modal.getByText("-10 pp")).toBeVisible();
    expect(modal.getByText(/same currency/)).toBeVisible();
    expect(modal.getByRole("heading", { name: "Compare slices" })).toBeVisible();
    expect(modal.queryByText("OrcaSlicer 2.5.3")).not.toBeInTheDocument();
    await user.click(modal.getByRole("button", { name: "Slicing profile" }));
    expect(modal.getAllByText("OrcaSlicer 2.5.3")).toHaveLength(2);
    expect(view.requestsWithMethod("GET").at(-1)?.url).toBe(
      root + "/compare?left=old&right=slice1",
    );
  });
  it("groups saved printers with installed profiles in one control", async () => {
    const [printer] = sliceCatalog.printers;
    open({
      "GET /api/v1/slicing/profiles": json({
        ...sliceCatalog,
        printers: [printer, { ...printer, id: 8, name: "Old machine", profile_ids: ["gone"] }],
      }),
    });
    const picker = within(await screen.findByRole("combobox", { name: "Printer" }));
    const saved = within(picker.getByRole("group", { name: "Saved printers" }));
    const installed = within(picker.getByRole("group", { name: "Printer profiles" }));
    expect(saved.getAllByRole("option")).toHaveLength(1);
    expect(saved.getByRole("option", { name: printer.name })).toBeInTheDocument();
    expect(installed.getAllByRole("option")).toHaveLength(1);
    expect(installed.getByRole("option", { name: sliceProfile.machine_model })).toBeInTheDocument();
    expect(screen.queryByLabelText("My printer")).not.toBeInTheDocument();
    expect(screen.getByText("Process")).toBeVisible();
  });
  it("matches a saved printer across models", async () => {
    const user = userEvent.setup();
    const [printer] = sliceCatalog.printers;
    const wide = {
      ...sliceProfile,
      id: "wide-m1",
      machine_model: "Muon3D M1",
      machine: "Muon3D M1 0.6 nozzle",
      nozzle_mm: 0.6,
      initial_layer_height_mm: 0.3,
      process: "0.24 mm Standard",
      filament: "Generic PLA",
    };
    const station = { ...printer, model: "M1", profile_ids: [wide.id] };
    const view = open({
      "GET /api/v1/slicing/profiles": json({
        ...sliceCatalog,
        profiles: [...sliceCatalog.profiles, wide, { ...wide, id: "small", nozzle_mm: 0.4 }],
        printers: [station],
      }),
    });
    await user.selectOptions(await screen.findByLabelText("Printer"), station.name);
    expect(screen.getByLabelText("Nozzle")).toHaveValue("0.6");
    expect(within(screen.getByLabelText("Nozzle")).getAllByRole("option")).toHaveLength(1);
    expect(screen.getByLabelText("Filament")).toHaveValue(wide.filament);
    expect(screen.getByLabelText("Process")).toHaveValue(wide.id);
    expect(view.requestsWithMethod("POST")).toHaveLength(0);
    await user.click(button("Validate"));
    await screen.findByText("Configuration validated");
    expect(JSON.parse(view.requestsWithMethod("POST")[0].body)).toMatchObject({
      configuration: { printer_id: station.id, profile_id: wide.id, feed_id: null },
    });
  });
  it("retains edits on a matching printer preset", async () => {
    const user = userEvent.setup();
    const [printer] = sliceCatalog.printers;
    open({
      "GET /api/v1/slicing/profiles": json({
        ...sliceCatalog,
        printers: [{ ...printer, profile_ids: [sliceProfile.id, "fine"] }],
      }),
    });
    await user.selectOptions(await screen.findByLabelText("Process"), "fine");
    await user.selectOptions(screen.getByLabelText("Layer height"), "0.12");
    await user.selectOptions(screen.getByLabelText("Printer"), printer.name);
    expect(screen.getByLabelText("Process")).toHaveValue("fine");
    expect(screen.getByLabelText("Layer height")).toHaveValue("0.12");
  });
  it("returns to a generic printer profile without sending a command", async () => {
    const user = userEvent.setup();
    const view = open();
    const picker = await screen.findByLabelText("Printer");
    await user.selectOptions(picker, "printer:7");
    await user.selectOptions(screen.getByLabelText("Loaded spool"), "external:1");
    await user.selectOptions(picker, sliceProfile.machine_model);
    expect(screen.queryByLabelText("Loaded spool")).not.toBeInTheDocument();
    expect(view.requestsWithMethod("POST")).toHaveLength(0);
    await user.click(button("Validate"));
    await screen.findByText("Configuration validated");
    expect(JSON.parse(view.requestsWithMethod("POST")[0].body)).toMatchObject({
      configuration: { printer_id: null, feed_id: null, profile_id: sliceProfile.id },
    });
  });
  it("clears a loaded slot when changing printers", async () => {
    const user = userEvent.setup();
    const [printer] = sliceCatalog.printers;
    open({
      "GET /api/v1/slicing/profiles": json({
        ...sliceCatalog,
        printers: [printer, { ...printer, id: 8, name: "Station 8" }],
      }),
    });
    const picker = await screen.findByLabelText("Printer");
    await user.selectOptions(picker, "printer:7");
    await user.selectOptions(screen.getByLabelText("Loaded spool"), "external:1");
    await user.selectOptions(picker, "printer:8");
    expect(screen.getByLabelText("Loaded spool")).toHaveValue("");
  });
  it("clears incompatible pricing when switching printer material", async () => {
    const user = userEvent.setup();
    const [printer] = sliceCatalog.printers;
    const petg = { ...sliceProfile, id: "petg", material: "PETG", filament: "Generic PETG" };
    const view = open({
      "GET /api/v1/slicing/profiles": json({
        ...sliceCatalog,
        profiles: [...sliceCatalog.profiles, petg],
        printers: [{ ...printer, profile_ids: [petg.id] }],
      }),
    });
    await user.selectOptions(await screen.findByLabelText("Material cost"), "12");
    await user.selectOptions(screen.getByLabelText("Printer"), "printer:7");
    await user.click(button("Validate"));
    await screen.findByText("Configuration validated");
    expect(JSON.parse(view.requestsWithMethod("POST")[0].body)).toMatchObject({
      configuration: { printer_id: 7, profile_id: petg.id, filament_profile_id: null },
    });
  });
  it("selects only matching printer material options", async () => {
    const user = userEvent.setup();
    const view = open();
    await user.selectOptions(await screen.findByLabelText("Printer"), "printer:7");
    expect(screen.queryByText(/Green|Red/)).not.toBeInTheDocument();
    await user.selectOptions(screen.getByLabelText("Loaded spool"), "external:1");
    expect(screen.queryByLabelText("Material cost")).not.toBeInTheDocument();
    await user.click(button("Validate"));
    await screen.findByText("Configuration validated");
    expect(JSON.parse(view.requestsWithMethod("POST")[0].body)).toMatchObject({
      configuration: {
        printer_id: 7,
        feed_id: "external:1",
        spool_id: 4,
        filament_profile_id: null,
        profile_id: sliceProfile.id,
      },
    });
  });

  it("refreshes available spools after a rejected selection", async () => {
    const user = userEvent.setup();
    const view = open({
      "POST /api/v1/slicing/validate": json({ detail: "slicing_spool_changed" }, 409),
    });
    await user.selectOptions(await screen.findByLabelText("Printer"), "printer:7");
    await user.selectOptions(screen.getByLabelText("Loaded spool"), "external:1");
    await user.click(button("Slice plate"));
    await screen.findByText("The loaded spool changed. Select the spool again.");
    await waitFor(() => {
      expect(
        view.requestsWithMethod("GET").filter((r) => r.url.startsWith(root + "/profiles")),
      ).toHaveLength(2);
    });
    expect(view.requestsWithMethod("POST")).toHaveLength(1);
  });

  it("requires reassignment for a replacement spool in the same slot", async () => {
    const user = userEvent.setup();
    const previous = aSlice();
    previous.plan.target = {
      printer_name: "Station 7",
      printer_profile_id: null,
      expenses: null,
      feed: { ...sliceCatalog.printers[0].feeds[0], spool_id: 211 },
      filament: null,
    };
    previous.plan.configuration.printer_id = 7;
    previous.plan.configuration.feed_id = "external:1";
    open({}, previous);
    await screen.findByText("240 layers");
    await user.click(button("Prepare"));
    expect(button("Slice plate")).toBeDisabled();
    const inspector = within(screen.getByRole("complementary", { name: "Print settings" }));
    expect(inspector.getByText(/spool is no longer available/)).toBeVisible();
    await user.selectOptions(screen.getByLabelText("Loaded spool"), "");
    await user.selectOptions(screen.getByLabelText("Loaded spool"), "external:1");
    expect(button("Slice plate")).toBeEnabled();
  });
  it("keeps inventory available without a compatible feed", async () => {
    const user = userEvent.setup();
    const [printer] = sliceCatalog.printers;
    const view = open({
      "GET /api/v1/slicing/profiles": json({
        ...sliceCatalog,
        printers: [{ ...printer, feeds: printer.feeds.slice(1) }],
      }),
    });
    await user.selectOptions(await screen.findByLabelText("Printer"), "printer:7");
    expect(screen.getByText("No current PLA feed is available.")).toBeVisible();
    await user.selectOptions(screen.getByLabelText("Material cost"), "12");
    await user.click(button("Validate"));
    await screen.findByText("Configuration validated");
    expect(JSON.parse(view.requestsWithMethod("POST")[0].body)).toMatchObject({
      configuration: { printer_id: 7, feed_id: null, filament_profile_id: 12 },
    });
  });
  it("displays the first layer for the selected nozzle", async () => {
    const user = userEvent.setup();
    const larger = { ...sliceProfile, id: "wide", nozzle_mm: 0.6, initial_layer_height_mm: 0.3 };
    open({
      "GET /api/v1/slicing/profiles": json({ ...sliceCatalog, profiles: [sliceProfile, larger] }),
    });
    await user.selectOptions(await screen.findByLabelText("Nozzle"), "0.6");
    expect(screen.getByText("First layer fixed at 0.30 mm.")).toBeVisible();
    expect(screen.getByLabelText("Process")).toHaveValue("wide");
  });
  it("blocks a rejected pose until correction", async () => {
    const user = userEvent.setup();
    const view = open();
    await user.click(await screen.findByRole("button", { name: "Scale" }));
    const scale = input("Scale");
    await user.clear(scale);
    await user.type(scale, "0");
    await user.tab();
    expect(screen.getByText(/Scale must be positive/)).toBeVisible();
    expect(button("Slice plate")).toBeDisabled();
    await user.click(button("Reset object"));
    expect(button("Slice plate")).toBeEnabled();
    expect(view.requestsWithMethod("POST")).toHaveLength(0);
  });
  it("edits each process tab", async () => {
    const user = userEvent.setup();
    const view = open();
    await user.selectOptions(await screen.findByLabelText("Layer height"), "0.16");
    await advancedStrength(user);
    fireEvent.change(input("Wall loops"), { target: { value: "5" } });
    await user.click(tab("Speed"));
    fireEvent.change(input("Outer wall"), { target: { value: "120" } });
    await user.click(tab("Support"));
    await user.click(screen.getByLabelText("Enable support"));
    await user.click(tab("Other"));
    fireEvent.change(input("Brim width"), { target: { value: "3.5" } });
    expect(tab("Quality (1)")).toBeVisible();
    expect(tab("Strength (1)")).toBeVisible();
    expect(tab("Speed (1)")).toBeVisible();
    expect(tab("Support (1)")).toBeVisible();
    expect(tab("Other (1)")).toBeVisible();
    await user.click(button("Validate"));
    await screen.findByText("Configuration validated");
    expect(JSON.parse(view.requestsWithMethod("POST")[0].body)).toMatchObject({
      configuration: {
        settings: {
          ...sliceDefaults,
          layer_height: 0.16,
          wall_loops: 5,
          outer_wall_speed: 120,
          enable_support: true,
          brim_width: 3.5,
        },
      },
    });
  });
  it("restores one setting independently", async () => {
    const user = userEvent.setup();
    open();
    await advancedStrength(user);
    fireEvent.change(input("Wall loops"), { target: { value: "5" } });
    fireEvent.change(input("Top shell layers"), { target: { value: "7" } });
    await user.click(button("Reset Wall loops"));
    expect(input("Wall loops")).toHaveValue(2);
    expect(input("Top shell layers")).toHaveValue(7);
    expect(tab("Strength (1)")).toBeVisible();
  });
  it("rejects unsupported process values", async () => {
    const user = userEvent.setup();
    open();
    await advancedStrength(user);
    fireEvent.change(input("Wall loops"), { target: { value: "15" } });
    expect(button("Slice plate")).toBeDisabled();
    expect(button("Validate")).toBeDisabled();
    expect(input("Wall loops")).toBeInvalid();
    expect(button("Add plate")).toBeDisabled();
    await user.click(tab("Quality"));
    expect(screen.getByText("Check the setting for Wall loops.")).toBeVisible();
  });
  it("keeps all dimensions proportional when entering a rotated part's height", async () => {
    const view = open();
    fireEvent.click(await screen.findByRole("button", { name: "Rotate" }));
    fireEvent.click(button("Rotate X by 90°"));
    expect(input("X rotation in degrees")).toHaveValue(90);
    fireEvent.click(button("Scale"));
    const height = input("Z size in mm");
    expect(height).toHaveValue(25);
    fireEvent.change(height, { target: { value: "37.5" } });
    fireEvent.blur(height);
    expect(input("Scale")).toHaveValue(150);
    expect(input("X size in mm")).toHaveValue(45);
    expect(input("Y size in mm")).toHaveValue(12);
    fireEvent.click(button("Validate"));
    await screen.findByText("Configuration validated");
    expect(JSON.parse(view.requestsWithMethod("POST")[0].body).configuration.objects).toEqual([
      { ...origin, source: 0, rx: 90, scale: 150 },
    ]);
    fireEvent.click(button("Undo"));
    expect(input("Z size in mm")).toHaveValue(25);
    fireEvent.click(button("Undo"));
    expect(input("Z size in mm")).toHaveValue(8);
  });
  it("discards a cancelled dimension edit before changing tools", async () => {
    open();
    fireEvent.click(await screen.findByRole("button", { name: "Scale" }));
    const width = input("X size in mm");
    fireEvent.change(width, { target: { value: "42" } });
    fireEvent.keyDown(width, { key: "Escape" });
    fireEvent.blur(width);
    expect(width).toHaveValue(30);
    expect(button("Undo")).toBeDisabled();
    fireEvent.change(width, { target: { value: "0" } });
    fireEvent.blur(width);
    expect(input("Scale")).toHaveValue(100);
    expect(button("Slice plate")).toBeDisabled();
    fireEvent.change(width, { target: { value: "12" } });
    fireEvent.blur(width);
    expect(input("Scale")).toHaveValue(40);
    expect(button("Slice plate")).toBeEnabled();
  });
  it("preserves the active editing control's shortcuts", async () => {
    const user = userEvent.setup();
    open();
    await screen.findByText("Ready to slice");
    await user.keyboard("m");
    expect(button("Move")).toHaveAttribute("aria-pressed", "true");
    await user.keyboard("{ArrowRight}");
    expect(input("X position in mm")).toHaveValue(10);
    await user.click(input("X position in mm"));
    await user.keyboard("r{ArrowRight}");
    expect(button("Rotate")).toHaveAttribute("aria-pressed", "false");
    expect(input("X position in mm")).toHaveValue(10);
  });

  it("slices the focused transform without reloading the browser", async () => {
    const user = userEvent.setup();
    const view = open();
    await user.click(await screen.findByRole("button", { name: "Move" }));
    const x = input("X position in mm");
    await user.clear(x);
    await user.type(x, "12");
    expect(fireEvent.keyDown(x, { key: "r", ctrlKey: true })).toBe(false);
    await screen.findByText("Queued for slicing");
    const [validate] = view.requestsWithMethod("POST");
    expect(JSON.parse(validate.body).configuration.objects[0].x).toBe(12);
  });

  it("activates the download shortcut in preview", async () => {
    const view = open({}, aSlice());
    await screen.findByLabelText("Revision name");
    const path = root + "/requests/slice1/gcode";
    const downloads = () => view.requestsWithMethod("GET").filter((r) => r.url === path);
    await waitFor(() => expect(downloads().length).toBeGreaterThan(0));
    const before = downloads().length;
    expect(fireEvent.keyDown(document.body, { key: "g", ctrlKey: true })).toBe(false);
    await waitFor(() => expect(downloads()).toHaveLength(before + 1));
  });

  it("reuses validation for an unchanged plate", async () => {
    const user = userEvent.setup();
    const view = open();
    await user.click(await screen.findByRole("button", { name: "Validate" }));
    await screen.findByText("Configuration validated");
    await user.click(button("Slice plate"));
    await screen.findByText("Queued for slicing");
    expect(view.requestsWithMethod("POST").map((item) => item.url)).toEqual([
      root + "/validate",
      root + "/requests",
    ]);
  });
  it("revalidates an edited plate", async () => {
    const user = userEvent.setup();
    const view = open();
    await user.click(await screen.findByRole("button", { name: "Validate" }));
    await screen.findByText("Configuration validated");
    await user.selectOptions(screen.getByLabelText("Process"), "fine");
    await user.click(button("Slice plate"));
    await screen.findByText("Queued for slicing");
    expect(view.requestsWithMethod("POST").map((item) => item.url)).toEqual([
      root + "/validate",
      root + "/validate",
      root + "/requests",
    ]);
  });
  it("refuses expired validation", async () => {
    const user = userEvent.setup();
    const view = open();
    await user.click(await screen.findByRole("button", { name: "Validate" }));
    await screen.findByText("Configuration validated");
    const now = Date.now();
    const clock = vi.spyOn(Date, "now").mockReturnValue(now + 240001);
    await user.click(button("Slice plate"));
    clock.mockRestore();
    expect(await screen.findByText(/Validate the plate again/)).toBeVisible();
    expect(view.requestsWithMethod("POST").map((item) => item.url)).toEqual([root + "/validate"]);
  });
  it("validates again after the server rejects a ticket", async () => {
    const user = userEvent.setup();
    const view = open({
      "POST /api/v1/slicing/requests": json({ detail: "slicing_stale" }, 409),
    });
    await user.click(await screen.findByRole("button", { name: "Slice plate" }));
    await screen.findByText(/The source or configuration changed/);
    view.route({ "POST /api/v1/slicing/requests": json(queued, 202) });
    await user.click(button("Slice plate"));
    await screen.findByText("Queued for slicing");
    expect(view.requestsWithMethod("POST").map((item) => item.url)).toEqual([
      root + "/validate",
      root + "/requests",
      root + "/validate",
      root + "/requests",
    ]);
  });
  it("stages a mixed replay against the correct model", async () => {
    const user = userEvent.setup();
    const uploaded = new File(["local STL"], "Guide.stl");
    const geometry = atPose(
      { name: uploaded.name, positions: bracketSoup(), file: uploaded },
      { ...origin, x: 64 },
    );
    const receipt = {
      token: "7".repeat(32),
      filename: uploaded.name,
      size_bytes: uploaded.size,
      sha256: "8".repeat(64),
    };
    const bodies: (BodyInit | null | undefined)[] = [];
    const view = renderApp(<SlicingWorkspace model={sliceModel} />, {
      at: "/models/1?slice=1&artifact=9",
      routes: {
        "GET /api/v1/slicing/engines": json({ enabled: true, engines: [sliceEngine] }),
        "GET /api/v1/slicing/profiles": json(sliceCatalog),
        "GET /api/v1/slicing/requests/slice1": json(queued),
        "POST /api/v1/slicing/sources": (_url, init) => {
          bodies.push(init?.body);
          return json(receipt);
        },
        "POST /api/v1/slicing/validate": json({ plan: queued.plan, validation_token: "ticket" }),
        "POST /api/v1/slicing/requests": json(queued, 202),
      },
      seed: [
        [
          ["slicing", "plate", sliceFile.id, sliceFile.sha256, null],
          [{ number: 1, items: [initial, geometry] }],
        ],
      ],
    });
    await user.click(await screen.findByRole("button", { name: "Validate" }));
    await screen.findByText("Configuration validated");
    await user.click(button("Slice plate"));
    await screen.findByText("Queued for slicing");
    expect(bodies).toHaveLength(1);
    const form = bodies.find((body) => body instanceof FormData);
    expect(form?.get("model_id")).toBe("1");
    expect(form?.get("file")).toBe(uploaded);
    expect(JSON.parse(view.requestsWithMethod("POST")[2].body)).toMatchObject({
      input: {
        extras: [receipt],
        configuration: { objects: [{ source: 0 }, { source: 1, x: 64 }] },
      },
    });
  });
  it("announces in-flight cancellation", async () => {
    const user = userEvent.setup();
    const deferred = Promise.withResolvers<Response>();
    open({ "POST /api/v1/slicing/requests/slice1/cancel": () => deferred.promise }, queued);
    await user.click(await screen.findByRole("button", { name: "Cancel" }));
    expect(button("Cancelling…")).toBeDisabled();
    await act(async () => {
      deferred.resolve(json({ ...queued, stage: "cancelled" }));
      await deferred.promise;
    });
    expect(await screen.findByText("Slice cancelled")).toBeVisible();
  });

  it("scopes captured settings to the current model", async () => {
    const user = userEvent.setup();
    const previous = aRevision({ id: 42, design_version_id: 52, revision_label: "Smooth" });
    const view = renderApp(
      <SlicingWorkspace model={{ ...sliceModel, files: [sliceFile, previous] }} />,
      {
        at: "/models/1?slice=1&artifact=9",
        seed: [
          [
            ["slicing", "plate", sliceFile.id, sliceFile.sha256, null],
            [{ number: 1, items: [initial] }],
          ],
        ],
        routes: {
          "GET /api/v1/slicing/engines": json({ enabled: true, engines: [sliceEngine] }),
          "GET /api/v1/slicing/profiles": json(sliceCatalog),
          "GET /api/v1/slicer-profiles?model_id=1&limit=50": json({
            items: [
              {
                model_id: 1,
                file_id: 42,
                settings: {
                  printer: { printer_settings_id: sliceProfile.machine, nozzle_diameter: "0.4" },
                  filament: { filament_settings_id: sliceProfile.filament },
                  process: {
                    print_settings_id: sliceProfile.process,
                    layer_height: "0.16",
                    sparse_infill_density: "25%",
                    wall_loops: "5",
                    enable_support: "0",
                  },
                },
              },
            ],
            next_before_id: null,
          }),
        },
      },
    );
    await user.click(await screen.findByRole("button", { name: "From a revision" }));
    await user.click(await screen.findByRole("button", { name: "Use settings" }));
    expect(await screen.findByText("Settings from Smooth")).toBeVisible();
    expect(screen.getByLabelText("Layer height")).toHaveValue("0.16");
    expect(view.requestsWithMethod("POST")).toHaveLength(0);
  });
  it("surfaces a provider refusal before submission", async () => {
    const user = userEvent.setup();
    const view = open({
      "POST /api/v1/slicing/validate": json({ detail: "slicing_unavailable" }, 503),
    });
    await user.click(await screen.findByRole("button", { name: "Slice plate" }));
    expect(await screen.findByText(/Check that a slicing engine is installed/)).toBeVisible();
    expect(view.requestsWithMethod("POST").map((item) => item.url)).toEqual([root + "/validate"]);
  });
  it("explains why an attributed STL cannot be sliced", async () => {
    const user = userEvent.setup();
    const view = open({
      "POST /api/v1/slicing/validate": json({ detail: "slicing_unsupported_color" }, 422),
    });
    await user.click(await screen.findByRole("button", { name: "Slice plate" }));
    expect(await screen.findByText(/Export a plain STL to continue/)).toBeVisible();
    expect(view.requestsWithMethod("POST").map((item) => item.url)).toEqual([root + "/validate"]);
  });
  it("preserves compatible pricing across process changes", async () => {
    const user = userEvent.setup();
    open();
    await user.selectOptions(await screen.findByLabelText("Material cost"), "12");
    await user.selectOptions(screen.getByLabelText("Process"), "fine");
    expect(screen.getByLabelText("Material cost")).toHaveValue("12");
  });
  it("reopens a prior slice from history", async () => {
    const user = userEvent.setup();
    const history = aSlice();
    const view = open({
      "GET /api/v1/slicing/requests?": json({
        items: [{ ...history, settings: sliceDefaults, material: "PLA" }],
        next_cursor: null,
      }),
      "GET /api/v1/slicing/requests/slice1": json(history),
    });
    view.client.setQueryData(
      ["slicing", "plate", sliceFile.id, sliceFile.sha256, history.id],
      [{ number: 1, items: [initial] }],
    );
    await user.click(await screen.findByRole("button", { name: "Slice history" }));
    await user.click(await screen.findByRole("button", { name: "Open" }));
    expect(await screen.findByText("240 layers")).toBeVisible();
    expect(
      view.requestsWithMethod("GET").filter((item) => item.url === root + "/engines"),
    ).toHaveLength(1);
  });
});

async function reslice(at: string) {
  const user = userEvent.setup();
  const earlier = aSlice();
  const current = aSlice({ id: "slice2" });
  current.result!.layers = 351;
  current.plan.configuration.settings = { ...sliceDefaults, wall_loops: 4 };
  const view = open(
    {
      "GET /api/v1/slicing/requests?": json({
        items: [{ ...earlier, settings: sliceDefaults, material: "PLA" }],
        next_cursor: null,
      }),
      "GET /api/v1/slicing/requests/slice2/gcode": json({ detail: "slicing_expired" }, 410),
      "GET /api/v1/slicing/requests/slice2": json(current),
      "POST /api/v1/slicing/requests": json({ ...current, stage: "queued", result: null }, 202),
    },
    earlier,
    at,
  );
  await screen.findByText("240 layers");
  await user.click(button("Prepare"));
  await advancedStrength(user);
  fireEvent.change(input("Wall loops"), { target: { value: "4" } });
  await user.click(button("Slice plate"));
  await waitFor(() =>
    expect(screen.getByLabelText("Slice address")).toHaveTextContent("sliceId=slice2"),
  );
  expect(screen.getByLabelText("Slice address")).toHaveTextContent("artifact=9");
  expect(await screen.findByText("351 layers")).toBeVisible();
  expect(screen.queryByText("240 layers")).not.toBeInTheDocument();
  return { user, view, current };
}

describe("Resliced request identity", () => {
  it.each([
    { kind: "direct request", at: "/models/1?slice=1&sliceId=slice1" },
    { kind: "explicit Artifact", at: "/models/1?slice=1&artifact=9&sliceId=slice1" },
  ])("saves only the resliced request from a $kind link", async ({ at }) => {
    const { user, view, current } = await reslice(at);
    await user.click(button("Prepare"));
    expect(input("Wall loops")).toHaveValue(4);
    await user.click(button("Preview"));
    const saved = { ...current, revision_file_id: 123, stage: "saved" };
    view.route({
      "GET /api/v1/slicing/requests/slice2": json(saved),
      "POST /api/v1/slicing/requests/slice2/save": json(saved),
    });
    await user.type(screen.getByLabelText("Revision name"), "Second pass");
    await user.click(button("Save revision"));
    await screen.findByText("Revision saved");
    expect(view.requestsWithMethod("POST").map(({ url }) => url)).toEqual([
      root + "/validate",
      root + "/requests",
      root + "/requests/slice2/save",
    ]);
  });
  it("reopens the original result from history after reslicing", async () => {
    const { user } = await reslice("/models/1?slice=1&artifact=9&sliceId=slice1");
    await user.click(button("Slice history"));
    await user.click(await screen.findByRole("button", { name: "Open" }));
    await waitFor(() =>
      expect(screen.getByLabelText("Slice address")).toHaveTextContent("sliceId=slice1"),
    );
    expect(await screen.findByText("240 layers")).toBeVisible();
    expect(screen.queryByText("351 layers")).not.toBeInTheDocument();
  });
  it("refuses a status response identifying a different request", async () => {
    const view = open(
      { "GET /api/v1/slicing/requests/slice1": json(aSlice({ id: "slice2" })) },
      aSlice(),
    );
    expect(await screen.findByText("Couldn’t open this slice")).toBeVisible();
    expect(view.requestsWithMethod("GET").map(({ url }) => url)).toEqual([
      root + "/requests/slice1",
    ]);
    expect(screen.queryByRole("button", { name: "Save revision" })).not.toBeInTheDocument();
  });
});

describe("Changing slicing profiles", () => {
  const printer = { ...sliceCatalog.printers[0], profile_ids: [sliceProfile.id, "fine"] };
  const catalog = { ...sliceCatalog, printers: [printer] };
  async function assigned() {
    const user = userEvent.setup();
    const view = open({ "GET /api/v1/slicing/profiles": json(catalog) });
    await user.selectOptions(await screen.findByLabelText("Printer"), "printer:7");
    await user.selectOptions(screen.getByLabelText("Loaded spool"), "external:1");
    return { user, view };
  }
  it("keeps a replacement spool unconfirmed through a process change", async () => {
    const { user, view } = await assigned();
    const replacement = { ...printer.feeds[0], spool_id: 92, spool_name: "New blue" };
    view.route({
      "POST /api/v1/slicing/validate": json({ detail: "slicing_spool_changed" }, 409),
      "GET /api/v1/slicing/profiles": json({
        ...catalog,
        printers: [{ ...printer, feeds: [replacement] }],
      }),
    });
    await user.click(button("Validate"));
    await screen.findByText(/spool is no longer available/);
    expect(button("Slice plate")).toBeDisabled();
    await user.selectOptions(screen.getByLabelText("Process"), "fine");
    expect(button("Slice plate")).toBeDisabled();
    expect(button("Validate")).toBeDisabled();
    const loaded = screen.getByLabelText("Loaded spool");
    expect(loaded).not.toHaveValue("external:1");
    await user.keyboard("{Control>}r{/Control}");
    expect(view.requestsWithMethod("POST")).toHaveLength(1);
    await user.selectOptions(loaded, "external:1");
    expect(button("Slice plate")).toBeEnabled();
    view.route({
      "POST /api/v1/slicing/validate": json({ plan: queued.plan, validation_token: "updated" }),
    });
    await user.click(button("Validate"));
    await screen.findByText("Configuration validated");
    expect(JSON.parse(view.requestsWithMethod("POST")[1].body).configuration).toMatchObject({
      printer_id: 7,
      feed_id: "external:1",
      spool_id: 92,
      profile_id: "fine",
    });
  });
  it("keeps an absent feed unconfirmed across a compatible process switch", async () => {
    const { user, view } = await assigned();
    view.route({
      "GET /api/v1/slicing/profiles": json({ ...catalog, printers: [{ ...printer, feeds: [] }] }),
    });
    await act(async () => {
      await view.client.invalidateQueries({ queryKey: ["slicing", "profiles"] });
    });
    await screen.findByText(/spool is no longer available/);
    await user.selectOptions(screen.getByLabelText("Process"), "fine");
    expect(button("Slice plate")).toBeDisabled();
    await user.click(button("No printer selected"));
    expect(button("Slice plate")).toBeEnabled();
    expect(view.requestsWithMethod("POST")).toHaveLength(0);
  });
  it("retains a current spool across compatible process changes", async () => {
    const { user, view } = await assigned();
    await user.selectOptions(screen.getByLabelText("Process"), "fine");
    expect(screen.getByLabelText("Loaded spool")).toHaveValue("external:1");
    await user.click(button("Validate"));
    await screen.findByText("Configuration validated");
    expect(JSON.parse(view.requestsWithMethod("POST")[0].body).configuration).toMatchObject({
      printer_id: 7,
      feed_id: "external:1",
      spool_id: 4,
      profile_id: "fine",
    });
  });
  it("preserves sibling overrides when changing the process", async () => {
    const user = userEvent.setup();
    const view = open();
    await advancedStrength(user);
    fireEvent.change(input("Wall loops"), { target: { value: "4" } });
    await user.click(button("Add plate"));
    await user.selectOptions(screen.getByLabelText("Process"), "fine");
    await user.click(button("Validate"));
    await screen.findByText("Configuration validated");
    expect(JSON.parse(view.requestsWithMethod("POST")[0].body).configuration).toMatchObject({
      plate_number: 2,
      settings: { layer_height: 0.16, wall_loops: 2 },
      other_plates: [{ number: 1, settings: { layer_height: 0.16, wall_loops: 4 } }],
    });
  });
  it("carries independent overrides into another engine's process", async () => {
    const user = userEvent.setup();
    const companion = { ...sliceEngine, id: "local", name: "Desktop" };
    const view = open({
      "GET /api/v1/slicing/engines": json({ enabled: true, engines: [sliceEngine, companion] }),
      "GET /api/v1/slicing/profiles?engine_id=local": json({
        ...sliceCatalog,
        profiles: [sliceCatalog.profiles[1]],
      }),
    });
    await advancedStrength(user);
    fireEvent.change(input("Wall loops"), { target: { value: "5" } });
    await user.click(button("Add plate"));
    await user.selectOptions(screen.getByLabelText("Engine"), "local");
    await waitFor(() => expect(screen.getByLabelText("Process")).toHaveValue("fine"));
    await user.click(button("Validate"));
    await screen.findByText("Configuration validated");
    expect(JSON.parse(view.requestsWithMethod("POST")[0].body).configuration).toMatchObject({
      engine_id: "local",
      plate_number: 2,
      settings: { layer_height: 0.16, wall_loops: 2 },
      other_plates: [{ number: 1, settings: { layer_height: 0.16, wall_loops: 5 } }],
    });
  });
  it("imports a matching revision on the selected plate only", async () => {
    const user = userEvent.setup();
    const revision = aRevision({ id: 42, design_version_id: 52, revision_label: "Smooth" });
    const view = open(
      {
        "GET /api/v1/slicer-profiles?model_id=1&limit=50": json({
          items: [
            {
              model_id: 1,
              file_id: 42,
              settings: {
                printer: { printer_settings_id: sliceProfile.machine, nozzle_diameter: "0.4" },
                filament: { filament_settings_id: sliceProfile.filament },
                process: {
                  print_settings_id: sliceProfile.process,
                  layer_height: "0.16",
                  wall_loops: "5",
                  sparse_infill_density: "25%",
                  enable_support: "0",
                },
              },
            },
          ],
          next_before_id: null,
        }),
      },
      null,
      undefined,
      { ...sliceModel, files: [sliceFile, revision] },
    );
    await advancedStrength(user);
    fireEvent.change(input("Wall loops"), { target: { value: "4" } });
    await user.click(button("Add plate"));
    await user.click(button("From a revision"));
    await user.click(await screen.findByRole("button", { name: "Use settings" }));
    await user.click(button("Validate"));
    await screen.findByText("Configuration validated");
    expect(JSON.parse(view.requestsWithMethod("POST")[0].body).configuration).toMatchObject({
      plate_number: 2,
      settings: { layer_height: 0.16, wall_loops: 5 },
      other_plates: [{ number: 1, settings: { layer_height: 0.2, wall_loops: 4 } }],
    });
  });
});

describe("Support recovery", () => {
  it.each([
    { mode: "tree(auto)", name: "Enable tree supports", choice: "Tree" },
    { mode: "normal(auto)", name: "Enable normal supports", choice: "Normal" },
  ] as const)(
    "applies $mode on request after an overhang refusal",
    async ({ mode, name, choice }) => {
      const user = userEvent.setup();
      const status = aSlice({ stage: "failed", error: "slicing_needs_support", result: null });
      const settings = {
        ...sliceDefaults,
        layer_height: 0.16,
        wall_loops: 4,
        support_type: mode,
      } as const;
      status.plan.configuration.settings = settings;
      const view = open({}, status);
      const fix = await screen.findByRole("button", { name });
      expect(screen.getByText("Reorient overhangs or enable supports.")).toBeVisible();
      await user.click(fix);
      expect(screen.getByRole("radio", { name: choice })).toHaveAttribute("aria-checked", "true");
      expect(screen.queryByText("Reorient overhangs or enable supports.")).not.toBeInTheDocument();
      expect(view.requestsWithMethod("POST")).toHaveLength(0);
      await user.click(button("Validate"));
      await screen.findByText("Configuration validated");
      const checked: SliceInput = JSON.parse(view.requestsWithMethod("POST")[0].body);
      expect(checked.configuration.settings).toEqual({ ...settings, enable_support: true });
    },
  );

  it.each([
    {
      reason: "supports are enabled",
      support: true,
      offline: false,
      error: "slicing_needs_support",
    },
    { reason: "there is no engine", support: false, offline: true, error: "slicing_needs_support" },
    {
      reason: "a different error occurred",
      support: false,
      offline: false,
      error: "slicing_invalid_plate",
    },
  ])("omits support recovery when $reason", async ({ support, offline, error }) => {
    const status = aSlice({ stage: "failed", error, result: null });
    status.plan.configuration.settings = { ...sliceDefaults, enable_support: support };
    open(offline ? { "GET /api/v1/slicing/engines": json(disabled) } : {}, status);
    expect(await screen.findByText("Slicing failed")).toBeVisible();
    expect(screen.queryByRole("button", { name: /Enable .* supports/ })).not.toBeInTheDocument();
  });
});

describe("Simple print settings", () => {
  it("applies a print goal only to the selected plate", async () => {
    const user = userEvent.setup();
    const view = open();
    await user.click(await screen.findByRole("radio", { name: /Fine/ }));
    await user.click(button("Add plate"));
    await user.click(screen.getByRole("radio", { name: /Strong/ }));
    await user.click(button("Slice plate"));
    await screen.findByText("Queued for slicing");
    const [validate, submit] = view.requestsWithMethod("POST");
    const checked: SliceInput = JSON.parse(validate.body);
    expect(checked.configuration).toMatchObject({
      plate_number: 2,
      profile_id: sliceProfile.id,
      settings: { ...sliceDefaults, wall_loops: 4, sparse_infill_density: 25 },
      other_plates: [{ number: 1, settings: { ...sliceDefaults, layer_height: 0.16 } }],
    });
    expect(JSON.parse(submit.body).input).toEqual(checked);
  });
  it("keeps the active nozzle limits across both settings views", async () => {
    const user = userEvent.setup();
    const limited = { ...sliceProfile, layer_heights_mm: [0.2, 0.24] };
    open({ "GET /api/v1/slicing/profiles": json({ ...sliceCatalog, profiles: [limited] }) });
    const height = await screen.findByLabelText("Layer height");
    expect(within(height).getAllByRole("option")).toHaveLength(2);
    expect(screen.queryByRole("radio", { name: /Fine/ })).not.toBeInTheDocument();
    await user.click(screen.getByRole("radio", { name: /Draft/ }));
    expect(height).toHaveValue("0.24");
    await user.click(screen.getByRole("radio", { name: "Advanced" }));
    expect(within(screen.getByLabelText("Layer height")).getAllByRole("option")).toHaveLength(2);
    expect(screen.getByLabelText("Layer height")).toHaveValue("0.24");
  });
  it("preserves detailed edits through quick changes", async () => {
    const user = userEvent.setup();
    const view = open();
    await user.click(await screen.findByRole("radio", { name: "Advanced" }));
    await user.click(tab("Speed"));
    fireEvent.change(input("Outer wall"), { target: { value: "101" } });
    await user.click(screen.getByRole("radio", { name: "Simple" }));
    await user.click(screen.getByRole("radio", { name: /Fine/ }));
    await user.click(screen.getByRole("radio", { name: "Tree" }));
    await user.click(button("Validate"));
    await screen.findByText("Configuration validated");
    const [checked] = view.requestsWithMethod("POST");
    expect(JSON.parse(checked.body).configuration.settings).toEqual({
      ...sliceDefaults,
      outer_wall_speed: 101,
      layer_height: 0.16,
      enable_support: true,
      support_type: "tree(auto)",
    });
    await user.click(screen.getByRole("radio", { name: "Advanced" }));
    expect(input("Outer wall")).toHaveValue(101);
    expect(tab("Speed (1)")).toHaveAttribute("aria-selected", "true");
  });
  it("distinguishes a custom setting from a matching goal", async () => {
    const user = userEvent.setup();
    open();
    const standard = await screen.findByRole("radio", { name: /Standard/ });
    expect(standard).toBeChecked();
    await user.selectOptions(screen.getByLabelText("Layer height"), "0.12");
    expect(standard).not.toBeChecked();
    expect(screen.getByText("Custom")).toBeVisible();
    await user.click(button("Reset Layer height"));
    expect(standard).toBeChecked();
  });
  it("retains the setting detail preference on reopening", async () => {
    const user = userEvent.setup();
    const first = open();
    await user.click(await screen.findByRole("radio", { name: "Advanced" }));
    first.unmount();
    open();
    expect(await screen.findByRole("radio", { name: "Advanced" })).toHaveAttribute(
      "aria-checked",
      "true",
    );
    expect(tab("Quality")).toBeVisible();
  });
  it("turns off supports without losing the previous support type", async () => {
    const user = userEvent.setup();
    const view = open();
    await user.click(await screen.findByRole("radio", { name: "Normal" }));
    await user.click(screen.getByRole("radio", { name: "Off" }));
    await user.click(button("Validate"));
    await screen.findByText("Configuration validated");
    const [checked] = view.requestsWithMethod("POST");
    expect(JSON.parse(checked.body).configuration.settings).toEqual({
      ...sliceDefaults,
      support_type: "normal(auto)",
    });
  });
});
