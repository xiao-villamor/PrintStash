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
import type { LoadedProject } from "../sources";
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
  project?: LoadedProject | null,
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
      seed:
        project === null
          ? []
          : [
              [
                ["slicing", "plate", sliceFile.id, sliceFile.sha256, replay?.id ?? null],
                project ?? [{ number: 1, items: [initial] }],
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

const importedModel = {
  ...sliceModel,
  files: [{ ...sliceFile, file_type: "3mf" as const, original_filename: "Bracket.3mf" }],
};

function loadedProject(): LoadedProject {
  const part = {
    name: "Bracket",
    sha256: "f".repeat(64),
    size_bytes: 684,
    triangles: 12,
    width: 12,
    height: 8,
    depth: 5,
  };
  return {
    project: {
      format: "3mf",
      manifest_sha256: "d".repeat(64),
      parts: [part.sha256],
      acknowledged: false,
      warnings: ["import_metadata"],
    },
    manifest: {
      format: "3mf",
      source_sha256: "a".repeat(64),
      units: "millimeter",
      printer_model: null,
      nozzle_mm: null,
      process: null,
      parts: [part],
      filaments: [],
      settings: { wall_loops: 4 },
      plates: [{ number: 1, name: "Plate A", objects: [{ source: 0, ...origin }], settings: {} }],
      warnings: ["import_metadata"],
      requires_confirmation: true,
    },
    pieces: [{ number: 1, items: [{ ...initial, source: { ...initial.source, partIndex: 0 } }] }],
  };
}

const browser = {
  ...sliceEngine,
  id: "browser",
  execution: "browser" as const,
  name: "Muon3D",
  label: "Muon3D",
  provider_sha256: "a".repeat(64),
};
const companion = { id: "remote", execution: "desktop", label: "Desk" };
const browserProfile = { ...sliceProfile, id: "bbl-x1c-0.4" };
function browserSlice() {
  const item = aSlice();
  item.plan.engine = browser;
  item.plan.profile = browserProfile;
  item.plan.configuration = {
    ...item.plan.configuration,
    engine_id: browser.id,
    profile_id: browserProfile.id,
  };
  return item;
}

function openBrowser(routes: RouteTable, replay?: SliceStatus) {
  return open(
    {
      "GET /api/v1/slicing/engines": json({ enabled: true, engines: [browser] }),
      "GET /api/v1/slicing/profiles": json({ ...sliceCatalog, profiles: [browserProfile] }),
      "POST /api/v1/slicing/validate": json({
        plan: browserSlice().plan,
        validation_token: "bound-browser",
      }),
      ...routes,
    },
    replay ?? null,
  );
}

describe("SlicingWorkspace", () => {
  it("uses the installed preference only for a new project", async () => {
    const preference = await import("../engine-preference");
    const preferred = vi.spyOn(preference, "readPreferredEngine").mockReturnValue("browser");
    try {
      const view = open({
        "GET /api/v1/slicing/engines": json({ enabled: true, engines: [sliceEngine, browser] }),
        "GET /api/v1/slicing/profiles": json({ ...sliceCatalog, profiles: [browserProfile] }),
      });
      expect(await screen.findByText(/Keep this tab open/)).toBeVisible();
      expect(
        view
          .requestsWithMethod("GET")
          .some((row) => row.url.endsWith("profiles?engine_id=browser")),
      ).toBe(true);
    } finally {
      preferred.mockRestore();
    }
  });
  it("ignores a retired preference when a working catalog remains", async () => {
    const preference = await import("../engine-preference");
    const preferred = vi.spyOn(preference, "readPreferredEngine").mockReturnValue("retired");
    try {
      const view = open();
      expect(await screen.findByRole("button", { name: "Slice plate" })).toBeEnabled();
      expect(
        view.requestsWithMethod("GET").some((row) => row.url.endsWith("profiles?engine_id=orca")),
      ).toBe(true);
    } finally {
      preferred.mockRestore();
    }
  });
  it("opens the engine requested by a browser handoff", async () => {
    const profiles = [
      { ...browserProfile, id: "muon3d-m1-0.4", process: "Other machine" },
      browserProfile,
    ];
    const view = open(
      {
        "GET /api/v1/slicing/engines": json({ enabled: true, engines: [sliceEngine, browser] }),
        "GET /api/v1/slicing/profiles": json({ ...sliceCatalog, profiles }),
      },
      null,
      "/models/1?slice=1&artifact=9&sliceEngine=browser&sliceProfile=bbl-x1c-0.4",
    );
    expect(await screen.findByText(/Keep this tab open/)).toBeVisible();
    expect(
      view.requestsWithMethod("GET").some((row) => row.url.endsWith("profiles?engine_id=browser")),
    ).toBe(true);
    expect(screen.getByRole("combobox", { name: "Process" })).toHaveDisplayValue(
      browserProfile.process,
    );
    expect(view.requestsWithMethod("POST")).toHaveLength(0);
  });
  it.each(["sliceEngine=missing", "sliceEngine=orca&sliceProfile=missing"])(
    "waits for consent to switch an unavailable handoff",
    async (hint) => {
      const view = open({}, null, "/models/1?slice=1&artifact=9&" + hint);
      expect(await screen.findByText(/selected engine or profile is unavailable/)).toBeVisible();
      expect(screen.queryByRole("button", { name: "Slice plate" })).toBeNull();
      await userEvent.click(button("Use current presets"));
      expect(await screen.findByRole("button", { name: "Slice plate" })).toBeEnabled();
      expect(view.requestsWithMethod("POST")).toHaveLength(0);
    },
  );
  it("delivers only the checked browser bytes with their receipt", async () => {
    const client = await import("../wasm/client");
    const result = {
      sha256: "8".repeat(64),
      gcode: new Blob(["G1 X1"]),
      seconds: 2,
      grams: 1,
      filament_cost: null,
      layers: 2,
      warnings: ["Thin wall"],
    };
    const worker = vi.spyOn(client, "sliceInBrowser").mockResolvedValue(result);
    try {
      const deliveries: FormData[] = [];
      const view = openBrowser({
        "POST /api/v1/slicing/browser/requests": (_, init) => {
          if (!(init?.body instanceof FormData)) throw new TypeError("Expected multipart upload");
          deliveries.push(init.body);
          return json({ ...browserSlice(), stage: "queued", result: null }, 202);
        },
      });
      await userEvent.click(await screen.findByRole("button", { name: "Slice plate" }));
      await waitFor(() => expect(deliveries).toHaveLength(1));
      expect(worker).toHaveBeenCalledOnce();
      expect(worker.mock.calls[0][0].items).toHaveLength(1);
      const envelope = JSON.parse(String(deliveries[0].get("delivery")));
      expect(envelope).toEqual({
        sha256: result.sha256,
        warnings: result.warnings,
        submission: expect.objectContaining({
          validation_token: "bound-browser",
          input: expect.objectContaining({ source_sha256: sliceFile.sha256 }),
        }),
      });
      expect(deliveries[0].get("file")).toMatchObject({ size: result.gcode.size });
      expect(view.requestsWithMethod("POST").map((row) => row.url)).toEqual([
        root + "/validate",
        root + "/browser/requests",
      ]);
    } finally {
      worker.mockRestore();
    }
  });
  it("retries the same browser result after an uncertain delivery", async () => {
    const client = await import("../wasm/client");
    const worker = vi.spyOn(client, "sliceInBrowser").mockResolvedValue({
      sha256: "9".repeat(64),
      gcode: new Blob(["G1 X2"]),
      seconds: 2,
      grams: 1,
      filament_cost: null,
      layers: 2,
      warnings: [],
    });
    try {
      const payloads: string[] = [];
      const view = openBrowser({
        "POST /api/v1/slicing/browser/requests": (_, init) => {
          if (!(init?.body instanceof FormData)) throw new TypeError("Expected multipart upload");
          payloads.push(String(init.body.get("delivery")));
          if (payloads.length === 1) throw new TypeError("disconnected");
          return json({ ...browserSlice(), stage: "queued", result: null }, 202);
        },
      });
      await userEvent.click(await screen.findByRole("button", { name: "Slice plate" }));
      await screen.findByRole("alert");
      await userEvent.click(button("Slice plate"));
      await waitFor(() => expect(payloads).toHaveLength(2));
      expect(worker).toHaveBeenCalledOnce();
      expect(payloads[0]).toBe(payloads[1]);
      expect(
        view.requestsWithMethod("POST").filter((row) => row.url.endsWith("/validate")),
      ).toHaveLength(1);
    } finally {
      worker.mockRestore();
    }
  });
  it("identifies offline providers while keeping installed engines usable", async () => {
    open({
      "GET /api/v1/slicing/engines": json({
        enabled: true,
        engines: [sliceEngine],
        unavailable: [companion],
      }),
    });
    expect(await screen.findByText("Unavailable · Desk")).toBeVisible();
    expect(button("Slice plate")).toBeEnabled();
  });
  it("distinguishes an offline companion from a disabled installation", async () => {
    open({
      "GET /api/v1/slicing/engines": json({ enabled: true, engines: [], unavailable: [companion] }),
    });
    expect(await screen.findByText("Unavailable · Desk")).toBeVisible();
    expect(screen.queryByText("Slicing is optional")).not.toBeInTheDocument();
    expect(button("Retry")).toBeEnabled();
  });
  it("blocks a changed installation with the same engine binary", async () => {
    const draft = browserSlice();
    draft.plan.engine = { ...browser, provider_sha256: "b".repeat(64) };
    openBrowser({}, draft);
    await screen.findByText("240 layers");
    await userEvent.click(button("Prepare"));
    expect(button("Use current presets")).toBeVisible();
    expect(button("Slice plate")).toBeDisabled();
  });
  it("cancels the browser pass before transmitting G-code", async () => {
    let release: (response: Response) => void = () => {};
    const pending = new Promise<Response>((resolve) => {
      release = resolve;
    });
    const view = openBrowser({
      "GET /api/v1/slicing/browser/runtime/bbl-x1c-0.4.json": () => pending,
    });
    try {
      const slice = await screen.findByRole("button", { name: "Slice plate" }, { timeout: 5000 });
      await userEvent.click(slice);
      await waitFor(() =>
        expect(view.requestsWithMethod("GET").some((row) => row.url.endsWith(".json"))).toBe(true),
      );
      expect(screen.getByRole("progressbar")).toBeVisible();
      await userEvent.click(button("Cancel"));
      await waitFor(() => expect(button("Slice plate")).toBeEnabled());
      expect(view.requestsWithMethod("POST").map((row) => row.url)).toEqual([root + "/validate"]);
    } finally {
      release(json({}));
    }
  });
  it("refuses a browser run with a mismatched runtime", async () => {
    const stale = browserSlice();
    stale.plan.engine = { ...browser, provider_sha256: "b".repeat(64) };
    const view = openBrowser({
      "POST /api/v1/slicing/validate": json({ plan: stale.plan, validation_token: "old" }),
    });
    await userEvent.click(await screen.findByRole("button", { name: "Slice plate" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/source or configuration changed/);
    expect(view.requestsWithMethod("POST")).toHaveLength(1);
  });
  it("suggests recovery after a layer count mismatch", async () => {
    const status = aSlice({ stage: "failed", error: "slicing_layer_mismatch", result: null });
    const view = open({}, status);
    expect(await screen.findByRole("alert")).toHaveTextContent(
      /The G-code reports conflicting layer counts.*finer profile/,
    );
    expect(screen.queryByRole("button", { name: "Save revision" })).not.toBeInTheDocument();
    expect(view.requestsWithMethod("POST")).toHaveLength(0);
  });
  it("explains a travel-only final layer in preview", async () => {
    const saved = aSlice({ revision_file_id: 123, stage: "saved" });
    if (!saved.result) throw new Error("Missing saved toolpath");
    saved.result.warnings = ["travel_only_last_layer"];
    open({}, saved);
    expect(await screen.findByText(/The last layer has no extrusion/)).toBeVisible();
    expect(screen.queryByText("travel_only_last_layer")).not.toBeInTheDocument();
  });
  it("explains why browser drafts require review", async () => {
    const draft = browserSlice();
    draft.plan.warnings = ["browser_generated"];
    openBrowser({}, draft);
    expect(await screen.findByText(/Generated in the browser/)).toBeVisible();
    expect(screen.getByText(/Muon3D 2.5.3/)).toBeVisible();
  });

  it("presents the project review before slicing", async () => {
    const user = userEvent.setup();
    const data = loadedProject();
    const view = open({}, null, undefined, importedModel, data);
    const dialog = await screen.findByRole("dialog", { name: "Open 3MF project" });
    expect(within(dialog).getByText(/metadata/)).toBeVisible();
    expect(view.requestsWithMethod("POST")).toHaveLength(0);
    await user.click(within(dialog).getByRole("button", { name: "Open project" }));
    expect(input("Wall loops")).toHaveValue(4);
    await user.click(button("Validate"));
    await screen.findByText("Configuration validated");
    expect(JSON.parse(view.requestsWithMethod("POST")[0].body)).toMatchObject({
      project: { ...data.project, acknowledged: true },
      configuration: { objects: [{ source: 0, ...origin }], settings: { wall_loops: 4 } },
    });
  });
  it("restores the selected part on replay", async () => {
    const user = userEvent.setup();
    const data = loadedProject();
    const replay = aSlice();
    replay.plan.project = { ...data.project, acknowledged: true };
    replay.plan.configuration.settings = { ...replay.plan.configuration.settings, wall_loops: 5 };
    open({}, replay, undefined, importedModel, data);
    await screen.findByText("240 layers");
    expect(screen.queryByRole("dialog")).toBeNull();
    await user.click(button("Prepare"));
    expect(input("Wall loops")).toHaveValue(5);
  });
  it("surfaces an unavailable project reader", async () => {
    open(
      {
        "GET /api/v1/slicing/project/geometry": json({ detail: "slicing_import_unavailable" }, 503),
      },
      null,
      undefined,
      importedModel,
      null,
    );
    expect(await screen.findByText("Couldn’t open the project")).toBeVisible();
    expect(button("Retry")).toBeEnabled();
  });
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
          changed_objects: [],
          changed_settings: [
            "wall_loops",
            "enable_support",
            "layer_height",
            "support_type",
            "outer_wall_speed",
            "sparse_infill_density",
          ],
          artifact_changed: false,
          source_changed: false,
          profile_changed: false,
          placement_changed: true,
          placement_pairs: [{ previous_number: 1, number: 1 }],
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
    await user.click(await screen.findByRole("button", { name: "Presets" }));
    await user.click(tab("From a revision"));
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
    await user.click(button("Presets"));
    await user.click(tab("From a revision"));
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

describe("A pinned engine", () => {
  const providers = "GET /api/v1/slicing/engines";
  const engineKey = ["slicing", "engines"];
  async function discover(view: ReturnType<typeof open>, engines: (typeof sliceEngine)[]) {
    view.route({ [providers]: json({ enabled: true, engines }) });
    await act(async () => view.client.invalidateQueries({ queryKey: engineKey }));
  }
  function editWalls(value: string) {
    fireEvent.change(input("Wall loops"), { target: { value } });
  }
  async function retryAheadOfDiscovery(list: Promise<Response>) {
    const route = "GET /api/v1/slicing/profiles?engine_id=browser";
    const view = open({
      [providers]: json({ enabled: true, engines: [sliceEngine, browser] }),
      [route]: json({ detail: "slicing_unavailable" }, 503),
    });
    await userEvent.selectOptions(await screen.findByLabelText("Printer"), "printer:7");
    await userEvent.selectOptions(screen.getByLabelText("Loaded spool"), "external:1");
    editWalls("5");
    await userEvent.selectOptions(screen.getByLabelText("Engine"), "browser");
    await screen.findByRole("button", { name: "Retry" });
    view.route({
      [providers]: () => list,
      [route]: json({ ...sliceCatalog, profiles: [browserProfile] }),
    });
    await userEvent.click(button("Retry"));
    await waitFor(() =>
      expect(view.client.getQueryState(["slicing", "profiles", "browser"])).toMatchObject({
        status: "success",
        fetchStatus: "idle",
      }),
    );
    expect(view.client.getQueryState(engineKey)?.fetchStatus).toBe("fetching");
    return view;
  }
  it("waits for replacement discovery when profiles recover first", async () => {
    const pending = Promise.withResolvers<Response>();
    const swapped = { ...browser, provider_sha256: "b".repeat(64) };
    const reply = json({ enabled: true, engines: [sliceEngine, swapped] });
    try {
      const view = await retryAheadOfDiscovery(pending.promise);
      await act(async () => {
        pending.resolve(reply);
        await pending.promise;
      });
      await waitFor(() =>
        expect(view.client.getQueryData(engineKey)).toMatchObject({
          engines: [sliceEngine, swapped],
        }),
      );

      await waitFor(() => expect(screen.getByLabelText("Engine")).toHaveValue(""));
      expect(screen.queryByRole("button", { name: "Slice plate" })).toBeNull();
      await userEvent.selectOptions(screen.getByLabelText("Engine"), "orca");
      expect(await screen.findByLabelText("Loaded spool")).toHaveValue("external:1");
      expect(input("Wall loops")).toHaveValue(5);
      expect(view.requestsWithMethod("POST")).toHaveLength(0);
    } finally {
      pending.resolve(reply);
    }
  });
  it("keeps the previous draft after discovery fails during a retry", async () => {
    const pending = Promise.withResolvers<Response>();
    const reply = json({ detail: "slicing_unavailable" }, 503);
    try {
      const view = await retryAheadOfDiscovery(pending.promise);
      await act(async () => {
        pending.resolve(reply);
        await pending.promise;
      });
      await waitFor(() => expect(view.client.getQueryState(engineKey)?.status).toBe("error"));
      expect(await screen.findByRole("button", { name: "Retry" })).toBeEnabled();
      expect(screen.queryByRole("button", { name: "Slice plate" })).toBeNull();
      view.route({ [providers]: json({ enabled: true, engines: [sliceEngine] }) });
      await userEvent.click(button("Retry"));
      await userEvent.selectOptions(await screen.findByLabelText("Engine"), "orca");
      expect(await screen.findByLabelText("Loaded spool")).toHaveValue("external:1");
      expect(input("Wall loops")).toHaveValue(5);
      expect(view.requestsWithMethod("POST")).toHaveLength(0);
    } finally {
      pending.resolve(reply);
    }
  });
  it("blocks a replacement discovered while an engine switch is loading", async () => {
    const chosen = {
      ...sliceEngine,
      id: "desk",
      name: "Desktop",
      execution: "desktop" as const,
      provider_sha256: "d".repeat(64),
    };
    const swapped = {
      ...chosen,
      name: "Server",
      execution: "server" as const,
      provider_sha256: "e".repeat(64),
    };
    const pending = Promise.withResolvers<Response>();
    const view = open({
      [providers]: json({ enabled: true, engines: [sliceEngine, chosen] }),
      "GET /api/v1/slicing/profiles?engine_id=desk": () => pending.promise,
    });
    try {
      await userEvent.click(await screen.findByRole("button", { name: "Add plate" }));
      editWalls("5");
      await userEvent.selectOptions(screen.getByLabelText("Engine"), "desk");
      await waitFor(() =>
        expect(view.requestsWithMethod("GET").some((r) => r.url.endsWith("engine_id=desk"))).toBe(
          true,
        ),
      );
      await discover(view, [sliceEngine, swapped]);
      await act(async () => {
        pending.resolve(json(sliceCatalog));
        await pending.promise;
      });

      expect(await screen.findByLabelText("Engine")).toHaveValue("");
      expect(screen.queryByRole("button", { name: "Slice plate" })).toBeNull();
      await userEvent.selectOptions(screen.getByLabelText("Engine"), "orca");
      expect(await screen.findByRole("button", { name: "Slice plate" })).toBeEnabled();
      expect(input("Wall loops")).toHaveValue(5);
      expect(view.requestsWithMethod("POST")).toHaveLength(0);
    } finally {
      pending.resolve(json(sliceCatalog));
    }
  });
  it("ignores stale cached profiles during a rejected engine switch", async () => {
    const view = open({
      [providers]: json({ enabled: true, engines: [sliceEngine, browser] }),
      "GET /api/v1/slicing/profiles?engine_id=browser": json(
        { detail: "slicing_unavailable" },
        503,
      ),
    });
    await userEvent.selectOptions(await screen.findByLabelText("Printer"), "printer:7");
    await userEvent.selectOptions(screen.getByLabelText("Loaded spool"), "external:1");
    editWalls("5");
    view.client.setQueryData(
      ["slicing", "profiles", "browser"],
      { ...sliceCatalog, profiles: [browserProfile] },
      { updatedAt: Date.now() - 60000 },
    );

    await userEvent.selectOptions(screen.getByLabelText("Engine"), "browser");
    await waitFor(() =>
      expect(view.client.getQueryState(["slicing", "profiles", "browser"])?.status).toBe("error"),
    );
    expect(screen.queryByRole("button", { name: "Slice plate" })).toBeNull();
    await userEvent.selectOptions(screen.getByLabelText("Engine"), "orca");

    expect(await screen.findByLabelText("Loaded spool")).toHaveValue("external:1");
    expect(input("Wall loops")).toHaveValue(5);
    expect(view.requestsWithMethod("POST")).toHaveLength(0);
  });
  it("returns to the sole remaining engine after an unavailable switch", async () => {
    const view = open({
      [providers]: json({ enabled: true, engines: [sliceEngine, browser] }),
      "GET /api/v1/slicing/profiles?engine_id=browser": json(
        { detail: "slicing_unavailable" },
        503,
      ),
    });
    await userEvent.click(await screen.findByRole("button", { name: "Add plate" }));
    editWalls("5");
    await userEvent.selectOptions(screen.getByLabelText("Engine"), "browser");
    await screen.findByRole("button", { name: "Retry" });
    view.route({ [providers]: json({ enabled: true, engines: [sliceEngine] }) });
    await userEvent.click(button("Retry"));

    await waitFor(() =>
      expect(view.client.getQueryData(engineKey)).toMatchObject({ engines: [sliceEngine] }),
    );
    const retry = await screen.findByLabelText("Engine");
    expect(retry).toHaveValue("");
    expect(screen.queryByRole("button", { name: "Use current presets" })).toBeNull();
    await userEvent.selectOptions(retry, "orca");
    expect(await screen.findByRole("button", { name: "Slice plate" })).toBeEnabled();
    expect(tab("Plate 2")).toHaveAttribute("aria-selected", "true");
    expect(input("Wall loops")).toHaveValue(5);
    expect(view.requestsWithMethod("POST")).toHaveLength(0);
  });
  it("restores the original spool after an unsuccessful switch", async () => {
    const view = open({
      [providers]: json({ enabled: true, engines: [sliceEngine, browser] }),
      "GET /api/v1/slicing/profiles?engine_id=browser": json(
        { detail: "slicing_unavailable" },
        503,
      ),
    });
    await userEvent.selectOptions(await screen.findByLabelText("Printer"), "printer:7");
    await userEvent.selectOptions(screen.getByLabelText("Loaded spool"), "external:1");
    await userEvent.selectOptions(screen.getByLabelText("Engine"), "browser");
    await screen.findByRole("button", { name: "Retry" });
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Engine" }), "orca");

    await userEvent.click(await screen.findByRole("button", { name: "Validate" }));
    await screen.findByText("Configuration validated");

    const checked: SliceInput = JSON.parse(view.requestsWithMethod("POST")[0].body);
    expect(checked.configuration).toMatchObject({
      engine_id: "orca",
      printer_id: 7,
      feed_id: "external:1",
      spool_id: 4,
    });
  });
  it("recovers edited plates after switching to an unavailable catalog", async () => {
    const view = open({
      [providers]: json({ enabled: true, engines: [sliceEngine, browser] }),
      "GET /api/v1/slicing/profiles?engine_id=browser": json(
        { detail: "slicing_unavailable" },
        503,
      ),
    });
    await userEvent.click(await screen.findByRole("button", { name: "Add plate" }));
    editWalls("5");
    await userEvent.selectOptions(screen.getByLabelText("Engine"), "browser");
    await screen.findByRole("button", { name: "Retry" });

    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Engine" }), "orca");

    expect(await screen.findByRole("button", { name: "Slice plate" })).toBeEnabled();
    expect(tab("Plate 2")).toHaveAttribute("aria-selected", "true");
    expect(input("Wall loops")).toHaveValue(5);
    expect(view.requestsWithMethod("POST")).toHaveLength(0);
  });
  it("offers a healthy engine for an STL after a profile outage", async () => {
    const view = open({
      [providers]: json({ enabled: true, engines: [browser, sliceEngine] }),
      "GET /api/v1/slicing/profiles?engine_id=browser": json(
        { detail: "slicing_unavailable" },
        503,
      ),
    });
    await screen.findByRole("button", { name: "Retry" });
    const picker = screen.getByRole("combobox", { name: "Engine" });
    expect(picker).toHaveValue("browser");
    expect(view.requestsWithMethod("GET").some((r) => r.url.endsWith("engine_id=orca"))).toBe(
      false,
    );

    await userEvent.selectOptions(picker, "orca");

    expect(await screen.findByRole("button", { name: "Slice plate" })).toBeEnabled();
    expect(screen.getByLabelText("Engine")).toHaveValue("orca");
    expect(view.requestsWithMethod("POST")).toHaveLength(0);
  });
  it("keeps an explicit STL handoff on the requested installation", async () => {
    const view = open(
      {
        [providers]: json({ enabled: true, engines: [sliceEngine, browser] }),
        "GET /api/v1/slicing/profiles?engine_id=browser": json(
          { detail: "slicing_unavailable" },
          503,
        ),
      },
      null,
      "/models/1?slice=1&artifact=9&sliceEngine=browser&sliceProfile=bbl-x1c-0.4",
    );

    await screen.findByRole("button", { name: "Retry" });

    expect(screen.queryByRole("combobox", { name: "Engine" })).toBeNull();
    expect(view.requestsWithMethod("GET").some((r) => r.url.endsWith("engine_id=orca"))).toBe(
      false,
    );
    expect(view.requestsWithMethod("POST")).toHaveLength(0);
  });
  it("includes the chosen installation fingerprint in validation", async () => {
    const engine = { ...sliceEngine, execution: "desktop", provider_sha256: "d".repeat(64) };
    const view = open({ [providers]: json({ enabled: true, engines: [engine] }) });
    await screen.findByText("Ready to slice");
    await userEvent.click(button("Validate"));
    await screen.findByText("Configuration validated");
    const checked: SliceInput = JSON.parse(view.requestsWithMethod("POST")[0].body);
    expect(checked.configuration).toMatchObject({
      engine_id: engine.id,
      provider_sha256: engine.provider_sha256,
    });
  });
  it("keeps the active engine when a preferred provider reconnects", async () => {
    const preference = await import("../engine-preference");
    const preferred = vi.spyOn(preference, "readPreferredEngine").mockReturnValue("browser");
    try {
      const view = open();
      await userEvent.click(await screen.findByRole("button", { name: "Add plate" }));
      editWalls("5");
      await discover(view, [sliceEngine, browser]);
      expect(await screen.findByLabelText("Engine")).toHaveValue("orca");
      expect(tab("Plate 2")).toHaveAttribute("aria-selected", "true");
      expect(input("Wall loops")).toHaveValue(5);
      await userEvent.click(button("Validate"));
      await screen.findByText("Configuration validated");
      expect(JSON.parse(view.requestsWithMethod("POST")[0].body).configuration).toMatchObject({
        engine_id: "orca",
        plate_number: 2,
        settings: { wall_loops: 5 },
        other_plates: [{ number: 1, settings: { wall_loops: 2 } }],
      });
      expect(
        view.requestsWithMethod("GET").some((row) => row.url.endsWith("engine_id=browser")),
      ).toBe(false);
    } finally {
      preferred.mockRestore();
    }
  });
  it.each(["engines", "profiles"])(
    "keeps edits recoverable after a background refresh fails",
    async (resource) => {
      const view = open();
      await userEvent.selectOptions(await screen.findByLabelText("Printer"), "printer:7");
      await userEvent.selectOptions(screen.getByLabelText("Loaded spool"), "external:1");
      await userEvent.click(button("Add plate"));
      editWalls("5");
      const profiles = "GET /api/v1/slicing/profiles?engine_id=orca";
      const route = resource === "engines" ? providers : profiles;
      const queryKey = ["slicing", resource];
      view.route({ [route]: json({ detail: "slicing_unavailable" }, 503) });
      await act(async () => view.client.invalidateQueries({ queryKey }));

      await waitFor(() => expect(button("Slice plate")).toBeDisabled());
      expect(
        screen.getByText("Couldn’t refresh engines and profiles. You can keep editing."),
      ).toBeVisible();
      expect(input("Wall loops")).toBeEnabled();
      expect(input("Wall loops")).toHaveValue(5);
      editWalls("6");
      expect(button("Validate")).toBeDisabled();
      expect(view.requestsWithMethod("POST")).toHaveLength(0);
      view.route({
        [providers]: json({ enabled: true, engines: [sliceEngine] }),
        [profiles]: json(sliceCatalog),
      });
      await userEvent.click(button("Retry"));

      await waitFor(() => expect(button("Slice plate")).toBeEnabled());
      expect(tab("Plate 2")).toHaveAttribute("aria-selected", "true");
      expect(screen.getByLabelText("Loaded spool")).toHaveValue("external:1");
      await userEvent.click(button("Validate"));
      await screen.findByText("Configuration validated");
      expect(JSON.parse(view.requestsWithMethod("POST")[0].body).configuration).toMatchObject({
        engine_id: "orca",
        plate_number: 2,
        settings: { wall_loops: 6 },
        other_plates: [{ number: 1 }],
        feed_id: "external:1",
      });
    },
  );
  it("retains plate edits across a temporary provider outage", async () => {
    const view = open();
    await userEvent.click(await screen.findByRole("button", { name: "Add plate" }));
    editWalls("4");
    await discover(view, [browser]);
    expect(await screen.findByRole("button", { name: "Use current presets" })).toBeVisible();
    expect(button("Slice plate")).toBeDisabled();
    expect(input("Wall loops")).toHaveValue(4);
    await discover(view, [browser, sliceEngine]);
    expect(await screen.findByLabelText("Engine")).toHaveValue("orca");
    expect(input("Wall loops")).toHaveValue(4);
    expect(button("Slice plate")).toBeEnabled();
    expect(view.requestsWithMethod("POST")).toHaveLength(0);
  });
  it("blocks a changed provider fingerprint without discarding the project", async () => {
    const original = { ...sliceEngine, provider_sha256: "d".repeat(64) };
    const view = open({ [providers]: json({ enabled: true, engines: [original] }) });
    await screen.findByText("Ready to slice");
    editWalls("3");
    const changed = { ...original, provider_sha256: "b".repeat(64) };
    await discover(view, [changed]);
    expect(await screen.findByRole("button", { name: "Use current presets" })).toBeVisible();
    expect(button("Slice plate")).toBeDisabled();
    expect(input("Wall loops")).toHaveValue(3);
    expect(view.requestsWithMethod("POST")).toHaveLength(0);
  });
  it("keeps a manually selected engine after rediscovery", async () => {
    const view = open({ [providers]: json({ enabled: true, engines: [sliceEngine, browser] }) });
    await userEvent.selectOptions(await screen.findByLabelText("Engine"), "browser");
    await screen.findByText(/Keep this tab open/);
    editWalls("5");
    await discover(view, [sliceEngine]);
    await screen.findByRole("button", { name: "Use current presets" });
    expect(button("Slice plate")).toBeDisabled();
    await discover(view, [sliceEngine, browser]);
    expect(await screen.findByLabelText("Engine")).toHaveValue("browser");
    expect(input("Wall loops")).toHaveValue(5);
  });
});

describe("Project provider review", () => {
  const machine = { ...sliceEngine, capabilities: ["multicolor", "color_paint"] };
  const colored = { ...sliceProfile, multicolor: true };
  const nativeCatalog = { ...sliceCatalog, profiles: [colored] };
  const native = "GET /api/v1/slicing/profiles?engine_id=orca";
  function painting(
    routes: RouteTable = {},
    configure?: (data: LoadedProject) => void,
    at?: string,
  ) {
    const data = loadedProject();
    data.manifest.filaments = ["#223344", "#EEEEDD"].map((color, index) => ({
      slot: index + 1,
      name: sliceProfile.filament,
      material: "PLA",
      color,
    }));
    const colors = [{ first: 0, last: 0, filament: 2 }];
    data.manifest.plates[0].objects[0].colors = colors;
    data.pieces[0].items[0] = { ...data.pieces[0].items[0], pose: { ...origin, colors } };
    configure?.(data);
    return open(
      {
        "GET /api/v1/slicing/engines": json({ enabled: true, engines: [machine, browser] }),
        "GET /api/v1/slicing/profiles?engine_id=browser": json({
          ...sliceCatalog,
          profiles: [browserProfile],
        }),
        [native]: json(nativeCatalog),
        ...routes,
      },
      null,
      at,
      importedModel,
      data,
    );
  }
  async function review() {
    return within(await screen.findByRole("dialog", { name: "Open 3MF project" }));
  }
  async function validated(view: ReturnType<typeof open>) {
    await userEvent.click(button("Validate"));
    await screen.findByText("Configuration validated");
    const input: SliceInput = JSON.parse(view.requestsWithMethod("POST")[0].body);
    return input;
  }
  it("switches engines before accepting a painted project", async () => {
    const preference = await import("../engine-preference");
    const preferred = vi.spyOn(preference, "readPreferredEngine").mockReturnValue("browser");
    try {
      const view = painting();
      const dialog = await review();
      const picker = dialog.getByRole("combobox", { name: "Engine" });
      expect(picker).toHaveValue("browser");
      expect(dialog.getByRole("alert")).toBeVisible();
      expect(dialog.queryByRole("button", { name: "Open project" })).toBeNull();
      expect(view.requestsWithMethod("GET").some((row) => row.url.endsWith("engine_id=orca"))).toBe(
        false,
      );
      await userEvent.selectOptions(picker, "orca");
      await dialog.findByRole("button", { name: "Open project" });
      expect(view.requestsWithMethod("POST")).toHaveLength(0);
      await userEvent.click(dialog.getByRole("button", { name: "Open project" }));
      expect(screen.getByLabelText("Engine")).toHaveValue("orca");
      const input = await validated(view);
      expect(input.project?.acknowledged).toBe(true);
      expect(input.configuration).toMatchObject({
        engine_id: "orca",
        settings: { wall_loops: 4 },
        filaments: [{ color: "#223344" }, { color: "#EEEEDD" }],
        objects: [{ source: 0, colors: [{ first: 0, last: 0, filament: 2 }] }],
      });
    } finally {
      preferred.mockRestore();
    }
  });
  it("distinguishes identical preset names during project review", async () => {
    const profiles = ["smooth", "textured"].map((id) => ({ ...colored, id }));
    const view = painting({ [native]: json({ ...nativeCatalog, profiles }) });
    const dialog = await review();
    const picker = dialog.getByRole("combobox", { name: "Slicing profile" });
    const labels = within(picker)
      .getAllByRole("option")
      .map((item) => item.textContent);
    expect(labels[0]).toContain("smooth");
    expect(labels[1]).toContain("textured");
    await userEvent.selectOptions(picker, "textured");
    await userEvent.click(dialog.getByRole("button", { name: "Open project" }));
    expect((await validated(view)).configuration.profile_id).toBe("textured");
  });
  it("keeps the engine picker available after a catalog failure", async () => {
    const variant = "GET /api/v1/slicing/profiles?engine_id=browser";
    const view = painting({ [variant]: json({ detail: "slicing_unavailable" }, 503) });
    const dialog = await review();
    const picker = dialog.getByRole("combobox", { name: "Engine" });
    await userEvent.selectOptions(picker, "browser");
    expect(await dialog.findByRole("button", { name: "Retry" })).toBeEnabled();
    expect(dialog.queryByRole("button", { name: "Open project" })).toBeNull();
    expect(picker).toBeEnabled();
    await userEvent.selectOptions(picker, "orca");
    expect(await dialog.findByRole("button", { name: "Open project" })).toBeEnabled();
    expect(view.requestsWithMethod("POST")).toHaveLength(0);
  });
  it("does not apply an unavailable engine during review", async () => {
    const view = painting();
    const dialog = await review();
    expect(dialog.getByRole("button", { name: "Open project" })).toBeEnabled();
    act(() =>
      view.client.setQueryData(["slicing", "engines"], { enabled: true, engines: [browser] }),
    );
    await waitFor(() => expect(dialog.queryByRole("button", { name: "Open project" })).toBeNull());
    const picker = dialog.getByRole("combobox", { name: "Engine" });
    expect(picker).toHaveDisplayValue("Unavailable");
    await userEvent.selectOptions(picker, "browser");
    expect(await dialog.findByRole("button", { name: "Open geometry only" })).toBeEnabled();
    expect(view.requestsWithMethod("POST")).toHaveLength(0);
  });
  it.each(["engines", "profiles"])(
    "retains an approved material mapping through a failed refresh",
    async (resource) => {
      const providers = "GET /api/v1/slicing/engines";
      const profiles = ["smooth", "textured"].map((id) => ({ ...colored, id }));
      const available = { ...nativeCatalog, profiles };
      const view = painting({ [native]: json(available) }, (data) => {
        for (const slot of data.manifest.filaments) {
          slot.material = null;
          slot.name = null;
        }
      });
      const dialog = await review();
      const profile = () => dialog.getByRole("combobox", { name: "Slicing profile" });
      const mapping = () => dialog.getByRole("checkbox", { name: /PLA Basic.*PLA.*1.*2/ });
      const accept = () => dialog.getByRole("button", { name: "Open project" });
      await userEvent.selectOptions(profile(), "textured");
      await userEvent.click(mapping());
      expect(accept()).toBeEnabled();
      const queryKey = ["slicing", resource];
      const route = resource === "engines" ? providers : native;
      view.route({ [route]: json({ detail: "slicing_unavailable" }, 503) });
      await act(async () => view.client.invalidateQueries({ queryKey }));

      const retry = await dialog.findByRole("button", { name: "Retry" });
      expect(
        dialog.getByText("Couldn’t refresh engines and profiles. You can keep editing."),
      ).toBeVisible();
      expect(accept()).toBeDisabled();
      expect(dialog.getByRole("button", { name: "Open geometry only" })).toBeDisabled();
      view.route({
        [providers]: json({ enabled: true, engines: [machine, browser] }),
        [native]: json(available),
      });
      await userEvent.click(retry);

      await waitFor(() => expect(accept()).toBeEnabled());
      expect(profile()).toHaveValue("textured");
      expect(mapping()).toBeChecked();
      await userEvent.click(accept());
      expect(view.requestsWithMethod("POST")).toHaveLength(0);
      const input = await validated(view);
      expect(input.configuration.profile_id).toBe("textured");
      expect(input.configuration.filaments).toMatchObject([
        { profile_id: "textured", color: "#223344" },
        { profile_id: "textured", color: "#EEEEDD" },
      ]);
    },
  );
  it("requires a material choice for untyped 3MF colors", async () => {
    const profiles = ["smooth", "textured"].map((id) => ({ ...colored, id }));
    const view = painting({ [native]: json({ ...nativeCatalog, profiles }) }, (data) => {
      for (const slot of data.manifest.filaments) {
        slot.material = null;
        slot.name = null;
      }
      const colors = [{ first: 0, last: 0, filament: 1 }];
      data.manifest.plates[0].objects[0] = { source: 0, ...origin, colors, filament: 2 };
      data.pieces[0].items[0].pose = { ...origin, colors, filament: 2 };
    });
    const dialog = await review();
    const accept = dialog.getByRole("button", { name: "Open project" });
    const mapping = dialog.getByRole("checkbox", { name: /PLA Basic.*PLA.*1.*2/ });
    expect(accept).toBeDisabled();
    await userEvent.click(mapping);
    expect(accept).toBeEnabled();
    await userEvent.selectOptions(
      dialog.getByRole("combobox", { name: "Slicing profile" }),
      "textured",
    );
    expect(mapping).not.toBeChecked();
    expect(accept).toBeDisabled();
    await userEvent.click(mapping);
    await userEvent.click(accept);
    expect(view.requestsWithMethod("POST")).toHaveLength(0);
    const input = await validated(view);
    expect(input.project?.acknowledged).toBe(true);
    expect(input.configuration).toMatchObject({
      profile_id: "textured",
      filaments: [
        { color: "#223344", profile_id: "textured" },
        { color: "#EEEEDD", profile_id: "textured" },
      ],
      objects: [{ source: 0, filament: 2, colors: [{ first: 0, last: 0, filament: 1 }] }],
    });
  });
  it("blocks mismatched declared materials during color assignment", async () => {
    const view = painting({}, (data) => {
      data.manifest.filaments[0].material = null;
      data.manifest.filaments[1].material = "PETG";
    });
    const dialog = await review();
    expect(dialog.getByRole("alert")).toBeVisible();
    expect(dialog.queryByRole("checkbox")).toBeNull();
    expect(dialog.queryByRole("button", { name: "Open project" })).toBeNull();
    expect(dialog.getByRole("button", { name: "Open geometry only" })).toBeEnabled();
    expect(view.requestsWithMethod("POST")).toHaveLength(0);
  });
  it("offers another engine after the preferred catalog fails on entry", async () => {
    const preference = await import("../engine-preference");
    const preferred = vi.spyOn(preference, "readPreferredEngine").mockReturnValue("browser");
    try {
      const view = painting({
        "GET /api/v1/slicing/profiles?engine_id=browser": json(
          { detail: "slicing_unavailable" },
          503,
        ),
      });
      const dialog = await review();
      const picker = dialog.getByRole("combobox", { name: "Engine" });
      expect(picker).toHaveValue("browser");
      expect(await dialog.findByRole("button", { name: "Retry" })).toBeEnabled();
      expect(dialog.queryByRole("button", { name: "Open project" })).toBeNull();
      expect(
        view.requestsWithMethod("GET").filter((row) => row.url.includes("engine_id=")),
      ).toHaveLength(1);
      await userEvent.selectOptions(picker, "orca");
      await userEvent.click(await dialog.findByRole("button", { name: "Open project" }));
      expect(view.requestsWithMethod("POST")).toHaveLength(0);
      expect((await validated(view)).configuration).toMatchObject({
        engine_id: "orca",
        objects: [{ source: 0, colors: [{ first: 0, last: 0, filament: 2 }] }],
      });
    } finally {
      preferred.mockRestore();
    }
  });
  it("keeps a failed explicit project handoff on its requested engine", async () => {
    const view = painting(
      {
        "GET /api/v1/slicing/profiles?engine_id=browser": json(
          { detail: "slicing_unavailable" },
          503,
        ),
      },
      undefined,
      "/models/1?slice=1&artifact=9&sliceEngine=browser&sliceProfile=bbl-x1c-0.4",
    );
    expect(await screen.findByRole("button", { name: "Retry" })).toBeEnabled();
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(view.requestsWithMethod("GET").some((row) => row.url.endsWith("engine_id=orca"))).toBe(
      false,
    );
    expect(view.requestsWithMethod("POST")).toHaveLength(0);
  });
  it("keeps an accepted project intact through catalog recovery", async () => {
    const view = painting();
    const dialog = await review();
    await userEvent.click(dialog.getByRole("button", { name: "Open project" }));
    fireEvent.change(input("Wall loops"), { target: { value: "6" } });
    const queryKey = ["slicing", "profiles", "orca"];
    view.route({ [native]: json({ detail: "slicing_unavailable" }, 503) });
    await act(async () => view.client.invalidateQueries({ queryKey }));
    expect(view.client.getQueryState(queryKey)?.status).toBe("error");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(input("Wall loops")).toHaveValue(6);
    view.route({ [native]: json(nativeCatalog) });
    await act(async () => view.client.invalidateQueries({ queryKey }));
    expect(view.client.getQueryState(queryKey)?.status).toBe("success");
    expect(screen.getByLabelText("Engine")).toHaveValue("orca");
    expect(input("Wall loops")).toHaveValue(6);
    expect(view.requestsWithMethod("POST")).toHaveLength(0);
  });
  it("recovers the initial catalog through an explicit retry", async () => {
    const view = painting({ [native]: json({ detail: "slicing_unavailable" }, 503) });
    const dialog = await review();
    view.route({ [native]: json(nativeCatalog) });
    await userEvent.click(await dialog.findByRole("button", { name: "Retry" }));
    await userEvent.click(await dialog.findByRole("button", { name: "Open project" }));
    expect(screen.getByLabelText("Engine")).toHaveValue("orca");
    expect(input("Wall loops")).toHaveValue(4);
    expect(view.requestsWithMethod("POST")).toHaveLength(0);
  });
});

describe("Offline provider recovery", () => {
  const providers = "GET /api/v1/slicing/engines";
  const profiles = "GET /api/v1/slicing/profiles?engine_id=desk";
  const capabilities = ["multicolor", "color_paint"];
  const native = { ...sliceEngine, capabilities };
  const entry = { id: "desk", label: "Desk", execution: "desktop" };
  const desk = { ...native, ...entry, provider_sha256: "d".repeat(64) };
  const textured = { ...sliceProfile, id: "textured", multicolor: true, sha256: "e".repeat(64) };
  const colors = {
    ...sliceCatalog,
    profiles: [{ ...textured, id: "smooth", sha256: "1".repeat(64) }, textured],
  };
  const online = () => json({ enabled: true, engines: [desk, native] });
  const profileKey = ["slicing", "profiles", "desk"];
  const offline = async (view: ReturnType<typeof open>, keepAlternative = true) => {
    view.route({
      [providers]: json({
        enabled: true,
        engines: keepAlternative ? [native] : [],
        unavailable: [entry],
      }),
    });
    await act(async () => view.client.invalidateQueries({ queryKey: ["slicing", "engines"] }));
  };
  function editWalls(value: string) {
    fireEvent.change(input("Wall loops"), { target: { value } });
  }
  it("waits for the original catalog before resuming an offline STL draft", async () => {
    const view = open({ [providers]: json({ enabled: true, engines: [desk] }) });
    await userEvent.selectOptions(await screen.findByLabelText("Printer"), "printer:7");
    await userEvent.selectOptions(screen.getByLabelText("Loaded spool"), "external:1");
    await userEvent.click(button("Add plate"));
    editWalls("5");
    await offline(view, false);
    await waitFor(() => expect(button("Slice plate")).toBeDisabled());
    expect(input("Wall loops")).toBeEnabled();
    expect(input("Wall loops")).toHaveValue(5);
    expect(button("Validate")).toBeDisabled();
    expect(screen.getByText("Desk is offline. You can keep editing.")).toBeVisible();
    editWalls("6");
    const pending = Promise.withResolvers<Response>();
    const healthy = json(sliceCatalog);
    try {
      view.route({ [providers]: online(), [profiles]: () => pending.promise });
      await userEvent.click(button("Retry"));
      await waitFor(() =>
        expect(view.client.getQueryState(profileKey)?.fetchStatus).toBe("fetching"),
      );
      expect(button("Slice plate")).toBeDisabled();
      expect(button("Validate")).toBeDisabled();
      expect(view.requestsWithMethod("POST")).toHaveLength(0);
    } finally {
      await act(async () => {
        pending.resolve(healthy);
        await pending.promise;
      });
    }
    await waitFor(() => expect(button("Slice plate")).toBeEnabled());
    expect(tab("Plate 2")).toHaveAttribute("aria-selected", "true");
    expect(screen.getByLabelText("Loaded spool")).toHaveValue("external:1");
    await userEvent.click(button("Validate"));
    await screen.findByText("Configuration validated");
    expect(JSON.parse(view.requestsWithMethod("POST")[0].body).configuration).toMatchObject({
      engine_id: desk.id,
      provider_sha256: desk.provider_sha256,
      plate_number: 2,
      feed_id: "external:1",
      spool_id: 4,
      settings: { wall_loops: 6 },
    });
  });
  it("discards a profile read that predates an offline event", async () => {
    const view = open({ [providers]: online() });
    await screen.findByText("Ready to slice");
    editWalls("3");
    const previous = Promise.withResolvers<Response>();
    const old = json(sliceCatalog);
    try {
      view.route({ [profiles]: () => previous.promise });
      const refresh = view.client.invalidateQueries({ queryKey: profileKey });
      await waitFor(() =>
        expect(view.client.getQueryState(profileKey)?.fetchStatus).toBe("fetching"),
      );
      await offline(view);
      const retry = await screen.findByRole("button", { name: "Retry" });
      view.route({
        [providers]: online(),
        [profiles]: json({
          ...sliceCatalog,
          profiles: [{ ...sliceProfile, sha256: "f".repeat(64) }],
        }),
      });
      await userEvent.click(retry);
      await waitFor(() =>
        expect(view.client.getQueryData(["slicing", "engines"])).toMatchObject({
          engines: [desk, native],
        }),
      );
      await act(async () => {
        previous.resolve(old);
        await refresh;
      });
      await screen.findByRole("button", { name: "Use current presets" });
      expect(input("Wall loops")).toHaveValue(3);
      expect(button("Validate")).toBeDisabled();
      expect(view.requestsWithMethod("POST")).toHaveLength(0);
    } finally {
      previous.resolve(old);
    }
  });
  it("keeps a working alternative selectable during a desktop outage", async () => {
    const view = open({
      [providers]: online(),
      "GET /api/v1/slicing/profiles?engine_id=orca": json({
        ...sliceCatalog,
        profiles: [...sliceCatalog.profiles].reverse(),
      }),
    });
    await userEvent.selectOptions(await screen.findByLabelText("Printer"), "printer:7");
    await userEvent.selectOptions(screen.getByLabelText("Loaded spool"), "external:1");
    await userEvent.click(button("Add plate"));
    editWalls("4");
    await offline(view);
    await waitFor(() => expect(button("Slice plate")).toBeDisabled());
    await userEvent.selectOptions(screen.getByLabelText("Engine"), native.id);
    await waitFor(() => expect(button("Slice plate")).toBeEnabled());
    expect(tab("Plate 2")).toHaveAttribute("aria-selected", "true");
    expect(input("Wall loops")).toHaveValue(4);
    expect(screen.getByLabelText("Process")).toHaveValue(sliceProfile.id);
    expect(screen.queryByLabelText("Loaded spool")).toBeNull();
    expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
    expect(view.requestsWithMethod("POST")).toHaveLength(0);
  });
  it.each(["provider", "binary", "profile"])(
    "blocks replacements discovered while restoring an offline STL draft",
    async (changed) => {
      const view = open({ [providers]: online() });
      await screen.findByText("Ready to slice");
      editWalls("5");
      await offline(view);
      const retry = await screen.findByRole("button", { name: "Retry" });
      const digest = "f".repeat(64);
      const replacement = {
        ...desk,
        ...(changed === "provider" && { provider_sha256: digest }),
        ...(changed === "binary" && { binary_sha256: digest }),
      };
      view.route({
        [providers]: json({ enabled: true, engines: [replacement, native] }),
        [profiles]: json({ ...sliceCatalog, profiles: [{ ...sliceProfile, sha256: digest }] }),
      });
      await userEvent.click(retry);
      await screen.findByRole("button", { name: "Use current presets" });
      expect(input("Wall loops")).toHaveValue(5);
      expect(input("Wall loops")).toBeDisabled();
      expect(button("Slice plate")).toBeDisabled();
      expect(button("Validate")).toBeDisabled();
      expect(view.requestsWithMethod("POST")).toHaveLength(0);
    },
  );

  async function mappedProject(first = false) {
    const data = loadedProject();
    data.manifest.filaments = ["#AA2233", "#118877"].map((color, index) => ({
      slot: index + 1,
      name: null,
      material: null,
      color,
    }));
    const view = open(
      {
        [providers]: first ? online() : json({ enabled: true, engines: [native, desk] }),
        [profiles]: json(colors),
        "GET /api/v1/slicing/profiles?engine_id=orca": json(colors),
      },
      null,
      undefined,
      importedModel,
      data,
    );
    const dialog = within(await screen.findByRole("dialog", { name: "Open 3MF project" }));
    const engine = () => dialog.getByRole("combobox", { name: "Engine" });
    if (!first) await userEvent.selectOptions(engine(), desk.id);
    const profile = () => dialog.getByRole("combobox", { name: "Slicing profile" });
    const mapping = () => dialog.getByRole("checkbox", { name: /PLA Basic.*PLA.*1.*2/ });
    const accept = () => dialog.getByRole("button", { name: "Open project" });
    await dialog.findByRole("checkbox", { name: /PLA Basic.*PLA.*1.*2/ });
    await userEvent.selectOptions(profile(), "textured");
    await userEvent.click(mapping());
    expect(accept()).toBeEnabled();
    await offline(view);
    const retry = () => dialog.getByRole("button", { name: "Retry" });
    await dialog.findByRole("button", { name: "Retry" });
    return { view, dialog, engine, profile, mapping, accept, retry };
  }
  it.each([true, false])(
    "preserves an acknowledged color mapping while its selected engine is offline",
    async (first) => {
      const { view, dialog, profile, mapping, accept, retry } = await mappedProject(first);
      expect(screen.queryByText("Use current presets")).toBeNull();
      expect(profile()).toBeEnabled();
      expect(profile()).toHaveValue("textured");
      expect(mapping()).toBeChecked();
      expect(accept()).toBeDisabled();
      expect(dialog.getByRole("button", { name: "Open geometry only" })).toBeDisabled();
      const pending = Promise.withResolvers<Response>();
      const healthy = json(colors);
      try {
        view.route({ [providers]: online(), [profiles]: () => pending.promise });
        await userEvent.click(retry());
        await waitFor(() =>
          expect(view.client.getQueryState(profileKey)?.fetchStatus).toBe("fetching"),
        );
        expect(accept()).toBeDisabled();
        expect(mapping()).toBeChecked();
      } finally {
        await act(async () => {
          pending.resolve(healthy);
          await pending.promise;
        });
      }
      await waitFor(() => expect(accept()).toBeEnabled());
      expect(profile()).toHaveValue("textured");
      expect(mapping()).toBeChecked();
      await userEvent.click(accept());
      expect(view.requestsWithMethod("POST")).toHaveLength(0);
      await userEvent.click(button("Validate"));
      await screen.findByText("Configuration validated");
      expect(JSON.parse(view.requestsWithMethod("POST")[0].body).configuration).toMatchObject({
        engine_id: desk.id,
        provider_sha256: desk.provider_sha256,
        profile_id: textured.id,
        profile_sha256: textured.sha256,
        filaments: [
          { color: "#AA2233", profile_id: "textured" },
          { color: "#118877", profile_id: "textured" },
        ],
      });
    },
  );
  it("keeps the approved mapping through a failed profile recovery", async () => {
    const { view, dialog, profile, mapping, accept, retry } = await mappedProject();
    view.route({ [providers]: online(), [profiles]: json({ detail: "slicing_unavailable" }, 503) });
    await userEvent.click(retry());
    await dialog.findByText("Couldn’t refresh engines and profiles. You can keep editing.");
    expect(profile()).toHaveValue("textured");
    expect(mapping()).toBeChecked();
    expect(accept()).toBeDisabled();
    view.route({ [profiles]: json(colors) });
    await userEvent.click(retry());
    await waitFor(() => expect(accept()).toBeEnabled());
    expect(mapping()).toBeChecked();
    expect(view.requestsWithMethod("POST")).toHaveLength(0);
  });
  it("requires a fresh material choice after the recovered profile changes", async () => {
    const { view, dialog, profile, mapping, accept, retry } = await mappedProject();
    const changed = { ...textured, sha256: "f".repeat(64) };
    view.route({ [providers]: online(), [profiles]: json({ ...colors, profiles: [changed] }) });
    await userEvent.click(retry());
    await waitFor(() => expect(profile()).toHaveDisplayValue("Unavailable"));
    expect(dialog.queryByRole("button", { name: "Open project" })).toBeNull();
    expect(dialog.queryByRole("button", { name: "Open geometry only" })).toBeNull();
    await userEvent.selectOptions(profile(), "textured");
    expect(mapping()).not.toBeChecked();
    expect(accept()).toBeDisabled();
    expect(view.requestsWithMethod("POST")).toHaveLength(0);
  });
  it("refuses a substituted project provider during reconnection", async () => {
    const { view, dialog, engine, retry } = await mappedProject();
    const substitute = { ...desk, provider_sha256: "f".repeat(64) };
    view.route({ [providers]: json({ enabled: true, engines: [substitute, native] }) });
    await userEvent.click(retry());
    await waitFor(() => expect(dialog.queryByRole("button", { name: "Open project" })).toBeNull());
    expect(engine()).toHaveDisplayValue("Unavailable");
    await userEvent.selectOptions(engine(), native.id);
    expect(await dialog.findByRole("button", { name: "Open geometry only" })).toBeEnabled();
    expect(view.requestsWithMethod("POST")).toHaveLength(0);
  });
  it("lets a project leave an unavailable initial engine", async () => {
    const { view, dialog, engine, mapping, accept } = await mappedProject(true);
    await userEvent.selectOptions(engine(), native.id);
    await dialog.findByRole("checkbox", { name: /PLA Basic.*PLA.*1.*2/ });
    expect(mapping()).not.toBeChecked();
    expect(accept()).toBeDisabled();
    await userEvent.click(mapping());
    expect(accept()).toBeEnabled();
    expect(view.requestsWithMethod("POST")).toHaveLength(0);
  });
});
