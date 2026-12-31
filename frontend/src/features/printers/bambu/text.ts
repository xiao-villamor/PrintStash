import { useFeatureText, type FeatureText } from "@/lib/feature-text";
import type english from "./messages/en.json";

export type BambuMessage = keyof typeof english;
export type BambuText = FeatureText<BambuMessage>;

const loaders = import.meta.glob<Record<BambuMessage, string>>("./messages/*.json", {
  import: "default",
});

/** The words of the controls that only Bambu Lab printers have. */
export function useBambuText(): BambuText | null {
  return useFeatureText("bambu", loaders);
}
