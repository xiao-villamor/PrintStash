import type { ModelBoundingBoxRead, ModelRead } from "@/types";
import { formatNumber } from "@/lib/format";
import { normalizeRecommendedGcodeFiles } from "@/components/model-detail/presentation";

export function cardRevisions(model: ModelRead | undefined) {
  return normalizeRecommendedGcodeFiles(model?.files ?? [])
    .filter((file) => file.file_type === "gcode")
    .sort((a, b) => b.version - a.version);
}

/** The card's size line, from the list row: no Model detail read is needed. */
export function cardDimensions(box: ModelBoundingBoxRead | null): string | null {
  if (!box) return null;
  return (
    [box.x_mm, box.y_mm, box.z_mm]
      .map((value) => formatNumber(value, { maximumFractionDigits: 1 }))
      .join(" × ") + " mm"
  );
}
