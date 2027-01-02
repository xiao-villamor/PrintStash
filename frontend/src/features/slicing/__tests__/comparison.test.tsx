/** Only matching material assignments can be compared by slot. */
import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { formatMessage } from "@/lib/locale";
import { aSlice, sliceFile } from "@/test-support/slicing";
import type { ObjectOptions, SliceComparison } from "@/types/slicing";
import { Differences } from "../comparison";
import english from "../messages/en.json";

function open(
  swapped = false,
  compareSupport = false,
  change?: {
    fields: SliceComparison["changed_objects"][number]["fields"];
    before: ObjectOptions;
    after: ObjectOptions;
    removedFirst?: boolean;
    replacement?: boolean;
  },
) {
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
    artifact_changed: false,
    source_changed: false,
    profile_changed: swapped,
    placement_changed: Boolean(change?.removedFirst || change?.replacement),
    placement_pairs: change?.removedFirst
      ? [
          { previous_number: 2, number: 1 },
          { previous_number: 1, number: null },
        ]
      : change?.replacement
        ? [
            { previous_number: null, number: 1 },
            { previous_number: 1, number: null },
          ]
        : [],
    changed_objects:
      change && change.fields.length
        ? [{ number: 1, ...(change.removedFirst && { previous_number: 2 }), fields: change.fields }]
        : [],
    seconds_delta: 0,
    grams_delta: 0,
    filament_grams_delta: swapped ? null : [-4, 4],
    cost_delta: 0,
  };
  if (change) {
    Object.assign(left.plan.configuration.objects[0], change.before);
    Object.assign(right.plan.configuration.objects[0], change.after);
    if (change.removedFirst) {
      const objects = left.plan.configuration.objects;
      objects.unshift({ ...objects[0], x: 65, overrides: { wall_loops: 9 } });
      objects[1] = { ...objects[1], x: 12 };
      right.plan.configuration.objects[0] = { ...right.plan.configuration.objects[0], x: 8 };
    }
    if (change.replacement) {
      left.plan.configuration.objects[0] = { ...left.plan.configuration.objects[0], x: 65 };
      right.plan.configuration.objects[0] = { ...right.plan.configuration.objects[0], x: 8 };
    }
  }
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
  it("aligns the surviving pose when an earlier object disappears", () => {
    open(false, false, { fields: [], before: {}, after: {}, removedFirst: true });

    const survivor = screen.getByRole("row", { name: /Object 2.*Object 1.*X 12.*X 8/ });
    expect(survivor).not.toHaveTextContent("X 65");
    expect(screen.getByRole("row", { name: /Object 1 → —.*X 65/ })).not.toHaveTextContent("X 8");
  });
  it("leaves a missing pose blank when a new part takes its place", () => {
    open(false, false, { fields: [], before: {}, after: {}, replacement: true });

    expect(screen.getByRole("row", { name: /— → Object 1.*—.*X 8/ })).not.toHaveTextContent("X 65");
    expect(screen.getByRole("row", { name: /Object 1 → —.*X 65.*—/ })).not.toHaveTextContent("X 8");
  });
  it("shows both object numbers after a deletion", () => {
    open(false, false, {
      fields: ["wall_loops"],
      before: { overrides: { wall_loops: 2 } },
      after: { overrides: { wall_loops: 5 } },
      removedFirst: true,
    });
    const row = screen.getByRole("row", { name: /Object 2.*Object 1.*Wall loops/ });
    expect(row).toHaveTextContent(/2.*5.*\+3/);
    expect(row).not.toHaveTextContent(/9/);
  });
  it("shows object walls without repeating unchanged poses", () => {
    open(false, false, {
      fields: ["wall_loops"],
      before: { overrides: { wall_loops: 2 } },
      after: { overrides: { wall_loops: 4 } },
    });
    const row = screen.getByRole("row", { name: /Object 1.*Wall loops/ });
    expect(row).toHaveTextContent(/2.*4.*\+2/);
    expect(screen.queryByText(english.poseCaption)).toBeNull();
  });
  it("identifies individual filament assignments in the object rows", () => {
    open(false, false, { fields: ["filament"], before: {}, after: { filament: 2 } });
    const row = screen.getByRole("row", { name: /Object 1.*Object filament/ });
    expect(row).toHaveTextContent(/Filament 1.*Filament 2/);
  });
  it("distinguishes repainted faces with unchanged counts", () => {
    open(false, false, {
      fields: ["supports", "colors"],
      before: {
        supports: [{ first: 1, last: 2, mode: "block" }],
        colors: [{ first: 0, last: 0, filament: 2 }],
      },
      after: {
        supports: [{ first: 1, last: 2, mode: "enforce" }],
        colors: [{ first: 1, last: 1, filament: 2 }],
      },
    });
    expect(screen.getByRole("row", { name: /Object 1.*Supports/ })).toHaveTextContent(
      /Block.*Enforce/,
    );
    expect(screen.getByRole("row", { name: /Object 1.*Color/ })).toHaveTextContent(/#1.*#2/);
  });
  it("compares modifier volumes even when the box count is equal", () => {
    const box = { kind: "negative" as const, x: 2, y: 1, z: 5, width: 4, depth: 6, height: 8 };
    open(false, false, {
      fields: ["modifiers"],
      before: { modifiers: [box] },
      after: { modifiers: [{ ...box, x: 12 }] },
    });
    const row = screen.getByRole("row", { name: /Object 1.*Modifiers/ });
    expect(row).toHaveTextContent(/Negative part.*X 2.*X 12/);
  });
  it("identifies a restored plate default", () => {
    open(false, false, {
      fields: ["wall_loops"],
      before: { overrides: { wall_loops: 2 } },
      after: {},
    });
    expect(screen.getByRole("row", { name: /Object 1.*Wall loops/ })).toHaveTextContent(
      /2.*2.*Plate default/,
    );
  });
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
