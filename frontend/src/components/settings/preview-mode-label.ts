import { uiText } from "@/lib/locale";
import type { PreviewMode } from "@/types/config";

export function previewModeLabel(mode: PreviewMode): string {
  return uiText(
    mode === "single"
      ? "One thumbnail"
      : mode === "oblique"
        ? "Angle views"
        : "Angle views + top and bottom",
  );
}
