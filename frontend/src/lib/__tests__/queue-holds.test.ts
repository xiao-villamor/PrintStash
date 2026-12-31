/** Every reason a queued job can wait for has its own sentence. */
// @vitest-environment node
import { describe, expect, it } from "vitest";

import { queueHoldLabel, RESTORED_FROM_BACKUP } from "@/lib/queue-holds";

describe("queueHoldLabel", () => {
  it.each([
    [
      RESTORED_FROM_BACKUP,
      "Restored from a backup. Check that it has not printed yet, then release it.",
    ],
    ["feed_assignment_required", "Assign a feed for each filament."],
    ["feed_slot_empty", "An assigned feed is empty."],
    ["feed_material_changed", "An assigned feed has a different material."],
    ["feed_color_changed", "An assigned feed has a different color."],
    ["feed_unit_missing", "An assigned AMS unit is missing."],
    [
      "feed_mapping_unsupported",
      "PrintStash cannot choose this printer’s filament slots. Start the print at the printer.",
    ],
    ["start_window_missed", "The latest start passed. Start it now or choose another time."],
    ["feed_state_unknown", "Current feed information is unavailable."],
  ])("explains %s", (code, label) => {
    expect(queueHoldLabel(code)).toBe(label);
  });
});
