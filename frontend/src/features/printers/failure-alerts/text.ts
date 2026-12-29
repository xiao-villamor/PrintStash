import { useFeatureText, type FeatureText } from "@/lib/feature-text";
import type english from "./messages/en.json";

export type FailureModelMessage = keyof typeof english;
export type FailureModelText = FeatureText<FailureModelMessage>;

const loaders = import.meta.glob<Record<FailureModelMessage, string>>("./messages/*.json", {
  import: "default",
});

/** What the settings and first-run setup say about the model PrintStash runs. */
export function useFailureModelText(): FailureModelText | null {
  return useFeatureText("failure-model", loaders);
}
