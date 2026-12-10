/*
 * The conversion report a user reviews before a converted project leaves
 * PrintStash. Changes lead; the hundreds of settings copied without a check sit
 * behind their own tab instead of burying the few values that actually change.
 * DESIGN.md forbids `details` disclosures here.
 */

import "@testing-library/jest-dom/vitest";
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { ConversionReviewDialog } from "@/components/conversion-review-dialog";
import type { ConversionProperty, ConversionReview } from "@/lib/project-conversion";
import { renderApp } from "@/test-support/render";

function setting(
  key: string,
  status: ConversionProperty["status"],
  extra: Partial<ConversionProperty> = {},
): ConversionProperty {
  return {
    scope: "project_setting",
    member: "Metadata/project_settings.config",
    key,
    status,
    ...extra,
  };
}

function review(properties: ConversionProperty[]): ConversionReview {
  return {
    target: "bambu_studio",
    digest: "d".repeat(64),
    report: { direction: "orca_to_bambu", properties },
  };
}

function open(properties: ConversionProperty[]) {
  const onConfirm = vi.fn<() => void>();
  const view = renderApp(
    <ConversionReviewDialog
      review={review(properties)}
      actionLabel="Download converted project"
      onConfirm={onConfirm}
      onClose={() => {}}
    />,
  );
  return { onConfirm, dialog: screen.getByRole("dialog", { name: "Conversion report" }), view };
}

const MIXED = [
  setting("skin_infill_line_width", "translated", {
    source_value: "110%",
    target_value: "0.44",
  }),
  setting("initial_layer_travel_acceleration", "translated", {
    source_value: ["100%"],
    target_value: ["10000"],
  }),
  setting("seam_slope_type", "lost", {
    source_value: "all",
    note: "target_drops_setting",
  }),
  setting("layer_height", "unverified"),
  setting("wall_loops", "unverified"),
  { ...setting("3D/3dmodel.model", "preserved"), scope: "member" as const },
];

describe("ConversionReviewDialog", () => {
  it("leads with changes and loss, never a disclosure", () => {
    const { dialog } = open(MIXED);

    expect(dialog.querySelector("details")).toBeNull();
    expect(within(dialog).getByRole("tab", { name: /Changes/ })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    const changes = within(dialog).getByRole("tabpanel", { name: "Changes" });
    expect(within(changes).getByText("Not carried into Bambu Studio")).toBeVisible();
    expect(within(changes).getByText("Changed for Bambu Studio")).toBeVisible();
    expect(within(changes).getByText("skin_infill_line_width")).toBeVisible();
    expect(within(changes).getByText("110%")).toBeVisible();
    expect(within(changes).getByText("0.44")).toBeVisible();
    // Array values read as the slicer shows them, not as JSON.
    expect(within(changes).getByText("10000")).toBeVisible();
    expect(
      within(changes).getByText("The tested target version discarded this setting."),
    ).toBeVisible();
    expect(within(changes).queryByText("layer_height")).toBeNull();
  });

  it("lists unchecked settings in their own tab with the reason", async () => {
    const user = userEvent.setup();
    const { dialog } = open(MIXED);

    await user.click(within(dialog).getByRole("tab", { name: /Not checked/ }));
    const unchecked = within(dialog).getByRole("tabpanel", { name: "Not checked" });
    expect(within(unchecked).getByText(/copied as saved/)).toBeVisible();
    expect(within(unchecked).getByText("layer_height")).toBeVisible();
    expect(within(unchecked).getByText("wall_loops")).toBeVisible();

    await user.type(within(unchecked).getByRole("searchbox", { name: "Search settings" }), "wall");
    expect(within(unchecked).queryByText("layer_height")).toBeNull();
    expect(within(unchecked).getByText("wall_loops")).toBeVisible();
    await user.type(within(unchecked).getByRole("searchbox", { name: "Search settings" }), "zzz");
    expect(within(unchecked).getByText("No settings match")).toBeVisible();
  });

  it("keeps repeated plate settings as distinct report rows", () => {
    const errors = vi.spyOn(console, "error").mockImplementation(() => {});
    try {
      const { dialog } = open(
        ["Assembly", "Spare"].map((source_value) =>
          setting("config/plate/plater_name", "unverified", {
            scope: "model_setting",
            member: "Metadata/model_settings.config",
            source_value,
          }),
        ),
      );
      const unchecked = within(dialog).getByRole("tabpanel", { name: "Not checked" });
      expect(within(unchecked).getByText("Assembly")).toBeVisible();
      expect(within(unchecked).getByText("Spare")).toBeVisible();
      expect(
        errors.mock.calls.some(([message]) =>
          String(message).includes("Encountered two children with the same key"),
        ),
      ).toBe(false);
    } finally {
      errors.mockRestore();
    }
  });

  it("renders preset data using the JSON values returned by the API", async () => {
    const user = userEvent.setup();
    const { dialog } = open([
      setting("inherits_group", "unverified", {
        note: "preset_resolution",
        source_value: { enabled: false, parent: "Custom printer" },
      }),
      setting("different_settings_to_system", "unverified", {
        note: "source_baseline",
        source_value: ["width", false, null],
      }),
    ]);

    const unchecked = within(dialog).getByRole("tabpanel", { name: "Not checked" });
    expect(
      within(unchecked).getByText('{"enabled":false,"parent":"Custom printer"}'),
    ).toBeVisible();
    expect(within(unchecked).getByText("width, false, null")).toBeVisible();
    await user.click(within(dialog).getByRole("checkbox", { name: /I understand/ }));
    expect(
      within(dialog).getByRole("button", { name: "Download converted project" }),
    ).toBeEnabled();
  });

  it("requires the acknowledgement before a lossy conversion", async () => {
    const user = userEvent.setup();
    const { dialog, onConfirm } = open(MIXED);
    const action = within(dialog).getByRole("button", { name: "Download converted project" });

    expect(action).toBeDisabled();
    await user.click(within(dialog).getByRole("checkbox", { name: /I understand/ }));
    expect(action).toBeEnabled();
    await user.click(action);
    expect(onConfirm).toHaveBeenCalledOnce();
  });

  it("asks for no acknowledgement when everything is kept or translated", () => {
    const { dialog } = open([
      setting("skin_infill_line_width", "translated", {
        source_value: "110%",
        target_value: "0.44",
      }),
      setting("Metadata/model_settings.config", "preserved"),
    ]);

    expect(within(dialog).queryByRole("checkbox")).toBeNull();
    expect(within(dialog).queryByRole("tab", { name: /Not checked/ })).toBeNull();
    expect(
      within(dialog).getByRole("button", { name: "Download converted project" }),
    ).toBeEnabled();
  });
});
