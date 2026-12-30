import type { ReactNode } from "react";

/**
 * What stands in for a figure the printer did not report. It is a word, so it
 * takes the text face and a quiet weight inside a reading set in mono.
 */
export function MissingReading({ children }: { children: ReactNode }) {
  return <span className="font-sans text-sm font-medium text-muted-foreground">{children}</span>;
}
