import { useFeatureText, type FeatureText } from "@/lib/feature-text";
import type english from "./messages/en.json";

type TelegramMessage = keyof typeof english;
export type TelegramText = FeatureText<TelegramMessage>;

const loaders = import.meta.glob<Record<TelegramMessage, string>>("./messages/*.json", {
  import: "default",
});

export function useTelegramText(): TelegramText | null {
  return useFeatureText("telegram", loaders);
}
