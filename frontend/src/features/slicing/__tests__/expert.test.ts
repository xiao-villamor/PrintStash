/** A process may only change expert fields supported by this exact approved profile. */
// @vitest-environment node
import { describe, expect, it } from "vitest";
import { sliceProfile } from "@/test-support/slicing";
import type { SliceProfile } from "@/types/slicing";
import { invalidSupportSlot, validateExpert } from "../expert";

const profile: SliceProfile = {
  ...sliceProfile,
  expert_defaults: {
    initial_layer_print_height: 0.2,
    initial_layer_infill_speed: 105,
    initial_layer_acceleration: 1200,
    default_acceleration: 2500,
    inner_wall_acceleration: 1200,
    fan_min_speed: 15,
    fan_max_speed: 75,
    ironing_type: "top",
    support_on_build_plate_only: true,
  },
  initial_layer_height_range_mm: [0.12, 0.28],
  max_acceleration_mm_s2: 5000,
};

describe("validateExpert", () => {
  it("checks support filament numbers for the active project", () => {
    const values = {
      ...profile.defaults,
      enable_support: true,
      expert: { support_interface_filament: 2 },
    };
    expect(invalidSupportSlot(values, 2)).toBe(false);
    expect(invalidSupportSlot(values, 1)).toBe(true);
    expect(invalidSupportSlot({ ...values, enable_support: false }, 2)).toBe(true);
    expect(
      invalidSupportSlot({ ...values, enable_support: false, expert: { support_filament: 0 } }, 1),
    ).toBe(false);
    expect(validateExpert(values.expert, profile)).toBeNull();
    expect(
      validateExpert(
        { support_filament: 1.5 },
        { ...profile, expert_defaults: { support_filament: 0 } },
      ),
    ).toBeNull();
  });
  it("accepts overrides approved by this machine", () => {
    const edits = {
      fan_min_speed: 25,
      ironing_type: "topmost",
      initial_layer_print_height: 0.18,
      support_on_build_plate_only: false,
    };
    expect(validateExpert(edits, profile)).toEqual(edits);
  });
  it.each([
    null,
    [],
    {},
    { post_process: "anything" },
    { initial_layer_print_height: "0.2" },
    { initial_layer_infill_speed: 1.5 },
    { initial_layer_print_height: 0.165 },
    { fan_min_speed: 76 },
    { fan_max_speed: 10 },
    { ironing_type: "ironing" },
    { support_on_build_plate_only: "true" },
    { inner_wall_acceleration: 12 },
    { fan_min_speed: NaN },
    { support_speed: 12 },
    JSON.parse('{"__proto__":{}}'),
    { toString: 0 },
    { constructor: 2 },
  ])("refuses settings unavailable to this plate", (edits) => {
    expect(validateExpert(edits, profile)).toBeNull();
  });
  it("keeps a zero inheritance setting", () => {
    expect(validateExpert({ inner_wall_acceleration: 0 }, profile)).toEqual({
      inner_wall_acceleration: 0,
    });
  });
  it.each([
    { initial_layer_print_height: 0.3 },
    { initial_layer_print_height: 0.1 },
    { default_acceleration: 5100 },
    { overhang_fan_speed: 60 },
  ])("prevents a machine change from widening the allowed range", (edits) => {
    expect(validateExpert(edits, profile)).toBeNull();
  });
  it("rejects partial preset overrides outside project imports", () => {
    expect(
      validateExpert({ initial_layer_print_height: 0.24, support_filament: 0 }, profile),
    ).toBeNull();
  });
});
