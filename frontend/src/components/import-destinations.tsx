import { useId } from "react";

import type { Destination } from "@/lib/archive-plan";
import { uiText } from "@/lib/locale";

/** The full path of every Collection an import fills, before it is confirmed. */
export function ImportDestinations({ destinations }: { destinations: readonly Destination[] }) {
  const titleId = useId();
  if (destinations.length === 0) return null;
  return (
    <div className="space-y-2 rounded-md border border-border p-3 text-sm">
      <p id={titleId} className="font-medium">
        {uiText("archive.destinations")}
      </p>
      <ul
        aria-labelledby={titleId}
        className="max-h-40 space-y-1 overflow-y-auto overscroll-contain text-muted-foreground"
      >
        {destinations.map(({ path, count }) => (
          <li key={path} className="flex justify-between gap-3">
            <span className="min-w-0 wrap-anywhere text-foreground">
              {path ? path.split("/").join(" / ") : uiText("Vault root")}
            </span>
            <span className="shrink-0">{uiText("counts.files", { count })}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}
