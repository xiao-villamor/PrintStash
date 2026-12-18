import { useState } from "react";
import { Button } from "@/components/ui/button";
import { uiText } from "@/lib/locale";
import type { DesignVersionRead } from "@/types";
import { versionName, versionTag } from "./version-format";

const KEPT = (modelId: number) => `printstash.designVersions.kept.${modelId}`;

/** The suggestion this viewer chose to keep the active version over, if any. */
function keptSuggestion(modelId: number): number | null {
  try {
    const stored = Number(localStorage.getItem(KEPT(modelId)));
    return Number.isInteger(stored) && stored > 0 ? stored : null;
  } catch {
    return null;
  }
}

function keepSuggestion(modelId: number, versionId: number) {
  try {
    localStorage.setItem(KEPT(modelId), String(versionId));
  } catch {
    // Without storage the suggestion simply returns on the next visit.
  }
}

/**
 * Names a newer version that has printed well, so it is not left inactive by
 * oversight. Activating still goes through the confirmation; keeping the
 * active version hides this suggestion until another version qualifies.
 */
export function ActivationSuggestion({
  modelId,
  suggested,
  active,
  onActivate,
}: {
  modelId: number;
  suggested: DesignVersionRead;
  active: DesignVersionRead;
  onActivate: (version: DesignVersionRead) => void;
}) {
  const [kept, setKept] = useState(() => keptSuggestion(modelId));
  if (kept === suggested.id) return null;
  return (
    <div
      role="note"
      aria-label={uiText("designVersions.suggestion")}
      className="flex flex-wrap items-center gap-x-3 gap-y-2 rounded-lg border border-border bg-card p-3"
    >
      <p className="min-w-0 flex-1 text-sm text-foreground">
        {uiText("designVersions.suggestActivate", {
          version: versionName(suggested),
          active: versionTag(active),
        })}
      </p>
      <div className="flex shrink-0 gap-2">
        <Button
          type="button"
          variant="ghost"
          size="sm"
          onClick={() => {
            keepSuggestion(modelId, suggested.id);
            setKept(suggested.id);
          }}
        >
          {uiText("designVersions.keepActive", { version: versionTag(active) })}
        </Button>
        <Button type="button" size="sm" onClick={() => onActivate(suggested)}>
          {uiText("designVersions.activate", { version: versionTag(suggested) })}
        </Button>
      </div>
    </div>
  );
}
