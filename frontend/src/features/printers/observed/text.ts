import { useFeatureText, type FeatureText } from "@/lib/feature-text";
import type english from "./messages/en.json";

export type ObservedMessage = keyof typeof english;
export type ObservedText = FeatureText<ObservedMessage>;

const loaders = import.meta.glob<Record<ObservedMessage, string>>("./messages/*.json", {
  import: "default",
});

/** What the printer pages say about a printer's condition. */
export function useObservedText(): ObservedText | null {
  return useFeatureText("observed", loaders);
}
