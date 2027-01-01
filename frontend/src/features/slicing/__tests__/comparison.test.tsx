/** Only matching material assignments can be compared by slot. */
import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { formatMessage } from "@/lib/locale";
import { aSlice, sliceFile } from "@/test-support/slicing";
import type { SliceComparison } from "@/types/slicing";
import { Differences } from "../comparison";
import english from "../messages/en.json";

function open(swapped = false, compareSupport = false) {
  const left = aSlice(),
    right = aSlice({ id: "second" });
  for (const entry of [left, right]) {
    const { configuration, profile } = entry.plan;
    const slot = { profile_id: profile.id, profile_sha256: profile.sha256 };
    configuration.filaments = [
      { ...slot, color: "#11AA33" },
      { ...slot, color: swapped && entry === right ? "#111111" : "#FFDD00" },
    ];
    entry.plan.profile = {
      ...profile,
      expert_defaults: {
        fan_min_speed: 15,
        ironing_type: "top",
        support_on_build_plate_only: false,
      },
    };
    if (entry.result) entry.result.filament_grams = entry === left ? [30, 8] : [26, 12];
  }
  right.plan.configuration.settings = {
    ...right.plan.configuration.settings,
    expert: {
      fan_min_speed: 25,
      ironing_type: "topmost",
      support_on_build_plate_only: true,
    },
  };
  const comparison: SliceComparison = {
    left,
    right,
    changed_settings: ["fan_min_speed", "ironing_type", "support_on_build_plate_only"],
    source_changed: false,
    profile_changed: swapped,
    placement_changed: false,
    seconds_delta: 0,
    grams_delta: 0,
    filament_grams_delta: swapped ? null : [-4, 4],
    cost_delta: 0,
  };
  if (compareSupport) {
    left.plan.configuration.settings = {
      ...left.plan.configuration.settings,
      enable_support: true,
      expert: { support_interface_filament: 0 },
    };
    right.plan.configuration.settings = {
      ...right.plan.configuration.settings,
      enable_support: true,
      expert: { support_interface_filament: 2 },
    };
    comparison.changed_settings = ["support_interface_filament"];
  }
  render(
    <Differences
      comparison={comparison}
      files={[sliceFile]}
      text={(key, params) => formatMessage("en", english[key], params)}
    />,
  );
}
describe("Differences", () => {
  it("names the support interface filament in a comparison", () => {
    open(false, true);
    const choice = screen.getByRole("row", { name: /Support interface filament/ });
    expect(choice).toHaveTextContent(/Automatic.*Filament 2/);
  });
  it("compares an inherited process with the same palette", () => {
    open();
    expect(screen.getByRole("row", { name: /Filament 2/ })).toHaveTextContent(/8g.*12g.*\+4/);
    expect(screen.getByRole("row", { name: /Minimum fan speed/ })).toHaveTextContent(/15%.*25%/);
    expect(screen.getByRole("row", { name: /Ironing/ })).toHaveTextContent(
      /All top surfaces.*Topmost surface/,
    );
    expect(screen.getByRole("row", { name: /On build plate only/ })).toHaveTextContent(
      english.active,
    );
  });
  it("keeps weights separate when a palette changes", () => {
    open(true);
    const row = screen.getByRole("row", { name: /Filament 2/ });
    expect(row).toHaveTextContent(/#FFDD00.*8g.*#111111.*12g/);
    expect(row).not.toHaveTextContent("+4");
  });
});
