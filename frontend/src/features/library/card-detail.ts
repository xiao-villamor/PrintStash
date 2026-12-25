import { versionFiles } from "@/features/library/design-versions";
import type { ModelBoundingBoxRead, ModelRead } from "@/types";
import { formatNumber } from "@/lib/format";
import { normalizeRecommendedGcodeFiles } from "@/components/model-detail/presentation";

/** The active Design Version's Revisions: what a card prints by default. */
export function cardRevisions(model: ModelRead | undefined) {
  const files = model ? versionFiles(model.files, model.active_design_version_id) : [];
  return normalizeRecommendedGcodeFiles(files)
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
