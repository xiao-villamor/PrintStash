import { useCallback, useEffect, useRef, useState } from "react";
import { effectiveLibraryView, sameLibraryFilters } from "@/features/library/filters";
import type { SavedViewCommand, useSavedViews } from "@/features/library/saved-views";
import { savedViewCopyName, useSavedViewChoice } from "@/features/library/saved-view-choice";
import { uiText, type MessageKey } from "@/lib/locale";
import { getSessionVersion, requireSessionVersion } from "@/lib/session-transport";
import { toast } from "@/lib/toast";
import type { SavedViewRead } from "@/types";
import type { LibraryAddress } from "./use-library-address";
import type { LibrarySelection } from "./use-library-selection";

export type LibrarySavedViews = ReturnType<typeof useLibrarySavedViews>;

/**
 * The chosen saved view and the draft of a new one, both owned by the session
 * that opened them. `applied` counts applied views: each one restarts the filter
 * picker.
 */
export function useLibrarySavedViews(
  { session, query, views, mutation }: ReturnType<typeof useSavedViews>,
  { filters, applyFilters }: LibraryAddress,
  { clearItems }: Pick<LibrarySelection, "clearItems">,
  isAdmin: boolean,
) {
  const [selection, setSelection] = useState<{ session: number; id: number } | null>(null);
  const activeId = selection?.session === session ? selection.id : null;
  const [applied, setApplied] = useState(0);
  const [draftOpen, setDraftOpen] = useState(false);
  const [draftName, setDraftName] = useState("");
  const [draftBusy, setDraftBusy] = useState(false);
  const [draftSession, setDraftSession] = useState(session);
  const draftRevision = useRef(0);

  const choice = useSavedViewChoice(mutation.mutateAsync);
  const { settle } = choice;
  const open = useCallback(
    (view: SavedViewRead) => {
      setApplied((revision) => revision + 1);
      setSelection({ session, id: view.id });
      clearItems();
      applyFilters(view.filters);
    },
    [session, clearItems, applyFilters],
  );
  const apply = (view: SavedViewRead) => settle(view, open);
  useEffect(() => {
    function selectFromPane(event: Event) {
      if (!(event instanceof CustomEvent) || !Number.isSafeInteger(event.detail)) return;
      const view = views.find((item) => item.id === event.detail);
      if (view) settle(view, open);
    }
    window.addEventListener("printstash:select-saved-view", selectFromPane);
    return () => window.removeEventListener("printstash:select-saved-view", selectFromPane);
  }, [views, settle, open]);

  function closeDraft() {
    setDraftOpen(false);
    setDraftName("");
  }
  async function saveDraft() {
    const name = draftName.trim();
    if (!name || draftBusy) return;
    const started = getSessionVersion();
    const revision = draftRevision.current;
    setDraftBusy(true);
    try {
      await mutation.mutateAsync({ kind: "create", name, filters });
      requireSessionVersion(started);
      if (revision === draftRevision.current) closeDraft();
      toast.success(uiText("View saved"));
    } catch (error) {
      if (started === getSessionVersion()) toast.error(error);
    } finally {
      if (started === getSessionVersion()) setDraftBusy(false);
    }
  }
  async function manage(command: SavedViewCommand, success: MessageKey) {
    const started = getSessionVersion();
    try {
      await mutation.mutateAsync(command);
      requireSessionVersion(started);
      if (command.kind === "delete")
        setSelection((current) => (current?.id === command.id ? null : current));
      toast.success(uiText(success));
    } catch (error) {
      if (started === getSessionVersion()) toast.error(error);
      throw error;
    }
  }

  const active = views.find((view) => view.id === activeId) ?? null;
  return {
    session,
    views,
    activeId,
    applied,
    modified: active !== null && !sameLibraryFilters(active.filters, filters, isAdmin),
    readState: query.isError
      ? {
          status: "error" as const,
          retry: () => {
            void query.refetch();
          },
        }
      : { status: query.isPending ? ("loading" as const) : ("ready" as const) },
    apply,
    update: (view: SavedViewRead) =>
      manage({ kind: "update", id: view.id, payload: { filters } }, "savedView.updateSuccess"),
    rename: (view: SavedViewRead, name: string) =>
      manage({ kind: "update", id: view.id, payload: { name } }, "savedView.renameSuccess"),
    async duplicate(view: SavedViewRead) {
      const copy = (settled: SavedViewRead) =>
        manage(
          {
            kind: "create",
            name: savedViewCopyName(settled.name, views),
            filters: effectiveLibraryView(settled.filters, isAdmin),
          },
          "savedView.duplicateSuccess",
        );
      settle(view, (settled) => void copy(settled).catch(() => {}));
    },
    choice,
    remove: (view: SavedViewRead) =>
      manage({ kind: "delete", id: view.id }, "savedView.deleteSuccess"),
    draft: {
      open: draftOpen && draftSession === session,
      name: draftName,
      busy: draftBusy,
      start() {
        draftRevision.current += 1;
        setDraftSession(session);
        setDraftName("");
        setDraftBusy(false);
        setDraftOpen(true);
      },
      rename(name: string) {
        draftRevision.current += 1;
        setDraftName(name);
      },
      close: closeDraft,
      save: saveDraft,
    },
  };
}
