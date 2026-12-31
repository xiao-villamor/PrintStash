/*
 * The panel beside the plate of OrcaSlicer, driven as a person drives it.
 *
 * It answers one question before slicing: which settings worked for this part. The
 * plugin's half is in `backend/tests/unit/integrations/orcaslicer/test_desk.py`.
 */
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it } from "vitest";

import { closePage, missingTexts, openPage } from "../orcaslicer-pages";

interface Prints {
  completed: number;
  failed: number;
  cancelled: number;
}

interface Revision {
  file_id: number;
  revision_number: number;
  revision_label: string | null;
  revision_status: string | null;
  revision_notes: string | null;
  is_recommended: boolean;
  same_design: boolean;
  printer_model: string | null;
  nozzle_diameter_mm: number | null;
  layer_height_mm: number | null;
  infill_percent: number | null;
  wall_loops: number | null;
  support_material: boolean | null;
  nozzle_temperature_c: number | null;
  bed_temperature_c: number | null;
  material_type: string | null;
  material_brand: string | null;
  estimated_time_s: number | null;
  filament_weight_g: number | null;
  prints: Prints | null;
  has_project: boolean;
}

interface Model {
  id: number;
  name: string;
  collection_label: string | null;
  revision_count: number;
  prints: Prints | null;
  revisions: Revision[];
}

const REVISION: Revision = {
  file_id: 40,
  revision_number: 3,
  revision_label: "Strong",
  revision_status: "known_good",
  revision_notes: "Brim 5 mm",
  is_recommended: true,
  same_design: true,
  printer_model: "Voron 2.4",
  nozzle_diameter_mm: 0.4,
  layer_height_mm: 0.2,
  infill_percent: 0,
  wall_loops: 4,
  support_material: false,
  nozzle_temperature_c: 240,
  bed_temperature_c: 80,
  material_type: "PETG",
  material_brand: "Generic",
  estimated_time_s: 12_000,
  filament_weight_g: 31.25,
  prints: { completed: 6, failed: 1, cancelled: 0 },
  has_project: true,
};
const DRAFT: Revision = {
  ...REVISION,
  file_id: 41,
  revision_number: 4,
  revision_label: null,
  revision_status: "failed",
  revision_notes: null,
  is_recommended: false,
  same_design: false,
  prints: { completed: 0, failed: 0, cancelled: 1 },
  has_project: false,
};
const MODEL: Model = {
  id: 7,
  name: "Wall bracket",
  collection_label: "Workshop",
  revision_count: 2,
  prints: { completed: 7, failed: 3, cancelled: 0 },
  revisions: [REVISION, DRAFT],
};
const HOOK: Model = { ...MODEL, id: 8, name: "Desk hook", revisions: [], revision_count: 0 };

interface FoundModel {
  id: number;
  name: string;
  collection: string;
  gcodes: number;
  picture: string;
}

const FOUND: FoundModel = {
  id: 7,
  name: "Wall bracket",
  collection: "Workshop",
  gcodes: 2,
  picture: "",
};
const FOUND_HOOK: FoundModel = { ...FOUND, id: 8, name: "Desk hook", gcodes: 0 };

type Message =
  | {
      type: "plate";
      state: string;
      models?: Model[];
      ambiguous?: string[];
      not_found?: string[];
      problem?: string;
    }
  | { type: "note"; label: string; notes: string; saving?: boolean; tip?: boolean }
  | { type: "models"; query: string; items?: FoundModel[]; total?: number; problem?: string }
  | {
      type: "adding";
      id: number;
      state: string;
      problem?: string;
      files?: { id: number; name: string; size: number }[];
    }
  | { type: "opening"; id: number; state: string; problem?: string }
  | { type: "errand"; token: string };

function openPanel(...models: Model[]) {
  const page = openPage<Message>("panel.html");
  page.receive({ type: "note", label: "", notes: "", saving: true });
  page.receive({ type: "plate", state: "ready", models, ambiguous: [], not_found: [] });
  page.sent.mockClear();
  return page;
}

function openSearch(...items: FoundModel[]) {
  const page = openPanel();
  page.receive({ type: "plate", state: "empty" });
  page.receive({ type: "models", query: "", items, total: items.length });
  return page;
}

const search = () => screen.getByLabelText("Add from your library");
const addButton = (name: string) => screen.getByRole("button", { name: `Add to plate: ${name}` });
const setting = (name: string) => screen.getByText(name).nextElementSibling;

afterEach(closePage);

describe("plate", () => {
  it.each([
    { state: "empty", shown: "Add a part to see how it printed before." },
    { state: "loading", shown: "Looking in PrintStash…" },
  ])("says what it waits for: $state", ({ state, shown }) => {
    const { receive } = openPanel();

    receive({ type: "plate", state });

    expect(screen.getByText(shown)).toBeVisible();
  });

  it("offers to try again after a problem", async () => {
    const { sent, receive } = openPanel();
    receive({ type: "plate", state: "problem", problem: "unreachable" });

    await userEvent.click(screen.getByRole("button", { name: "Try again" }));

    expect(screen.getByText("PrintStash does not answer at this address.")).toBeVisible();
    expect(sent).toHaveBeenCalledExactlyOnceWith({ type: "retry" });
  });

  it("names the parts it does not know", () => {
    const { receive } = openPanel();

    receive({
      type: "plate",
      state: "ready",
      models: [MODEL],
      ambiguous: ["lid.stl"],
      not_found: ["cube.stl", "vase.stl"],
    });

    expect(screen.getByText("cube.stl, vase.stl")).toBeVisible();
    expect(screen.getByText("lid.stl")).toBeVisible();
  });

  it("returns from one model to the models of the plate", async () => {
    openPanel(MODEL, HOOK);

    await userEvent.click(screen.getByRole("button", { name: /Desk hook/ }));
    expect(screen.getByText("It has no G-code yet.")).toBeVisible();
    await userEvent.click(screen.getByRole("button", { name: "All parts" }));

    expect(screen.getByRole("button", { name: /Wall bracket/ })).toBeVisible();
  });

  it("answers an errand of the plugin", () => {
    const { sent, receive } = openPanel();

    receive({ type: "errand", token: "abc" });

    expect(sent).toHaveBeenCalledExactlyOnceWith({ type: "errand", token: "abc" });
  });
});

describe("search", () => {
  it("asks for the newest models when it opens", () => {
    const { sent } = openPage<Message>("panel.html");

    expect(sent).toHaveBeenCalledWith({ type: "models", query: "", count: 12 });
  });

  it("offers them while the plate is empty", async () => {
    const { sent } = openSearch(FOUND, FOUND_HOOK);

    await userEvent.click(addButton("Desk hook"));

    expect(sent).toHaveBeenLastCalledWith({ type: "add", id: 8, file: 0 });
  });

  it("gives way to the history of the plate", () => {
    const { receive } = openSearch(FOUND_HOOK);

    receive({ type: "plate", state: "ready", models: [MODEL], ambiguous: [], not_found: [] });

    expect(screen.getByRole("heading", { name: "Wall bracket" })).toBeVisible();
    expect(screen.queryByText("Desk hook")).toBeNull();
  });

  it("adds the first match with Enter", async () => {
    const { sent, receive } = openPanel(MODEL);
    await userEvent.type(search(), "hook");
    receive({ type: "models", query: "hook", items: [FOUND_HOOK, FOUND], total: 2 });

    await userEvent.type(search(), "{Enter}");

    expect(sent).toHaveBeenLastCalledWith({ type: "add", id: 8, file: 0 });
  });

  it("does not add a match of an older search with Enter", async () => {
    const { sent } = openSearch(FOUND);

    await userEvent.type(search(), "hook{Enter}");

    expect(sent).toHaveBeenLastCalledWith({ type: "models", query: "hook", count: 12 });
  });

  it("moves through the matches with the arrows", async () => {
    openSearch(FOUND, FOUND_HOOK);

    await userEvent.type(search(), "{ArrowDown}{ArrowDown}");
    expect(addButton("Desk hook")).toHaveFocus();
    await userEvent.keyboard("{ArrowUp}{ArrowUp}");

    expect(search()).toHaveFocus();
  });

  it("returns to the plate with Escape", async () => {
    openPanel(MODEL);
    await userEvent.type(search(), "hook");

    await userEvent.keyboard("{Escape}");

    expect(search()).toHaveValue("");
    expect(screen.getByRole("heading", { name: "Wall bracket" })).toBeVisible();
  });

  it("shows the model it added among those of the plate", async () => {
    const { receive } = openPanel(MODEL);
    await userEvent.type(search(), "hook");
    receive({ type: "adding", id: 8, state: "opened" });

    receive({
      type: "plate",
      state: "ready",
      models: [MODEL, HOOK],
      ambiguous: [],
      not_found: [],
    });

    expect(search()).toHaveValue("");
    expect(screen.getByRole("heading", { name: "Desk hook" })).toBeVisible();
  });

  it("adds the file chosen from a model with several", async () => {
    const { sent, receive } = openSearch(FOUND);
    const files = [
      { id: 1, name: "body.stl", size: 2048 },
      { id: 2, name: "lid.stl", size: 2048 },
    ];
    receive({ type: "adding", id: 7, state: "choose", files });
    expect(screen.getByRole("button", { name: /body\.stl/ })).toHaveFocus();

    await userEvent.click(screen.getByRole("button", { name: /lid\.stl/ }));

    expect(sent).toHaveBeenLastCalledWith({ type: "add", id: 7, file: 2 });
    expect(screen.queryByRole("button", { name: /body\.stl/ })).toBeNull();
  });

  it("says why a model was not added", () => {
    const { receive } = openSearch(FOUND);

    receive({ type: "adding", id: 7, state: "failed", problem: "gone" });

    expect(within(addButton("Wall bracket")).getByRole("status")).toHaveTextContent(
      "It is no longer in PrintStash.",
    );
  });

  it("explains a second window of OrcaSlicer until the next search", async () => {
    const { receive } = openPanel(MODEL);
    receive({ type: "adding", id: 7, state: "second_window" });
    expect(screen.getByText(/OrcaSlicer opened it in another window/)).toBeVisible();

    await userEvent.type(search(), "h");

    expect(screen.queryByText(/OrcaSlicer opened it in another window/)).toBeNull();
  });

  it("explains the questions of OrcaSlicer until dismissed", async () => {
    const { sent, receive } = openPanel(MODEL);
    receive({ type: "note", label: "", notes: "", tip: true });
    expect(screen.getByText(/OrcaSlicer asks before it opens each file/)).not.toBeVisible();
    receive({ type: "adding", id: 7, state: "opened" });
    expect(screen.getByText(/OrcaSlicer asks before it opens each file/)).toBeVisible();

    await userEvent.click(screen.getByRole("button", { name: "Dismiss" }));

    expect(sent).toHaveBeenLastCalledWith({ type: "tip" });
    expect(screen.getByText(/OrcaSlicer asks before it opens each file/)).not.toBeVisible();
  });

  it("asks again after a failure", async () => {
    const { sent, receive } = openSearch();
    receive({ type: "models", query: "", problem: "unreachable" });

    await userEvent.click(screen.getByRole("button", { name: "Try again" }));

    expect(sent).toHaveBeenLastCalledWith({ type: "models", query: "", count: 12 });
  });
});

describe("revision", () => {
  it("shows the most useful one with its settings", () => {
    openPanel(MODEL);

    expect(screen.getByRole("heading", { name: "Revision 3: Strong" })).toBeVisible();
    expect(screen.getByText("Recommended")).toBeVisible();
    expect(screen.getByText("6 good · 1 failed")).toBeVisible();
    expect(setting("Material")).toHaveTextContent("Generic PETG");
    expect(setting("Layer height")).toHaveTextContent("0.2 mm");
    expect(setting("Infill")).toHaveTextContent("0%");
    expect(setting("Supports")).toHaveTextContent("No");
    expect(setting("Nozzle / bed")).toHaveTextContent("240 °C / 80 °C");
    expect(setting("Time")).toHaveTextContent("3 hr 20 min");
    expect(screen.getByText("Brim 5 mm")).toBeVisible();
  });

  it("leaves out what the G-code did not say", () => {
    const silent = { ...REVISION, layer_height_mm: null, wall_loops: null, estimated_time_s: null };
    openPanel({ ...MODEL, revisions: [silent] });

    expect(screen.queryByText("Layer height")).toBeNull();
    expect(screen.queryByText("Walls")).toBeNull();
    expect(screen.queryByText("Time")).toBeNull();
  });

  it("shows no counts to people who may not see them", () => {
    openPanel({ ...MODEL, prints: null, revisions: [{ ...REVISION, prints: null }] });

    expect(screen.queryByText(/\d (good|failed)|Not printed/)).toBeNull();
  });

  it("changes to the one the user picks", async () => {
    openPanel(MODEL);

    await userEvent.click(screen.getByRole("button", { name: /^Revision 4/ }));

    const card = screen.getByRole("heading", { name: "Revision 4" }).closest("section")!;
    expect(within(card).getByText("Failed")).toBeVisible();
    expect(within(card).getByText("Other design version")).toBeVisible();
    expect(within(card).getByText("Not printed yet")).toBeVisible();
    expect(within(card).queryByRole("button", { name: "Open project" })).toBeNull();
  });

  it("stays on it when the plate is looked up again", async () => {
    const { receive } = openPanel(MODEL);
    await userEvent.click(screen.getByRole("button", { name: /^Revision 4/ }));

    receive({ type: "plate", state: "ready", models: [MODEL], ambiguous: [], not_found: [] });

    expect(screen.getByRole("heading", { name: "Revision 4" })).toBeVisible();
  });

  it("opens its project", async () => {
    const { sent } = openPanel(MODEL);

    await userEvent.click(screen.getByRole("button", { name: "Open project" }));

    expect(sent).toHaveBeenCalledExactlyOnceWith({
      type: "project",
      id: 40,
      name: "Revision 3 Strong",
    });
    expect(screen.getByRole("button", { name: "Opening…" })).toBeDisabled();
  });

  it("explains a project that did not open", () => {
    const { receive } = openPanel(MODEL);

    receive({ type: "opening", id: 40, state: "failed", problem: "not_allowed" });

    expect(screen.getByRole("status")).toHaveTextContent(
      "OrcaSlicer needs your permission to open the file.",
    );
  });

  it("leads to the model in PrintStash", async () => {
    const { sent } = openPanel(MODEL);

    await userEvent.click(screen.getByRole("button", { name: "View in PrintStash" }));

    expect(sent).toHaveBeenCalledExactlyOnceWith({ type: "view", id: 7 });
  });
});

describe("note", () => {
  it("tells the plugin what was typed", async () => {
    const { sent } = openPanel();

    await userEvent.type(screen.getByLabelText("Label"), "S");
    await userEvent.type(screen.getByLabelText("Notes"), "B");

    expect(sent).toHaveBeenLastCalledWith({ type: "note", label: "S", notes: "B" });
  });

  it("is empty again once a G-code took it", async () => {
    const { receive } = openPanel();
    const label = screen.getByLabelText<HTMLInputElement>("Label");
    await userEvent.type(label, "Strong");

    receive({ type: "note", label: "", notes: "" });

    expect(label.value).toBe("");
  });

  it("is hidden while no G-code is saved", () => {
    const { receive } = openPanel();

    receive({ type: "note", label: "", notes: "", saving: false });

    expect(screen.getByLabelText("Label")).not.toBeVisible();
  });
});

describe("texts", () => {
  it("names only texts that exist", () => {
    expect(missingTexts("panel.html")).toEqual([]);
  });
});
