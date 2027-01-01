import { formatNumber } from "@/lib/format";
import type { SliceSettings } from "@/types/slicing";
import type { SliceText } from "./text";

export type PrintGoal = Pick<
  SliceSettings,
  "layer_height" | "wall_loops" | "sparse_infill_density"
>;

export function goalLabels(settings: PrintGoal, text: SliceText) {
  const { layer_height, wall_loops, sparse_infill_density } = settings;
  const height = text("millimeters", {
    value: formatNumber(layer_height, { minimumFractionDigits: 2 }),
  });
  const walls =
    wall_loops === 1
      ? text("historyWall")
      : text("historyWalls", { count: formatNumber(wall_loops) });
  const infill = text("historyInfill", { value: formatNumber(sparse_infill_density) });
  return { height, walls, label: [height, walls, infill].join(" · ") };
}

export function printRecipe(settings: SliceSettings, text: SliceText) {
  const { label } = goalLabels(settings, text);
  return settings.enable_support ? [label, text(settings.support_type)].join(" · ") : label;
}
