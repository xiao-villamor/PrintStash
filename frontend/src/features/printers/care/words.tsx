import type { ReactNode } from "react";

import { CareTextContext, useLoadedCareText } from "./text";

/** Shows its children once the words about care have arrived. */
export function CareWords({ children, fallback }: { children: ReactNode; fallback: ReactNode }) {
  const text = useLoadedCareText();
  return text ? <CareTextContext value={text}>{children}</CareTextContext> : fallback;
}
