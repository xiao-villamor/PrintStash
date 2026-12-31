import { createContext, useContext } from "react";

import { useFeatureText, type FeatureText } from "@/lib/feature-text";
import type english from "./messages/en.json";

type CareMessage = keyof typeof english;
export type CareText = FeatureText<CareMessage>;

const loaders = import.meta.glob<Record<CareMessage, string>>("./messages/*.json", {
  import: "default",
});

export const CareTextContext = createContext<CareText | null>(null);

export function useLoadedCareText(): CareText | null {
  return useFeatureText("care", loaders);
}

/** The words about care, inside `CareWords`. */
export function useCareText(): CareText {
  const text = useContext(CareTextContext);
  if (!text) throw new Error("care_text_outside_words");
  return text;
}
