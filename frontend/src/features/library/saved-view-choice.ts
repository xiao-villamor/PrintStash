import { useState } from "react";
import type { SavedViewCommand } from "@/features/library/saved-views";
import { uiText } from "@/lib/locale";
import { getSessionVersion } from "@/lib/session-transport";
import { toast } from "@/lib/toast";
import type { CollectionNodeRead, SavedViewRead } from "@/types";

type SettledUse = (view: SavedViewRead) => void;

function isSettled(view: SavedViewRead): boolean {
  return view.destination === "library" || view.destination === "collection";
}

/** A name no other view has, for the copy of one called `name`. */
export function savedViewCopyName(name: string, views: readonly SavedViewRead[]): string {
  const used = new Set(views.map((view) => view.name.toLowerCase()));
  let candidate = uiText("{value1} copy", { value1: name });
  let suffix = 2;
  while (used.has(candidate.toLowerCase()))
    candidate = uiText("{value1} copy {value2}", { value1: name, value2: String(suffix++) });
  return candidate;
}

export type SavedViewChoice = ReturnType<typeof useSavedViewChoice>;

/**
 * Holds back a view whose collection is not known until someone says which one it
 * is, and remembers the answer. Nothing is opened or copied on a guess.
 */
export function useSavedViewChoice(
  change: (command: SavedViewCommand) => Promise<SavedViewRead | void>,
) {
  const [asking, setAsking] = useState<{ view: SavedViewRead; use: SettledUse } | null>(null);
  const [busy, setBusy] = useState(false);
  return {
    view: asking?.view ?? null,
    busy,
    settle(view: SavedViewRead, use: SettledUse) {
      if (isSettled(view)) use(view);
      else setAsking({ view, use });
    },
    cancel: () => setAsking(null),
    async choose(collection: CollectionNodeRead | null) {
      if (!asking || busy) return;
      const started = getSessionVersion();
      setBusy(true);
      try {
        const settled = await change({
          kind: "update",
          id: asking.view.id,
          payload: {
            filters: {
              ...asking.view.filters,
              collection: collection?.path ?? null,
              collection_id: collection?.id ?? null,
            },
          },
        });
        if (started !== getSessionVersion()) return;
        setAsking(null);
        if (settled) asking.use(settled);
      } catch (error) {
        if (started === getSessionVersion()) toast.error(error);
      } finally {
        setBusy(false);
      }
    },
  };
}
