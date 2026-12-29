/*
 * Which AMS feed each filament of a sliced plate prints from.
 *
 * The picker offers only the feeds that can print the filament: a loaded, fresh
 * slot with the same material. Everything else is counted, not listed, so the
 * operator reads a short set of real choices. A multicolour plate on an AMS
 * printer needs an explicit choice per filament; a single filament may leave
 * the choice to the printer. A saved feed whose spool changed is never shown as
 * still selected, so the operator has to choose again before the job can send.
 */

import "@testing-library/jest-dom/vitest";
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { useProjectFeeds } from "@/components/project-feed-picker";
import type { PlateFilament } from "@/lib/api/plates";
import { json, renderApp } from "@/test-support/render";
import type { FeedSelection, MaterialSlotRead } from "@/types/printers";

function slot(key: string, label: string, override: Partial<MaterialSlotRead> = {}) {
  return {
    slot_key: key,
    label,
    tool_key: null,
    state: "loaded",
    presence_basis: "unknown",
    source: "bambu_ams",
    confidence: "provider_reported",
    material_type: "PLA",
    material_brand: null,
    color_hex: "#445566FF",
    spool_id: null,
    spool_name: null,
    spool_filament_id: null,
    observed_at: null,
    stale: false,
    tray_uuid: `${key}-uuid`,
    remain_percent: 80,
    ...override,
  } satisfies MaterialSlotRead;
}

const pla: PlateFilament = {
  tool_index: 0,
  material_type: "PLA",
  color_hex: "#445566FF",
  used_g: 2.5,
};
const petg: PlateFilament = {
  tool_index: 1,
  material_type: "PETG",
  color_hex: "#112233FF",
  used_g: 4,
};

function Harness({ filaments, stored }: { filaments: PlateFilament[]; stored?: FeedSelection[] }) {
  const feeds = useProjectFeeds("plate", [{ id: 7, name: "P1S" }], filaments, stored);
  return (
    <>
      {feeds.fields}
      <output aria-label="state">
        {JSON.stringify({
          invalid: feeds.invalid,
          problem: feeds.problem,
          loading: feeds.loading,
          assigned: feeds.assignments[7],
        })}
      </output>
    </>
  );
}

function renderPicker(
  slots: MaterialSlotRead[] | Promise<never>,
  filaments: PlateFilament[],
  stored?: FeedSelection[],
) {
  return renderApp(<Harness filaments={filaments} stored={stored} />, {
    routes: {
      "GET /api/v1/printers/7/material-state": () =>
        Array.isArray(slots)
          ? json({ printer_id: 7, updated_at: "", provider_sync_enabled: true, tools: [], slots })
          : slots,
    },
  });
}

function state() {
  return JSON.parse(screen.getByRole("status", { name: "state" }).textContent ?? "{}");
}

describe("useProjectFeeds", () => {
  it("reports loading while the printer's feeds are on their way", async () => {
    renderPicker(new Promise<never>(() => {}), [pla, petg]);
    expect(await screen.findByText("Loading AMS feeds…")).toBeVisible();
    expect(state()).toMatchObject({ loading: true, invalid: true });
  });

  it("offers only loaded feeds with the filament's material, and counts the rest", async () => {
    renderPicker(
      [
        slot("ams:0:0", "AMS 1 tray 1"),
        slot("ams:0:1", "AMS 1 tray 2", { material_type: "PETG", color_hex: "#112233FF" }),
        slot("ams:0:2", "AMS 1 tray 3", { state: "empty", material_type: null, color_hex: null }),
      ],
      [pla, petg],
    );
    const first = await screen.findByRole("group", { name: /^Filament 1/ });
    expect(within(first).getAllByRole("radio")).toHaveLength(1);
    expect(within(first).getByRole("radio", { name: /AMS 1 tray 1/ })).toBeChecked();
    expect(within(first).getByText("About 80% left (printer estimate)")).toBeVisible();
    expect(
      within(first).getByText("2 other feeds are empty or hold a different material."),
    ).toBeVisible();
    expect(within(first).queryByRole("radio", { name: /choose/i })).toBeNull();
    expect(state()).toMatchObject({ loading: false, invalid: false });
  });

  it("never offers the tray of an AMS HT, which takes no assignment", async () => {
    renderPicker([slot("ams:0:0", "A1"), slot("ams:128:0", "HT-A")], [pla, petg]);
    const first = await screen.findByRole("group", { name: /^Filament 1/ });
    expect(within(first).getByRole("radio", { name: /A1/ })).toBeChecked();
    expect(within(first).queryByRole("radio", { name: /HT-A/ })).toBeNull();
    expect(within(first).queryByText(/other feeds are empty/)).toBeNull();
  });

  it("says that several filaments cannot be assigned when only an AMS HT is loaded", async () => {
    renderPicker([slot("ams:128:0", "HT-A"), slot("external", "External spool")], [pla, petg]);
    expect(
      await screen.findByText(
        "PrintStash cannot choose this printer’s filament slots. Start the print at the printer.",
      ),
    ).toBeVisible();
    expect(screen.queryByRole("radio")).toBeNull();
    expect(state()).toMatchObject({
      invalid: true,
      problem:
        "PrintStash cannot choose this printer’s filament slots. Start the print at the printer.",
      assigned: [],
    });
  });

  it("leaves one filament to the printer when only an AMS HT is loaded", async () => {
    renderPicker([slot("ams:128:0", "HT-A")], [pla]);
    expect(await screen.findByRole("radio", { name: "Let the printer choose" })).toBeChecked();
    expect(state()).toMatchObject({ invalid: false, assigned: [] });
  });

  it("says plainly when no loaded feed has the material", async () => {
    renderPicker([slot("ams:0:0", "AMS 1 tray 1")], [pla, petg]);
    const second = await screen.findByRole("group", { name: /^Filament 2/ });
    expect(within(second).getByText("No loaded feed has PETG.")).toBeVisible();
    expect(within(second).queryByRole("radio")).toBeNull();
    expect(state()).toMatchObject({
      invalid: true,
      problem: "Assign a feed for each filament.",
    });
  });

  it("lets a single filament leave the choice to the printer", async () => {
    renderPicker([slot("ams:0:0", "AMS 1 tray 1"), slot("ams:0:1", "AMS 1 tray 2")], [pla]);
    const group = await screen.findByRole("group", { name: /^Filament 1/ });
    expect(within(group).getByRole("radio", { name: "Let the printer choose" })).toBeChecked();
    await userEvent.click(within(group).getByRole("radio", { name: /AMS 1 tray 2/ }));
    expect(state()).toMatchObject({
      invalid: false,
      assigned: [{ filament_index: 0, slot_key: "ams:0:1", expected_tray_uuid: "ams:0:1-uuid" }],
    });
  });

  it("asks for a new choice when a saved feed now holds a different colour", async () => {
    renderPicker(
      [
        slot("ams:0:0", "AMS 1 tray 1", { color_hex: "#FF6633FF" }),
        slot("ams:0:1", "AMS 1 tray 2", { material_type: "PETG" }),
      ],
      [pla, petg],
      [
        {
          filament_index: 0,
          slot_key: "ams:0:0",
          expected_material: "PLA",
          expected_color: "#445566FF",
          expected_tray_uuid: "ams:0:0-uuid",
        },
      ],
    );
    const first = await screen.findByRole("group", { name: /^Filament 1/ });
    expect(
      within(first).getByText(
        "AMS 1 tray 1 no longer holds the filament you chose. Choose a feed again.",
      ),
    ).toBeVisible();
    expect(within(first).getByRole("radio", { name: /AMS 1 tray 1/ })).not.toBeChecked();
    expect(state().invalid).toBe(true);
    await userEvent.click(within(first).getByRole("radio", { name: /AMS 1 tray 1/ }));
    expect(state().assigned[0]).toMatchObject({ slot_key: "ams:0:0", expected_color: "#FF6633FF" });
  });
});
