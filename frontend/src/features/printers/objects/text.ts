import { useFeatureText, type FeatureText } from "@/lib/feature-text";
import type english from "./messages/en.json";

type ObjectMessage = keyof typeof english;
export type ObjectText = FeatureText<ObjectMessage>;

const loaders = import.meta.glob<Record<ObjectMessage, string>>("./messages/*.json", {
  import: "default",
});

/** The words of the list of objects in a print. */
export function useObjectText(): ObjectText | null {
  return useFeatureText("print-objects", loaders);
}
