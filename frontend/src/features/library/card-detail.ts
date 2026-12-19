import { versionFiles } from "@/features/library/design-versions";
import { useState, useSyncExternalStore } from "react";
import { useQuery } from "@tanstack/react-query";
import { onAuthChange } from "@/lib/auth-store";
import { getSessionVersion } from "@/lib/session-transport";
import { useViewportAdmission } from "@/lib/use-viewport-admission";
import { useLibraryStartup } from "@/lib/library-startup-context";
import type { ModelBoundingBoxRead, ModelRead } from "@/types";
import { formatNumber } from "@/lib/format";
import { normalizeRecommendedGcodeFiles } from "@/components/model-detail/presentation";
import { modelDetailOptions } from "./model-detail";

/** Read revision details for admitted cards after the first Model row's previews
 * settle, sharing the inspector's cache and cancellation. */
export function useCardDetail(id: number, enabled: boolean) {
  const { ref, admitted } = useViewportAdmission(enabled);
  const startup = useLibraryStartup();
  const [session] = useState(getSessionVersion);
  const currentSession = useSyncExternalStore(onAuthChange, getSessionVersion);
  const active = session === currentSession;
  const query = useQuery({
    ...modelDetailOptions(id),
    enabled: enabled && admitted && active && startup.canLoad("card-details"),
  });
  return { ref, admitted: admitted && active, data: active ? query.data : undefined };
}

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
