import { useFeatureText, type FeatureText } from "@/lib/feature-text";
import type english from "./messages/en.json";

export type SliceMessage = keyof typeof english;
export type SliceText = FeatureText<SliceMessage>;

const loaders = import.meta.glob<Record<SliceMessage, string>>("./messages/*.json", {
  import: "default",
});

export function useSliceText(): SliceText | null {
  return useFeatureText("slicing", loaders);
}
