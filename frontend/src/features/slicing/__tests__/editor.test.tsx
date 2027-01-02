/** The native Prepare inspector edits real request data without changing ordinary single-material jobs. */
import { fireEvent, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { formatMessage } from "@/lib/locale";
import { renderApp, json } from "@/test-support/render";
import {
  aSlice,
  sliceCatalog,
  sliceDefaults,
  sliceEngine,
  sliceFile,
  sliceModel,
  sliceProfile,
} from "@/test-support/slicing";
import { boxSoup } from "@/test-support/meshes";
import type {
  FilamentSlot,
  ObjectOptions,
  SliceCatalog,
  SliceInput,
  SliceProfile,
  SlicingEngine,
} from "@/types/slicing";
import { Editor } from "../editor";
import { origin, atPose } from "../placement";
import { paletteSlot } from "../part-policy";
import english from "../messages/en.json";

const engine: SlicingEngine = {
  ...sliceEngine,
  capabilities: ["object_settings", "multicolor", "modifiers", "support_paint", "color_paint"],
};
const profile: SliceProfile = { ...sliceProfile, multicolor: true };
const other = {
  ...profile,
  id: "mini",
  machine: "Mini 0.4",
  machine_model: "Mini",
  multicolor: false,
};
const fine = { ...profile, id: "fine", process: "Fine", sha256: "5".repeat(64) };
const stored = [paletteSlot(profile, "#223344"), paletteSlot(profile, "#AA3344")];
const source = { name: "Panel.stl", positions: boxSoup([-10, -20, 0], [10, 20, 6]), file: null };
const tokens = {
  "--scene-build-object": "#4682B8",
  "--scene-build-x": "#BA6F51",
  "--scene-build-y": "#49AD8E",
  "--chart-2": "#B78A42",
};
const button = (name: string) => screen.getByRole("button", { name });
const tab = (name: string) => screen.getByRole("tab", { name });
const label = (name: string) => screen.getByLabelText(name);
const noop = () => {};

interface OpenOptions {
  legacy?: boolean;
  imported?: boolean;
  replay?: boolean;
  object?: ObjectOptions;
  slots?: FilamentSlot[];
  primaryFeed?: boolean;
  printers?: SliceCatalog["printers"];
}
function open(options: OpenOptions = {}) {
  const user = userEvent.setup();
  const provider = options.legacy ? sliceEngine : engine;
  const item = atPose(
    { ...source, ...(options.imported && { partIndex: 3 }) },
    { ...origin, ...options.object },
  );
  const restored = aSlice({ stage: "cancelled", result: null });
  restored.plan.engine = provider;
  restored.plan.profile = profile;
  restored.plan.configuration = {
    ...restored.plan.configuration,
    ...(options.slots && { filaments: options.slots }),
    ...(options.primaryFeed && { printer_id: 7, feed_id: "external:1", spool_id: 4 }),
    objects: [{ ...item.pose, source: 0 }],
    settings: { ...sliceDefaults, enable_support: true },
  };
  const replay = options.replay ? restored : null;
  const view = renderApp(
    <Editor
      text={(key, values) => formatMessage("en", english[key], values)}
      file={sliceFile}
      model={sliceModel}
      pieces={[{ number: 1, items: [item] }]}
      replay={replay}
      status={replay}
      engine={provider}
      engines={[provider]}
      catalogFailure={null}
      catalog={{
        ...sliceCatalog,
        printers: options.printers ?? sliceCatalog.printers,
        profiles: [profile, other, fine],
      }}
      imported={options.imported}
      onSelect={noop}
      onEngine={noop}
      openSlice={noop}
      back={noop}
      fresh={noop}
      retry={noop}
      error={null}
    />,
    {
      routes: {
        "POST /api/v1/slicing/validate": json({ plan: restored.plan, validation_token: "bound" }),
      },
    },
  );
  async function validate() {
    await user.click(button("Validate"));
    await screen.findByText("Configuration validated");
    const input: SliceInput = JSON.parse(String(view.requestsWithMethod("POST").at(-1)?.body));
    return input.configuration;
  }
  async function tools(name: string) {
    await user.click(button("Object tools"));
    await user.click(tab(name));
  }
  return { user, validate, tools };
}

beforeEach(() => {
  for (const [key, value] of Object.entries(tokens))
    document.documentElement.style.setProperty(key, value);
});
afterEach(() => {
  for (const key of Object.keys(tokens)) document.documentElement.style.removeProperty(key);
});

describe("Prepare inspector", () => {
  it("hides object tools on legacy engines", () => {
    open({ legacy: true });
    expect(screen.queryByRole("button", { name: "Object tools" })).toBeNull();
    expect(label("Wall loops")).toHaveValue(2);
  });
  it("submits object overrides without editing the plate", async () => {
    const { user, tools, validate } = open();
    await tools("Object");
    fireEvent.change(label("Wall loops"), { target: { value: "5" } });
    await user.click(button("Back to print settings"));
    expect(label("Wall loops")).toHaveValue(2);
    const input = await validate();
    expect(input.objects[0].overrides).toEqual({ wall_loops: 5 });
    expect(input.settings.wall_loops).toBe(2);
  });
  it("keeps one source selection in advanced mode", async () => {
    const { user, tools, validate } = open();
    await user.click(button("Duplicate"));
    await tools("Object");
    fireEvent.change(label("Wall loops"), { target: { value: "6" } });
    await user.click(screen.getByRole("button", { name: /1 · Panel.stl/ }));
    expect(label("Wall loops")).toHaveValue(2);
    const input = await validate();
    expect(input.objects.map((o) => o.overrides)).toEqual([undefined, { wall_loops: 6 }]);
  });
  it("restores support paint for review", async () => {
    const { user, tools, validate } = open({
      replay: true,
      object: { supports: [{ first: 3, last: 7, mode: "block" }] },
    });
    await tools("Paint");
    expect(screen.getByText("Painted faces · 5")).toBeVisible();
    await user.click(button("Clear paint"));
    expect(screen.getByText("Painted faces · 0")).toBeVisible();
    await user.click(button("Undo"));
    expect((await validate()).objects[0].supports).toEqual([{ first: 3, last: 7, mode: "block" }]);
  });
  it("prevents an extra STL in converted projects", () => {
    open({ imported: true });
    expect(screen.queryByRole("button", { name: "Add STL" })).toBeNull();
    expect(button("Duplicate")).toBeEnabled();
  });
});

describe("Filament palette", () => {
  it("opens the shared palette from the filament selector", async () => {
    const { user, validate } = open();
    await user.click(button("Manage filaments"));
    expect(tab("Filaments")).toHaveAttribute("aria-selected", "true");
    await user.click(button("Add filament"));
    await user.click(button("Back to print settings"));
    expect(button("Manage filaments · 2")).toBeEnabled();

    const configuration = await validate();
    expect(configuration.filaments).toHaveLength(2);
    expect(configuration.objects[0].filament ?? 1).toBe(1);
  });

  it("edits project filaments without reassigning the object", async () => {
    const { user, validate } = open({ replay: true, slots: stored, object: { filament: 2 } });
    await user.click(screen.getByRole("radio", { name: "Advanced" }));
    await user.click(tab("Multimaterial"));
    expect(screen.queryByRole("button", { name: "Use filament 1" })).toBeNull();
    fireEvent.change(label("Filament 2 color"), { target: { value: "#ff6644" } });
    await user.click(tab("Quality"));

    const configuration = await validate();
    expect(configuration.filaments?.map((item) => item.color)).toEqual(["#223344", "#FF6644"]);
    expect(configuration.objects[0].filament).toBe(2);
  });

  it("omits multicolor navigation on a single-material installation", async () => {
    const { user } = open({ legacy: true });
    await user.click(screen.getByRole("radio", { name: "Advanced" }));
    expect(screen.queryByRole("tab", { name: "Multimaterial" })).toBeNull();
    expect(screen.queryByRole("button", { name: /Manage filaments/ })).toBeNull();
  });
  it("assigns an extra filament to a single object", async () => {
    const { user, tools, validate } = open();
    await user.click(button("Duplicate"));
    await tools("Filaments");
    await user.click(button("Add filament"));
    fireEvent.change(label("Filament 2 color"), { target: { value: "#ff00bb" } });
    await user.click(button("Use filament 2"));
    const input = await validate();
    expect(input.filaments).toEqual([
      paletteSlot(profile, tokens["--scene-build-object"]),
      paletteSlot(profile, "#FF00BB"),
    ]);
    expect(input.objects.map((o) => o.filament)).toEqual([undefined, 2]);
  });
  it("limits the palette to four materials", async () => {
    const { user, tools } = open();
    await tools("Filaments");
    for (let i = 0; i < 3; i++) await user.click(button("Add filament"));
    expect(button("Add filament")).toBeDisabled();
    expect(label("Filament 4 color")).toBeEnabled();
    await user.click(button("Undo"));
    expect(button("Add filament")).toBeEnabled();
  });
  it("requires a new choice after a profile changes", async () => {
    const { user, tools, validate } = open({
      replay: true,
      slots: stored,
      object: { filament: 2 },
    });
    await user.selectOptions(label("Process"), "fine");
    expect(button("Slice plate")).toBeDisabled();
    await tools("Filaments");
    await user.selectOptions(label("Filament 2 preset"), "fine");
    expect(button("Slice plate")).toBeEnabled();
    expect((await validate()).filaments).toEqual(
      stored.map((item) => paletteSlot(fine, item.color)),
    );
  });
  it("prevents one physical spool from backing two colors", async () => {
    const slot = { ...stored[1], supply: { feed_id: "external:1", spool_id: 4 } };
    const { user, tools } = open({ replay: true, slots: [stored[0], slot], primaryFeed: true });
    expect(button("Slice plate")).toBeDisabled();
    await tools("Filaments");
    await user.selectOptions(label("Material cost · #AA3344"), "");
    expect(button("Slice plate")).toBeEnabled();
  });
  it("blocks a stale supply on an extra filament", async () => {
    const slot = { ...stored[1], supply: { feed_id: "external:1", spool_id: 77 } };
    const { user, tools } = open({ replay: true, slots: [stored[0], slot], primaryFeed: true });
    expect(button("Slice plate")).toBeDisabled();
    await tools("Filaments");
    expect(label("Material cost · #AA3344")).toHaveAttribute("aria-invalid", "true");
    await user.selectOptions(label("Material cost · #AA3344"), "profile:12");
    expect(button("Slice plate")).toBeEnabled();
  });
  it("allows clearing incompatible paint after a machine change", async () => {
    const { user, tools, validate } = open({
      replay: true,
      slots: stored,
      object: { colors: [{ first: 1, last: 6, filament: 2 }] },
    });
    await user.selectOptions(label("Printer"), "profile:Mini");
    expect(button("Slice plate")).toBeDisabled();
    await tools("Paint");
    expect(screen.getByText("Painted faces · 6")).toBeVisible();
    await user.click(button("Clear paint"));
    await user.click(tab("Filaments"));
    await user.click(button("Reset palette"));
    expect((await validate()).filaments).toBeUndefined();
  });
});

describe("Volumes", () => {
  it("edits a modifier from the inspector", async () => {
    const { user, tools, validate } = open();
    await tools("Modifiers");
    await user.click(button("Add volume"));
    const size = label("X size in mm");
    fireEvent.change(size, { target: { value: "13.4" } });
    fireEvent.blur(size);
    fireEvent.change(label("Sparse infill density"), { target: { value: "55" } });
    expect((await validate()).objects[0].modifiers).toEqual([
      {
        kind: "modifier",
        x: 0,
        y: 0,
        z: 3,
        width: 13.4,
        depth: 20,
        height: 3,
        overrides: { sparse_infill_density: 55 },
      },
    ]);
  });
  it("keeps support boxes inactive until supports are enabled", async () => {
    const { user, tools, validate } = open();
    await tools("Modifiers");
    await user.selectOptions(label("Volume type"), "support_blocker");
    await user.click(button("Add volume"));
    expect(button("Slice plate")).toBeDisabled();
    await user.click(button("Enable support"));
    const input = await validate();
    expect(input.objects[0].modifiers?.[0].kind).toBe("support_blocker");
    expect(input.settings.enable_support).toBe(true);
  });
  it("prevents an object deletion while a modifier is active", async () => {
    const { user, tools, validate } = open();
    await user.click(button("Duplicate"));
    await tools("Modifiers");
    await user.click(button("Add volume"));
    await user.keyboard("{Delete}");
    const input = await validate();
    expect(input.objects).toHaveLength(2);
    expect(input.objects[1].modifiers).toBeUndefined();
  });
});

describe("Changing printer supplies", () => {
  function openLoaded() {
    const saved = sliceCatalog.printers[0];
    const external = saved.feeds[0];
    const tray = { ...external, id: "ams:1", label: "Tray 1", spool_id: null, spool_name: null };
    const printers = [7, 8].map((id) => ({
      ...saved,
      id,
      name: "Printer " + id,
      feeds: [external, tray],
    }));
    const slots = [
      stored[0],
      { ...stored[1], supply: { feed_id: tray.id, spool_id: null } },
      { ...paletteSlot(profile, "#11AA44"), supply: { filament_profile_id: 12 } },
    ];
    return open({ replay: true, primaryFeed: true, slots, printers });
  }
  it("drops physical supplies when printers share tray names", async () => {
    const { user, validate, tools } = openLoaded();
    await user.selectOptions(label("Printer"), "printer:8");
    expect(label("Loaded spool")).toHaveValue("");
    await tools("Filaments");
    expect(label("Material cost · #AA3344")).toHaveValue("");
    expect(label("Material cost · #11AA44")).toHaveValue("profile:12");
    await user.click(button("Back to print settings"));
    const configuration = await validate();
    expect(configuration).toMatchObject({ printer_id: 8, feed_id: null, spool_id: null });
    expect(configuration.filaments?.[1]).toEqual(stored[1]);
    expect(configuration.filaments?.[2].supply).toEqual({ filament_profile_id: 12 });
  });
  it("keeps secondary feeds when changing the primary spool on the same printer", async () => {
    const { user, validate } = openLoaded();
    await user.selectOptions(label("Loaded spool"), "");
    const configuration = await validate();
    expect(configuration).toMatchObject({ printer_id: 7, feed_id: null, spool_id: null });
    expect(configuration.filaments?.[1].supply).toEqual({ feed_id: "ams:1", spool_id: null });
  });
});
