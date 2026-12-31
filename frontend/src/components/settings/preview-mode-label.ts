import { uiText } from "@/lib/locale";
import type { PreviewMode } from "@/types/config";

export function previewModeLabel(mode: PreviewMode): string {
  return uiText(
    mode === "single"
      ? "previews.anglesOne"
      : mode === "oblique"
        ? "previews.anglesFour"
        : "previews.anglesSix",
  );
}
