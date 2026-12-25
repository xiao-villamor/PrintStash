import { useState } from "react";
import { uiText } from "@/lib/locale";
import {
  readPreviewPreferences,
  writePreviewPreferences,
  type PreviewPreferences,
} from "@/lib/preview-preferences";
import { toast } from "@/lib/toast";

export type ViewerPreferences = ReturnType<typeof useViewerPreferences>;

/**
 * This browser's viewer choices. They are stored as one record that three sections
 * edit, so a section writes over the latest record and not over its own copy.
 */
export function useViewerPreferences() {
  const [values, setValues] = useState(readPreviewPreferences);
  function save(patch: Partial<PreviewPreferences>) {
    const next = { ...values, ...patch };
    setValues(next);
    writePreviewPreferences(next);
    toast.success(uiText("Preview settings saved for this browser."));
  }
  return { values, save };
}
