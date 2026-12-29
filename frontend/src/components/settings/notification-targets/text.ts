import { useFeatureText, type FeatureText } from "@/lib/feature-text";
import type english from "./messages/en.json";

type TargetMessage = keyof typeof english;
export type TargetText = FeatureText<TargetMessage>;

const loaders = import.meta.glob<Record<TargetMessage, string>>("./messages/*.json", {
  import: "default",
});

/** What the notification settings say about Bark, the group robots and a delivery. */
export function useTargetText(): TargetText | null {
  return useFeatureText("notification-targets", loaders);
}
