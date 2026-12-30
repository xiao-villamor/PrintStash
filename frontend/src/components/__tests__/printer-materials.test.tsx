/*
 * What is loaded in a printer right now, and who says so.
 *
 * A slot's *source* is the whole design: a Bambu AMS reports its own slots, and
 * so does Moonraker-with-Spoolman. Those are observations, not settings, and
 * editing one here would produce a value the printer overwrites on its next
 * report — with the user never told why their change reverted. Only `manual`
 * slots are editable, and that boundary is what these tests hold.
 *
 * The save carries the timestamp the page loaded, so a printer that reported new
 * state in between is not silently overwritten by a form built before it. That
 * is the difference between "save my edit" and "discard whatever happened while
 * I had this open".
 *
 * Colour and material are what the fleet view matches a job against, so an empty
 * field has to mean "unknown" rather than an empty string that reads as a real
 * material named nothing.
 */

import "@testing-library/jest-dom/vitest";
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { PrinterMaterials } from "@/components/printer-materials";
import { printerMaterialsKey } from "@/features/printers/materials";
import { queryKeys } from "@/lib/query-client";
import { aPrinter, aSpool } from "@/test-support/factories";
import { json, renderApp, type RenderAppOptions } from "@/test-support/render";
import type { MaterialSlotRead, MaterialToolRead, PrinterMaterialStateRead } from "@/types";

const FROZEN_NOW = "2026-01-01T00:00:00Z";

function aTool(over: Partial<MaterialToolRead> = {}): MaterialToolRead {
  return {
    tool_key: "tool0",
    label: "Tool 0",
    nozzle_diameter_mm: 0.4,
    source: "manual",
    observed_at: null,
    stale: false,
    ...over,
  };
}

function aSlot(over: Partial<MaterialSlotRead> = {}): MaterialSlotRead {
  return {
    slot_key: "slot0",
    label: "Slot 1",
    tool_key: "tool0",
    state: "loaded",
    presence_basis: "declared",
    source: "manual",
    confidence: "operator_set",
    material_type: "PLA",
    material_brand: "Prusament",
    color_hex: "#ff8800",
    spool_id: null,
    spool_name: null,
    spool_filament_id: null,
    observed_at: null,
    stale: false,
    ...over,
  };
}

function materialState(over: Partial<PrinterMaterialStateRead> = {}): PrinterMaterialStateRead {
  return {
    printer_id: 4,
    updated_at: FROZEN_NOW,
    provider_sync_enabled: false,
    tools: [aTool()],
    slots: [aSlot()],
    ...over,
  };
}

async function editFeed() {
  await userEvent.click(await screen.findByRole("button", { name: "Edit" }));
  return screen.findByRole("textbox", { name: "Material type" });
}

function saveFeed() {
  return userEvent.click(
    within(screen.getByRole("dialog", { name: /manual feed/i })).getByRole("button", {
      name: "Save state",
    }),
  );
}

function trackedSpoolTrigger() {
  return screen.getByRole("button", { name: "Tracked spool" });
}

async function openTrackedSpools() {
  await userEvent.click(trackedSpoolTrigger());
}

async function selectTrackedSpool(id: number | null) {
  await openTrackedSpools();
  const choice = id === null ? "No tracked spool" : new RegExp(`^#${id} ·`);
  await userEvent.click(await screen.findByRole("option", { name: choice }));
}

function renderMaterials(
  options: RenderAppOptions & {
    state?: PrinterMaterialStateRead;
    spoolman?: boolean;
    /** Read the spool list through `routes` instead of starting with an empty one. */
    readSpools?: boolean;
  } = {},
) {
  const {
    state = materialState(),
    spoolman = false,
    readSpools = false,
    seed = [],
    routes = {},
    ...rest
  } = options;
  const spools: [readonly unknown[], unknown][] = readSpools ? [] : [[queryKeys.spools, []]];
  return renderApp(<PrinterMaterials printer={aPrinter({ id: 4, name: "Voron" })} />, {
    seed: [
      [queryKeys.spoolmanStatus, { enabled: spoolman, url: null, reachable: spoolman }],
      ...spools,
      ...seed,
    ],
    routes: {
      "GET /api/v1/printers/4/material-state": json(state),
      // Only the *manual* half is writable, and the path says so.
      "PUT /api/v1/printers/4/material-state/manual": json(state),
      "GET /api/v1/spoolman/status": json({ enabled: spoolman, url: null, reachable: spoolman }),
      "GET /api/v1/spoolman/spools": json([]),
      ...routes,
    },
    ...rest,
  });
}

beforeEach(() => {
  window.localStorage.clear();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("PrinterMaterials", () => {
  describe("what it shows", () => {
    it("lists the printer's slots", async () => {
      renderMaterials();

      expect(await screen.findByRole("heading", { name: "Slot 1" })).toBeInTheDocument();
    });

    it("shows the material loaded in a slot", async () => {
      renderMaterials();

      expect(await screen.findByText(/Manual feed · Loaded · PLA/)).toBeInTheDocument();
    });

    it.each([
      ["12:00:00Z", "12:00:00.500000Z", "Side"],
      ["12:00:00.000002", "14:00:00.000001+02:00", "Slot 1"],
    ])("orders manual receipts by instant from %s to %s", async (before, after, label) => {
      const state = materialState({ updated_at: `2026-01-02T${before}` });
      const saved = materialState({
        updated_at: `2026-01-02T${after}`,
        slots: [aSlot({ label: "Side" })],
      });
      const { client, requestsWithMethod } = renderMaterials({
        state,
        routes: { "PUT /api/v1/printers/4/material-state/manual": json(saved) },
      });
      await editFeed();
      const input = screen.getByRole("textbox", { name: "Feed label" });
      await userEvent.clear(input);
      await userEvent.type(input, "Side");
      await saveFeed();
      expect(requestsWithMethod("PUT")).toHaveLength(1);
      expect(client.getQueryData(printerMaterialsKey(4))).toEqual(label === "Side" ? saved : state);
    });

    it("keeps the manual observation time visible after a label edit", async () => {
      const observed_at = "2026-01-01T04:30:00";
      const state = materialState({ slots: [aSlot({ observed_at })] });
      const saved = materialState({
        updated_at: "2026-01-02T05:30:00",
        slots: [aSlot({ label: "Side", observed_at })],
      });
      renderMaterials({
        state,
        routes: { "PUT /api/v1/printers/4/material-state/manual": json(saved) },
      });
      const stamp = new Date(observed_at + "Z");
      const time = () => screen.getByText(stamp.toLocaleString("en"), { selector: "time" });
      await editFeed();
      expect(time()).toHaveAttribute("datetime", stamp.toISOString());
      const label = screen.getByRole("textbox", { name: "Feed label" });
      await userEvent.clear(label);
      await userEvent.type(label, "Side");
      await saveFeed();
      expect(await screen.findByRole("heading", { name: "Side" })).toBeVisible();
      expect(time()).toHaveAttribute("datetime", stamp.toISOString());
    });

    it.each([null, "invalid"])(
      "marks the manual observation time unknown for %s",
      async (observed_at) => {
        renderMaterials({ state: materialState({ slots: [aSlot({ observed_at })] }) });
        const row = await screen.findByText(/Manual feed · Loaded · PLA/);
        expect(row).toHaveTextContent("Observation time unknown");
      },
    );

    it("shows the tool's nozzle diameter", async () => {
      renderMaterials();

      expect(await screen.findByDisplayValue("0.4")).toBeInTheDocument();
    });
  });

  describe("manual feed dialogs", () => {
    it("discards canceled material edits", async () => {
      const view = renderMaterials();
      const material = await editFeed();
      await userEvent.clear(material);
      await userEvent.type(material, "PETG");
      await userEvent.click(
        within(screen.getByRole("dialog")).getByRole("button", { name: "Cancel" }),
      );
      expect(await screen.findByText(/Manual feed · Loaded · PLA/)).toBeVisible();
      expect(view.requestsWithMethod("PUT")).toHaveLength(0);
    });
    it("keeps an unrecorded color null when saving another field", async () => {
      const view = renderMaterials({
        state: materialState({ slots: [aSlot({ color_hex: null })] }),
      });
      const material = await editFeed();
      await userEvent.clear(material);
      await userEvent.type(material, "PETG");
      await saveFeed();
      await waitFor(() =>
        expect(JSON.parse(view.requestsWithMethod("PUT").at(-1)?.body ?? "{}")).toMatchObject({
          slots: [expect.objectContaining({ color_hex: null, material_type: "PETG" })],
        }),
      );
    });
    it.each([
      [[], 0],
      [[aSlot()], 1],
    ])("explains choosing a spool only beside a feed", async (slots, shown) => {
      renderMaterials({ state: materialState({ slots }) });

      expect(await screen.findByLabelText("Tool 0 nozzle diameter (mm)")).toBeVisible();
      expect(screen.queryAllByText(/^Choosing a spool does not mark it as loaded/)).toHaveLength(
        shown,
      );
    });
    it("waits for explicit loaded-feed confirmation", async () => {
      const view = renderMaterials({
        state: materialState({ slots: [aSlot({ state: "unknown" })] }),
      });
      await userEvent.click(await screen.findByRole("button", { name: "Set as loaded" }));
      expect(view.requestsWithMethod("PUT")).toHaveLength(0);
      await userEvent.click(screen.getByRole("button", { name: "Confirm loaded feed" }));
      await waitFor(() =>
        expect(JSON.parse(view.requestsWithMethod("PUT").at(-1)?.body ?? "{}")).toMatchObject({
          slots: [expect.objectContaining({ state: "loaded" })],
        }),
      );
    });

    it("requires material to be entered again after a feed was saved empty", async () => {
      const empty = materialState({
        slots: [
          aSlot({ state: "empty", material_type: null, material_brand: null, color_hex: null }),
        ],
      });
      const { requestsWithMethod } = renderMaterials({
        routes: { "PUT /api/v1/printers/4/material-state/manual": json(empty) },
      });
      await editFeed();
      await userEvent.selectOptions(screen.getByRole("combobox", { name: "State" }), "empty");
      await saveFeed();
      await userEvent.click(await screen.findByRole("button", { name: "Set as loaded" }));

      const editor = await screen.findByRole("dialog", { name: "Edit manual feed" });
      const material = within(editor).getByRole("textbox", { name: "Material type" });
      expect(material).toHaveValue("");
      expect(within(editor).getByRole("button", { name: "Save state" })).toBeDisabled();
      expect(requestsWithMethod("PUT")).toHaveLength(1);
    });

    it("keeps a saved manual fallback when the receipt shows its provider slot instead", async () => {
      const provider = materialState({
        slots: [
          aSlot({ source: "bambu_ams", confidence: "provider_reported", material_type: "ABS" }),
        ],
      });
      const { requestsWithMethod } = renderMaterials({
        routes: { "PUT /api/v1/printers/4/material-state/manual": json(provider) },
      });
      const type = await editFeed();
      await userEvent.clear(type);
      await userEvent.type(type, "PETG");
      await saveFeed();
      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

      await userEvent.click(screen.getByRole("button", { name: "Save state" }));
      await waitFor(() => expect(requestsWithMethod("PUT")).toHaveLength(2));
      const saved = JSON.parse(requestsWithMethod("PUT").at(-1)?.body ?? "{}");
      expect(saved.slots).toEqual([]);
      expect(await screen.findByText(/Manual feed · Loaded · PETG/)).toBeVisible();
    });
  });

  describe("who owns a slot", () => {
    it("offers no editing for a slot the printer reports itself", async () => {
      // Editing an AMS-reported slot produces a value the printer overwrites on
      // its next report, with the user never told why it reverted.
      renderMaterials({
        state: materialState({
          slots: [aSlot({ source: "bambu_ams", confidence: "provider_reported" })],
        }),
      });

      await screen.findByRole("heading", { name: "Slot 1" });
      expect(screen.queryByRole("button", { name: "Edit" })).not.toBeInTheDocument();
    });

    const moonrakerSlot = aSlot({
      source: "moonraker_spoolman",
      confidence: "externally_tracked",
      material_type: "Unrelated PETG",
      spool_id: 7,
      spool_name: "Untrusted label",
      spool_filament_id: 70,
      observed_at: "2026-01-01T04:30:00",
    });

    it("keeps the Moonraker reference read-only", async () => {
      const external = { ...moonrakerSlot, external_spool_id: 7 };
      renderMaterials({
        state: materialState({
          slots: [aSlot({ label: "Manual Tool 0" }), external],
        }),
      });

      const report = await screen.findByText("Moonraker reported Spoolman #7 (unverified)");
      expect(report.parentElement).toHaveTextContent(
        new Date("2026-01-01T04:30:00Z").toLocaleString("en"),
      );
      expect(report.parentElement).not.toHaveTextContent(/Unrelated PETG|Untrusted label|Loaded/);
      expect(screen.getAllByRole("button", { name: "Edit" })).toHaveLength(1);
    });

    it("lists QIDI Box occupancy read-only with FilaMan's number", async () => {
      const box = (position: number, over: Partial<MaterialSlotRead>) =>
        aSlot({
          slot_key: `qidi_box:0:${position}`,
          label: `Box 1 slot ${position}`,
          tool_key: null,
          source: "qidi_box",
          confidence: "provider_reported",
          material_type: null,
          material_brand: null,
          color_hex: null,
          ...over,
        });
      renderMaterials({
        state: materialState({
          slots: [
            box(1, { state: "loaded", external_spool_id: 7 }),
            box(2, { state: "empty", external_spool_id: null }),
          ],
        }),
      });

      const loaded = await screen.findByRole("heading", { name: "Box 1 slot 1" });
      expect(loaded.parentElement).toHaveTextContent(
        "Reported by the printer · Unknown · Loaded · FilaMan #7 (unverified)",
      );
      const empty = screen.getByRole("heading", { name: "Box 1 slot 2" });
      expect(empty.parentElement).toHaveTextContent("Reported by the printer · Empty");
      expect(empty.parentElement).not.toHaveTextContent("FilaMan");
      expect(screen.queryByRole("button", { name: "Edit" })).not.toBeInTheDocument();
    });

    it("lists CFS material read-only", async () => {
      renderMaterials({
        state: materialState({
          slots: [
            aSlot({
              slot_key: "creality_cfs:1:A",
              label: "CFS 1 slot A",
              tool_key: null,
              source: "creality_cfs",
              confidence: "provider_reported",
              state: "loaded",
              material_type: "PLA",
              material_brand: null,
            }),
          ],
        }),
      });

      const slot = await screen.findByRole("heading", { name: "CFS 1 slot A" });
      expect(slot.parentElement).toHaveTextContent("Reported by the printer · PLA · Loaded");
      expect(screen.queryByRole("button", { name: "Edit" })).not.toBeInTheDocument();
    });

    it.each([null, undefined])(
      "omits a Moonraker row without a reported number (%s)",
      async (number) => {
        const external = { ...moonrakerSlot, external_spool_id: number };
        renderMaterials({ state: materialState({ slots: [external] }) });

        await screen.findByRole("button", { name: "Save state" });
        expect(screen.queryByText("Slot 1")).not.toBeInTheDocument();
        expect(
          screen.queryByText(/Unrelated PETG|Untrusted label|Moonraker reported/),
        ).not.toBeInTheDocument();
      },
    );
  });

  describe("saving what the operator set", () => {
    it("sends the material the user typed", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderMaterials();
      const material = await editFeed();

      await user.clear(material);
      await user.type(material, "PETG");
      await saveFeed();

      await waitFor(() =>
        expect(JSON.parse(requestsWithMethod("PUT").at(-1)?.body ?? "{}")).toMatchObject({
          slots: [expect.objectContaining({ material_type: "PETG" })],
        }),
      );
    });

    it("carries the state it was built from", async () => {
      // A printer that reported new state in between must not be silently
      // overwritten by a form built before it.
      const user = userEvent.setup();
      const { requestsWithMethod } = renderMaterials();
      await screen.findByRole("heading", { name: "Slot 1" });

      await user.click(screen.getByRole("button", { name: "Save state" }));

      await waitFor(() =>
        expect(JSON.parse(requestsWithMethod("PUT").at(-1)?.body ?? "{}")).toMatchObject({
          expected_updated_at: FROZEN_NOW,
        }),
      );
    });

    it("sends only the edited feed", async () => {
      const { requestsWithMethod } = renderMaterials({
        state: materialState({
          slots: [
            aSlot(),
            aSlot({
              slot_key: "legacy",
              label: "Legacy feed",
              spool_name: "Legacy PETG",
              spool_filament_id: 4,
            }),
          ],
        }),
        routes: {
          "PUT /api/v1/printers/4/material-state/manual": json(materialState({ slots: [] })),
        },
      });
      const edits = await screen.findAllByRole("button", { name: "Edit" });
      await userEvent.click(edits[0]);
      await saveFeed();
      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
      expect(JSON.parse(requestsWithMethod("PUT").at(-1)?.body ?? "{}")).toMatchObject({
        mode: "merge",
        expected_updated_at: FROZEN_NOW,
        tools: [],
        slots: [{ slot_key: "slot0", tool_key: "tool0" }],
      });
      expect(screen.getByRole("heading", { name: "Legacy feed" })).toBeVisible();
    });

    it.each(["tool1", null])("preserves the edited feed's %s link", async (toolKey) => {
      const { requestsWithMethod } = renderMaterials({
        state: materialState({
          tools: [aTool(), aTool({ tool_key: "tool1", nozzle_diameter_mm: 0.6 })],
          slots: [aSlot({ tool_key: toolKey, spool_name: "Legacy PETG", spool_filament_id: 4 })],
        }),
      });
      await editFeed();
      await saveFeed();
      expect(JSON.parse(requestsWithMethod("PUT").at(-1)?.body ?? "{}")).toMatchObject({
        slots: [
          { tool_key: toolKey, spool_id: null, spool_name: "Legacy PETG", spool_filament_id: 4 },
        ],
      });
    });

    it("removes only explicitly removed feeds", async () => {
      const { requestsWithMethod } = renderMaterials({
        state: materialState({
          slots: [
            aSlot({ slot_key: "manual0", label: "Provider feed", source: "bambu_ams" }),
            aSlot({ slot_key: "manual1", label: "Removed feed" }),
          ],
        }),
      });
      await userEvent.click(await screen.findByRole("button", { name: "Remove" }));
      await userEvent.click(screen.getByRole("button", { name: "Add feed" }));
      await saveFeed();
      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
      expect(JSON.parse(requestsWithMethod("PUT").at(-1)?.body ?? "{}")).toMatchObject({
        removed_slot_keys: ["manual1"],
        slots: [{ slot_key: "manual2", tool_key: "tool0" }],
      });

      await userEvent.click(screen.getByRole("button", { name: "Save state" }));
      expect(JSON.parse(requestsWithMethod("PUT").at(-1)?.body ?? "{}")).toMatchObject({
        removed_slot_keys: [],
      });
    });

    it("saves the nozzle without resending the visible manual label", async () => {
      const { requestsWithMethod } = renderMaterials({
        state: materialState({ tools: [aTool({ label: "Left nozzle" })] }),
      });
      const nozzle = await screen.findByRole("spinbutton");
      await userEvent.clear(nozzle);
      await userEvent.type(nozzle, "0.6");
      await userEvent.click(screen.getByRole("button", { name: "Save state" }));
      const payload = JSON.parse(requestsWithMethod("PUT").at(-1)?.body ?? "{}");
      expect(payload.tools).toEqual([{ tool_key: "tool0", nozzle_diameter_mm: 0.6 }]);
      expect(payload.slots).toEqual([]);
    });

    it("sends no material for a feed recorded empty", async () => {
      // An empty string reads downstream as a real material named nothing.
      const user = userEvent.setup();
      const { requestsWithMethod } = renderMaterials();
      const material = await editFeed();

      await user.clear(material);
      await user.selectOptions(screen.getByRole("combobox", { name: "State" }), "empty");
      await saveFeed();

      await waitFor(() =>
        expect(JSON.parse(requestsWithMethod("PUT").at(-1)?.body ?? "{}")).toMatchObject({
          slots: [expect.objectContaining({ material_type: null })],
        }),
      );
    });
  });

  describe("with Spoolman available", () => {
    const target = `spoolman-target-e${"a".repeat(32)}-v2`;
    const replacement = aSpool({
      id: 7,
      filament_id: 48,
      filament_name: "Replacement PETG",
      material: "PETG",
      location: "Shelf B",
      selection_target: target,
    });

    it("keeps a recorded spool when the current catalog reuses its ID", async () => {
      const { requestsWithMethod } = renderMaterials({
        state: materialState({
          slots: [aSlot({ spool_id: 7, spool_name: "Recorded PLA", spool_filament_id: 12 })],
        }),
        spoolman: true,
        seed: [[queryKeys.spools, [replacement]]],
      });

      await editFeed();
      await saveFeed();

      await waitFor(() =>
        expect(JSON.parse(requestsWithMethod("PUT").at(-1)?.body ?? "{}")).toMatchObject({
          slots: [
            expect.objectContaining({
              spool_id: 7,
              spool_name: "Recorded PLA",
              spool_filament_id: 12,
            }),
          ],
        }),
      );
      expect(
        await screen.findByText(/Manual feed · Loaded · PLA.*#7 · Recorded PLA/),
      ).toBeVisible();
      expect(screen.queryByText(/Replacement PETG/)).toBeNull();
    });

    it("requires material to be entered before marking an unverified feed as loaded", async () => {
      const { requestsWithMethod } = renderMaterials({
        state: materialState({
          slots: [
            aSlot({
              state: "unknown",
              material_type: null,
              spool_id: 7,
              spool_name: "Recorded PLA",
            }),
          ],
        }),
        spoolman: true,
        seed: [[queryKeys.spools, [replacement]]],
      });

      await userEvent.click(await screen.findByRole("button", { name: "Set as loaded" }));

      const editor = await screen.findByRole("dialog", { name: "Edit manual feed" });
      expect(within(editor).getByRole("combobox", { name: "State" })).toHaveValue("loaded");
      expect(within(editor).getByRole("textbox", { name: "Material type" })).toHaveValue("");
      expect(within(editor).getByRole("button", { name: "Save state" })).toBeDisabled();
      expect(requestsWithMethod("PUT")).toHaveLength(0);
    });

    it("supplies missing material from an explicitly chosen catalog spool", async () => {
      const { requestsWithMethod } = renderMaterials({
        state: materialState({
          slots: [aSlot({ state: "unknown", material_type: null, spool_id: 7 })],
        }),
        spoolman: true,
        seed: [[queryKeys.spools, [{ ...replacement, id: 8, location: "Shelf C" }, replacement]]],
      });
      await userEvent.click(await screen.findByRole("button", { name: "Set as loaded" }));
      await openTrackedSpools();
      expect(screen.getByRole("option", { name: /#8 · Replacement PETG.*Shelf C/ })).toBeVisible();
      expect(screen.getByRole("option", { name: /#7 · Replacement PETG.*Shelf B/ })).toBeVisible();
      await userEvent.click(screen.getByRole("option", { name: /^#7 ·/ }));
      await saveFeed();

      await waitFor(() =>
        expect(JSON.parse(requestsWithMethod("PUT").at(-1)?.body ?? "{}")).toMatchObject({
          slots: [
            expect.objectContaining({
              state: "loaded",
              material_type: "PETG",
              spool_id: 7,
              spool_name: "Replacement PETG",
              spool_filament_id: 48,
              spool_selection_target: target,
            }),
          ],
        }),
      );
    });

    it("saves a spool without consuming the nozzle draft", async () => {
      const { requestsWithMethod } = renderMaterials({
        state: materialState({
          tools: [aTool({ source: "bambu_ams", label: "Provider nozzle" })],
          slots: [aSlot({ state: "unknown", material_type: null })],
        }),
        spoolman: true,
        seed: [[queryKeys.spools, [replacement]]],
      });
      const nozzle = await screen.findByRole("spinbutton");
      await userEvent.clear(nozzle);
      await userEvent.type(nozzle, "0.6");
      await editFeed();
      await selectTrackedSpool(7);
      await saveFeed();
      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
      expect(JSON.parse(requestsWithMethod("PUT").at(-1)?.body ?? "{}")).toMatchObject({
        mode: "merge",
        tools: [],
        slots: [{ spool_selection_target: target }],
      });
      expect(nozzle).toHaveValue(0.6);

      await userEvent.click(screen.getByRole("button", { name: "Save state" }));
      expect(JSON.parse(requestsWithMethod("PUT").at(-1)?.body ?? "{}").tools).toEqual([
        { tool_key: "tool0", nozzle_diameter_mm: 0.6 },
      ]);
    });

    it("updates only the untouched automatic fields when replacing a draft spool", async () => {
      const { requestsWithMethod } = renderMaterials({
        state: materialState({
          slots: [
            aSlot({ state: "unknown", material_type: null, material_brand: null, color_hex: null }),
          ],
        }),
        spoolman: true,
        seed: [
          [
            queryKeys.spools,
            [
              replacement,
              aSpool({
                id: 8,
                material: "ABS",
                vendor_name: "Other brand",
                color_hex: "0000FF",
                selection_target: target,
              }),
            ],
          ],
        ],
      });
      await userEvent.click(await screen.findByRole("button", { name: "Set as loaded" }));
      await selectTrackedSpool(7);
      const brand = screen.getByRole("textbox", { name: "Brand" });
      await userEvent.clear(brand);
      await userEvent.type(brand, "Operator brand");
      await selectTrackedSpool(8);
      expect(screen.getByRole("textbox", { name: "Material type" })).toHaveValue("ABS");
      expect(brand).toHaveValue("Operator brand");
      expect(screen.getByLabelText("Color")).toHaveValue("#0000ff");
      await selectTrackedSpool(null);
      expect(screen.getByRole("textbox", { name: "Material type" })).toHaveValue("");
      expect(brand).toHaveValue("Operator brand");
      expect(requestsWithMethod("PUT")).toHaveLength(0);
    });

    it("refuses an unsaved spool after its catalog target changes", async () => {
      const { client, requestsWithMethod } = renderMaterials({
        spoolman: true,
        seed: [[queryKeys.spools, [replacement]]],
      });
      await editFeed();
      await selectTrackedSpool(7);
      act(() =>
        client.setQueryData(queryKeys.spools, [
          aSpool({ id: 7, selection_target: `spoolman-target-e${"b".repeat(32)}-v1` }),
        ]),
      );

      const editor = screen.getByRole("dialog", { name: "Edit manual feed" });
      expect(
        await within(editor).findByRole("button", { name: "Clear spool selection" }),
      ).toBeVisible();
      expect(within(editor).getByRole("button", { name: "Save state" })).toBeDisabled();
      expect(within(editor).queryByText(/Replacement PETG/)).toBeNull();
      expect(requestsWithMethod("PUT")).toHaveLength(0);
    });

    it("restores the recorded spool after a same-ID catalog choice is rejected", async () => {
      const state = materialState({
        slots: [aSlot({ spool_id: 7, spool_name: "Earlier PLA", spool_filament_id: 12 })],
      });
      const { client, requestsWithMethod } = renderMaterials({
        state,
        spoolman: true,
        seed: [[queryKeys.spools, [replacement]]],
      });
      await editFeed();
      expect(trackedSpoolTrigger()).toHaveTextContent("Recorded: #7 · Earlier PLA");
      await selectTrackedSpool(7);
      act(() => client.setQueryData(queryKeys.spools, []));
      expect(await screen.findByRole("button", { name: "Clear spool selection" })).toBeVisible();
      await openTrackedSpools();
      await userEvent.click(screen.getByRole("button", { name: "Recorded: #7 · Earlier PLA" }));
      expect(trackedSpoolTrigger()).toHaveFocus();
      expect(screen.queryByRole("button", { name: "Clear spool selection" })).toBeNull();
      await saveFeed();

      await waitFor(() => expect(requestsWithMethod("PUT")).toHaveLength(1));
      const saved = JSON.parse(requestsWithMethod("PUT").at(-1)?.body ?? "{}");
      expect(saved.slots[0]).toMatchObject({
        spool_id: 7,
        spool_name: "Earlier PLA",
        spool_filament_id: 12,
      });
      expect(saved.slots[0]).not.toHaveProperty("spool_selection_target");
    });

    it("keeps an unproven spool unselectable from the keyboard", async () => {
      renderMaterials({
        spoolman: true,
        seed: [[queryKeys.spools, [{ ...replacement, selection_target: null }]]],
      });
      await editFeed();
      await openTrackedSpools();
      const search = screen.getByRole("combobox", { name: "Search" });
      await userEvent.type(search, "#7");
      const option = screen.getByRole("option", { name: /^#7 ·/ });
      expect(option).toHaveAttribute("aria-disabled", "true");
      await userEvent.keyboard("{Enter}");
      expect(search).toHaveFocus();
      expect(trackedSpoolTrigger()).toHaveTextContent("No tracked spool");
    });

    it("keeps a rejected target unavailable when the same catalog row is returned", async () => {
      renderMaterials({
        spoolman: true,
        state: materialState({ slots: [aSlot({ state: "unknown", material_type: null })] }),
        seed: [[queryKeys.spools, [replacement]]],
        routes: {
          "GET /api/v1/spoolman/spools": json([replacement]),
          "PUT /api/v1/printers/4/material-state/manual": json(
            { detail: "spool_selection_target_changed" },
            412,
          ),
        },
      });
      await userEvent.click(await screen.findByRole("button", { name: "Set as loaded" }));
      await selectTrackedSpool(7);
      await saveFeed();
      expect(await screen.findByRole("button", { name: "Clear spool selection" })).toBeVisible();
      await openTrackedSpools();
      const option = await screen.findByRole("option", { name: /^#7 ·/ });
      expect(option).toHaveAttribute("aria-disabled", "true");
      await userEvent.click(option);
      expect(screen.getByRole("listbox", { name: "Tracked spool" })).toBeVisible();
    });

    it.each([
      [412, "spool_selection_target_changed"],
      [403, "forbidden"],
    ] as const)("recovers an unsaved spool rejected with HTTP %i", async (status, code) => {
      const state = materialState({ slots: [aSlot({ state: "unknown", material_type: null })] });
      const { route, requestsWithMethod } = renderMaterials({
        state,
        spoolman: true,
        seed: [[queryKeys.spools, [replacement]]],
        routes: { "PUT /api/v1/printers/4/material-state/manual": json({ detail: code }, status) },
      });
      await userEvent.click(await screen.findByRole("button", { name: "Set as loaded" }));
      await selectTrackedSpool(7);
      const material = screen.getByRole("textbox", { name: "Material type" });
      await userEvent.clear(material);
      await userEvent.type(material, "Operator PETG");
      await saveFeed();

      const clear = await screen.findByRole("button", { name: "Clear spool selection" });
      expect(material).toHaveValue("Operator PETG");
      expect(requestsWithMethod("PUT")).toHaveLength(1);
      await waitFor(() => expect(screen.queryByText(/Replacement PETG/)).toBeNull());

      route({ "PUT /api/v1/printers/4/material-state/manual": json(state) });
      await userEvent.click(clear);
      await saveFeed();
      await waitFor(() => expect(requestsWithMethod("PUT")).toHaveLength(2));
      const saved = JSON.parse(requestsWithMethod("PUT").at(-1)?.body ?? "{}");
      expect(saved.slots[0]).toMatchObject({ material_type: "Operator PETG", spool_id: null });
      expect(saved.slots[0]).not.toHaveProperty("spool_selection_target");
    });

    it("asks for material confirmation when the chosen spool conflicts with a recorded feed", async () => {
      renderMaterials({ spoolman: true, seed: [[queryKeys.spools, [replacement]]] });
      const material = await editFeed();
      await selectTrackedSpool(7);
      const dialog = screen.getByRole("dialog", { name: "Edit manual feed" });
      const save = within(dialog).getByRole("button", { name: "Save state" });
      expect(save).toBeDisabled();
      expect(material).toHaveValue("PLA");
      await userEvent.clear(material);
      await userEvent.type(material, "PETG");
      expect(save).toBeEnabled();
    });

    it.each(["", "Operator brand"])(
      "replaces recorded spool color with brand override %j",
      async (brandOverride) => {
        const { requestsWithMethod } = renderMaterials({
          state: materialState({
            slots: [aSlot({ spool_id: 44, spool_name: "Prior PLA", spool_filament_id: 12 })],
          }),
          spoolman: true,
          seed: [
            [
              queryKeys.spools,
              [
                {
                  ...replacement,
                  material: "PLA",
                  vendor_name: "Fresh brand",
                  color_hex: "0000FF",
                },
              ],
            ],
          ],
        });
        await editFeed();
        if (brandOverride) {
          const brand = screen.getByRole("textbox", { name: "Brand" });
          await userEvent.clear(brand);
          await userEvent.type(brand, brandOverride);
        }
        await selectTrackedSpool(7);
        await saveFeed();

        await waitFor(() => expect(requestsWithMethod("PUT")).toHaveLength(1));
        const saved = JSON.parse(requestsWithMethod("PUT").at(-1)?.body ?? "{}");
        expect(saved.slots[0]).toMatchObject({
          material_brand: brandOverride || "Fresh brand",
          color_hex: "#0000FF",
        });
      },
    );

    it("leaves oversized catalog material facts for the operator to enter", async () => {
      const { requestsWithMethod } = renderMaterials({
        state: materialState({
          slots: [aSlot({ state: "unknown", material_type: null, material_brand: null })],
        }),
        spoolman: true,
        seed: [
          [
            queryKeys.spools,
            [{ ...replacement, material: "X".repeat(65), vendor_name: "🧵".repeat(129) }],
          ],
        ],
      });
      await userEvent.click(await screen.findByRole("button", { name: "Set as loaded" }));
      await selectTrackedSpool(7);
      const material = screen.getByRole("textbox", { name: "Material type" });
      expect(material).toHaveValue("");
      expect(screen.getByRole("textbox", { name: "Brand" })).toHaveValue("");
      await userEvent.type(material, "PETG");
      await saveFeed();

      await waitFor(() => expect(requestsWithMethod("PUT")).toHaveLength(1));
      const saved = JSON.parse(requestsWithMethod("PUT").at(-1)?.body ?? "{}");
      expect(saved.slots[0]).toMatchObject({ material_type: "PETG", material_brand: null });
    });

    it("offers the tracked spools", async () => {
      renderMaterials({
        spoolman: true,
        seed: [
          [
            queryKeys.spools,
            [{ id: 7, name: "PETG black", material: "PETG", remaining_weight: 800 }],
          ],
        ],
        routes: {
          "GET /api/v1/spoolman/spools": json([
            { id: 7, name: "PETG black", material: "PETG", remaining_weight: 800 },
          ]),
        },
      });

      await editFeed();
      await openTrackedSpools();
      expect(await screen.findByRole("option", { name: /PETG black/ })).toBeVisible();
    });

    it("keeps the full location readable after choosing a spool with a long label", async () => {
      const name = "Long filament label ".repeat(12).trim();
      const location = "Long storage location ".repeat(12).trim();
      renderMaterials({
        spoolman: true,
        seed: [
          [queryKeys.spools, [{ ...replacement, material: "PLA", filament_name: name, location }]],
        ],
      });
      await editFeed();
      const trigger = trackedSpoolTrigger();
      await openTrackedSpools();
      const search = screen.getByRole("combobox", { name: "Search" });
      await userEvent.type(search, "#7");
      expect(
        screen.getByRole("option", {
          name: new RegExp(`^#7 · ${name}.*Spoolman location: ${location}`),
        }),
      ).toBeVisible();
      await userEvent.keyboard("{Enter}");
      expect(trigger).toHaveFocus();
      expect(trigger).toHaveTextContent(`#7 · ${name}`);
      expect(trigger).toHaveAccessibleDescription(new RegExp(`Spoolman location: ${location}`));
      expect(screen.getByText(`Spoolman location: ${location}`)).toBeVisible();
    });
  });

  describe("while Spoolman can't be read", () => {
    const tracked = materialState({
      slots: [aSlot({ spool_id: 7, spool_name: "PETG black", spool_filament_id: 12 })],
    });
    const outage = json(
      { detail: { code: "spoolman_unavailable", reason: "timeout", http_status: null } },
      503,
    );

    it("offers Retry when the spool list fails", async () => {
      const user = userEvent.setup();
      const { route } = renderMaterials({
        state: tracked,
        spoolman: true,
        readSpools: true,
        routes: { "GET /api/v1/spoolman/spools": outage },
      });
      await editFeed();

      expect(await screen.findByText("Spoolman didn't answer in time.")).toBeInTheDocument();
      expect(trackedSpoolTrigger()).toHaveTextContent("Recorded: #7 · PETG black");

      route({ "GET /api/v1/spoolman/spools": json([{ id: 7, name: "PETG black" }]) });
      await user.click(screen.getByRole("button", { name: "Retry" }));

      await waitFor(() => expect(screen.queryByText("Spoolman didn't answer in time.")).toBeNull());
    });

    it("keeps the tracked spool's details when saving", async () => {
      // Saving without the inventory used to clear both, so the spool lost its
      // name everywhere it is shown until someone edited the slot again.
      const { requestsWithMethod } = renderMaterials({
        state: tracked,
        spoolman: true,
        readSpools: true,
        routes: { "GET /api/v1/spoolman/spools": outage },
      });
      await editFeed();
      await screen.findByText("Spoolman didn't answer in time.");

      await saveFeed();

      await waitFor(() =>
        expect(JSON.parse(requestsWithMethod("PUT").at(-1)?.body ?? "{}")).toMatchObject({
          slots: [
            expect.objectContaining({
              spool_id: 7,
              spool_name: "PETG black",
              spool_filament_id: 12,
            }),
          ],
        }),
      );
    });
  });
  describe("adding a manual feed", () => {
    it("adds a slot the printer never reported", async () => {
      // A printer with no AMS reports no slots at all, so without this the
      // material fields are unreachable on exactly the machines that need them
      // typed in by hand.
      const user = userEvent.setup();
      renderMaterials({ state: materialState({ slots: [] }) });
      await screen.findByRole("button", { name: /Add manual feed|Add feed|Add/ });

      await user.click(screen.getByRole("button", { name: /Add manual feed|Add feed|Add/ }));

      expect(await screen.findByDisplayValue("Manual feed 1")).toBeInTheDocument();
    });

    it("numbers a second manual feed distinctly", async () => {
      // Two slots keyed the same would overwrite each other on save.
      const user = userEvent.setup();
      renderMaterials({ state: materialState({ slots: [] }) });
      const add = await screen.findByRole("button", { name: /Add manual feed|Add feed|Add/ });
      await user.click(add);
      await saveFeed();
      await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
      await user.click(add);

      expect(await screen.findByDisplayValue("Manual feed 2")).toBeInTheDocument();
    });
  });

  describe("what a slot is doing", () => {
    it("records a slot the operator emptied", async () => {
      // "Empty" and "unknown" are different: one says the operator checked.
      const user = userEvent.setup();
      const { requestsWithMethod } = renderMaterials();
      await editFeed();

      await user.selectOptions(screen.getAllByRole("combobox")[0], "empty");
      await saveFeed();

      await waitFor(() =>
        expect(JSON.parse(requestsWithMethod("PUT").at(-1)?.body ?? "{}")).toMatchObject({
          slots: [expect.objectContaining({ state: "empty" })],
        }),
      );
    });

    it("falls back to unknown for a state nobody ships", async () => {
      // The select only renders the states we know, so an unmatched value can
      // only come from a tampered DOM — and "unknown" is the honest answer.
      const user = userEvent.setup();
      const { requestsWithMethod } = renderMaterials();
      await editFeed();
      const stateSelect = screen.getAllByRole("combobox")[0];
      const rogue = document.createElement("option");
      rogue.value = "melted";
      stateSelect.append(rogue);

      await user.selectOptions(stateSelect, "melted");
      await saveFeed();

      await waitFor(() =>
        expect(JSON.parse(requestsWithMethod("PUT").at(-1)?.body ?? "{}")).toMatchObject({
          slots: [expect.objectContaining({ state: "unknown" })],
        }),
      );
    });
  });
});

describe("Material entry ownership", () => {
  it("preserves manual material drafts after conflict", async () => {
    const view = renderMaterials({
      routes: {
        "PUT /api/v1/printers/4/material-state/manual": json(
          { detail: "material_state_changed" },
          409,
        ),
      },
    });
    const material = await editFeed();
    await userEvent.clear(material);
    await userEvent.type(material, "PETG");
    await saveFeed();
    expect(await screen.findByRole("button", { name: "Review current values" })).toBeVisible();
    expect(material).toHaveValue("PETG");
    expect(
      view.requestsWithMethod("GET").filter((r) => r.url.includes("material-state")),
    ).toHaveLength(1);
    expect(
      within(screen.getByRole("dialog")).getByRole("button", { name: "Save state" }),
    ).toBeDisabled();
  });
  it("retires material reads when changing printer", async () => {
    const deferred = Promise.withResolvers<Response>();
    let signal: AbortSignal | null | undefined;
    const view = renderMaterials({
      routes: {
        "GET /api/v1/printers/4/material-state": (_url, init) => {
          signal = init?.signal;
          return deferred.promise;
        },
        "GET /api/v1/printers/5/material-state": json(
          materialState({ printer_id: 5, slots: [aSlot({ material_type: "ABS" })] }),
        ),
      },
    });
    await waitFor(() => expect(signal).toBeDefined());
    view.rerender(<PrinterMaterials printer={aPrinter({ id: 5 })} />);
    expect(await screen.findByText(/Manual feed · Loaded · ABS/)).toBeVisible();
    await act(async () => deferred.resolve(json(materialState())));
    expect(signal?.aborted).toBe(true);
    expect(screen.queryByText(/Manual feed · Loaded · PLA/)).not.toBeInTheDocument();
  });
  it("separates material read failure from loading", async () => {
    const view = renderMaterials({
      routes: { "GET /api/v1/printers/4/material-state": json({ detail: "unavailable" }, 503) },
    });
    const retry = await screen.findByRole("button", { name: "Retry" });
    view.route({ "GET /api/v1/printers/4/material-state": json(materialState()) });
    await userEvent.click(retry);
    expect(await screen.findByText(/Manual feed · Loaded · PLA/)).toBeVisible();
  });
  it("adopts reviewed material state explicitly", async () => {
    const view = renderMaterials({
      state: materialState({ slots: [aSlot({ spool_id: 7, spool_name: "Earlier PLA" })] }),
      routes: {
        "PUT /api/v1/printers/4/material-state/manual": json(
          { detail: "material_state_changed" },
          409,
        ),
      },
    });
    const material = await editFeed();
    await userEvent.clear(material);
    await userEvent.type(material, "PETG");
    await saveFeed();
    view.route({
      "GET /api/v1/printers/4/material-state": json(
        materialState({
          updated_at: "2026-01-02T00:00:00Z",
          tools: [aTool({ nozzle_diameter_mm: 0.6 })],
          slots: [aSlot({ spool_id: 8, spool_name: "Current PLA" })],
        }),
      ),
    });
    await userEvent.click(await screen.findByRole("button", { name: "Review current values" }));
    expect(material).toHaveValue("PETG");
    expect(await screen.findByText(/Slot 1: PLA · #8 · Current PLA/)).toBeVisible();
    expect(screen.getByText(/0\.6 mm/)).toBeVisible();
    expect(screen.queryByText("material_state_changed")).not.toBeInTheDocument();
    await userEvent.click(await screen.findByRole("button", { name: "Use current values" }));
    expect(await screen.findByText(/Manual feed · Loaded · PLA.*#8 · Current PLA/)).toBeVisible();
    expect(view.requestsWithMethod("PUT")).toHaveLength(1);
  });
  it("keeps staged removal until accepting current values", async () => {
    const view = renderMaterials({
      routes: {
        "PUT /api/v1/printers/4/material-state/manual": json(
          { detail: "material_state_changed" },
          409,
        ),
      },
    });
    await userEvent.click(await screen.findByRole("button", { name: "Remove" }));
    await userEvent.click(screen.getByRole("button", { name: "Save state" }));
    expect(JSON.parse(view.requestsWithMethod("PUT")[0].body ?? "{}")).toMatchObject({
      removed_slot_keys: ["slot0"],
    });
    await userEvent.click(await screen.findByRole("button", { name: "Review current values" }));
    expect(screen.queryByRole("heading", { name: "Slot 1" })).not.toBeInTheDocument();
    await userEvent.click(await screen.findByRole("button", { name: "Use current values" }));
    expect(await screen.findByRole("heading", { name: "Slot 1" })).toBeVisible();

    await userEvent.click(screen.getByRole("button", { name: "Save state" }));
    expect(JSON.parse(view.requestsWithMethod("PUT").at(-1)?.body ?? "{}")).toMatchObject({
      removed_slot_keys: [],
    });
  });
  it("preserves manual draft during provider refresh", async () => {
    const view = renderMaterials();
    const material = await editFeed();
    await userEvent.clear(material);
    await userEvent.type(material, "PETG");
    view.route({
      "GET /api/v1/printers/4/material-state": json(
        materialState({
          updated_at: "2026-01-02T00:00:00Z",
          slots: [aSlot(), aSlot({ source: "bambu_ams", label: "Updated AMS" })],
        }),
      ),
    });
    await act(async () => {
      await view.client.invalidateQueries();
    });
    expect(material).toHaveValue("PETG");
    expect(await screen.findByText("Updated AMS")).toBeVisible();
    await saveFeed();
    expect(
      JSON.parse(view.requestsWithMethod("PUT").at(-1)?.body ?? "{}").expected_updated_at,
    ).toBe(FROZEN_NOW);
  });
  it("retires material save feedback on unmount", async () => {
    const deferred = Promise.withResolvers<Response>();
    let signal: AbortSignal | null | undefined;
    const view = renderMaterials({
      routes: {
        "PUT /api/v1/printers/4/material-state/manual": (_url, init) => {
          signal = init?.signal;
          return deferred.promise;
        },
      },
    });
    await userEvent.click(await screen.findByRole("button", { name: "Save state" }));
    view.unmount();
    await act(async () => deferred.resolve(json(materialState())));
    expect(signal?.aborted).toBe(true);
    expect(screen.queryByText("Materials and tools saved")).not.toBeInTheDocument();
  });
});
