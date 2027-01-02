import { createContext, useContext } from "react";

import { useFeatureText, type FeatureText } from "@/lib/feature-text";
import type english from "./messages/en.json";

type InventoryMessage = keyof typeof english;
export type InventoryText = FeatureText<InventoryMessage>;

const loaders = import.meta.glob<Record<InventoryMessage, string>>("./messages/*.json", {
  import: "default",
});

export const InventoryTextContext = createContext<InventoryText | null>(null);

export function useLoadedInventoryText(): InventoryText | null {
  return useFeatureText("inventory", loaders);
}

export function useInventoryText(): InventoryText {
  const text = useContext(InventoryTextContext);
  if (!text) throw new Error("inventory_text_outside_words");
  return text;
}
