import { useFeatureText, type FeatureText } from "@/lib/feature-text";
import type english from "./messages/en.json";

type BedMessage = keyof typeof english;
export type BedText = FeatureText<BedMessage>;

const loaders = import.meta.glob<Record<BedMessage, string>>("./messages/*.json", {
  import: "default",
});

export function useBedText(): BedText | null {
  return useFeatureText("bed", loaders);
}
