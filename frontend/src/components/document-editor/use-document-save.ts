import { useState } from "react";

import { ApiError, parseApiError } from "@/lib/errors";
import { uiText } from "@/lib/locale";
import type { useDocumentMutations } from "@/lib/queries/documents";
import { getSessionVersion } from "@/lib/session-transport";
import { toast } from "@/lib/toast";
import { useLatest } from "@/lib/use-latest";
import type { DocumentRead } from "@/types";
import {
  changedFields,
  combineDraft,
  documentFields,
  draftChanges,
  yieldDraft,
  type DocumentFields,
} from "./draft";
import type { DocumentDraft } from "./use-document-draft";

type Attempt =
  | { kind: "conflict" }
  | { kind: "uncertain"; submitted: ReturnType<typeof draftChanges> };
type Settled = "no" | "combined" | "decided";
type Review = Attempt & { place: string; read: "loading" | "ready" | "failed" };
export type SaveRecovery = { place: string; kind: "access" } | Review;

function isAccessError(error: Error | null): boolean {
  return error instanceof ApiError && [401, 403, 404].includes(error.status);
}

function holds(saved: DocumentFields, submitted: ReturnType<typeof draftChanges>): boolean {
  return changedFields(saved, { ...saved, ...submitted }).length === 0;
}

/**
 * Saves changes to an existing Document under the version they started from.
 *
 * A refused save reads the newer version. Changes to different fields are combined
 * and sent once more under that version. The same field changed on both sides, or a
 * further change in between, waits for a decision.
 */
export function useDocumentSave({
  place,
  documentId,
  draft,
  update,
  refetch,
  onSaved,
}: {
  place: string;
  documentId: number;
  draft: DocumentDraft;
  update: ReturnType<typeof useDocumentMutations>["update"];
  refetch: () => Promise<{ data: DocumentRead | undefined; error: Error | null }>;
  onSaved: () => void;
}) {
  const [recovery, setRecovery] = useState<SaveRecovery | null>(null);
  const placeRef = useLatest(place);

  function visit() {
    const session = getSessionVersion();
    return { session, isOver: () => getSessionVersion() !== session || placeRef.current !== place };
  }

  function finish() {
    draft.clear();
    setRecovery(null);
    onSaved();
  }

  async function send(
    base: DocumentRead,
    fields: DocumentFields,
    settled: Settled = "no",
  ): Promise<boolean> {
    const { session, isOver } = visit();
    const submitted = draftChanges(documentFields(base), fields);
    if (Object.keys(submitted).length === 0) {
      finish();
      return true;
    }
    try {
      await update.mutateAsync({
        session,
        id: documentId,
        editVersion: { edit_epoch: base.edit_epoch, edit_version: base.edit_version },
        payload: submitted,
      });
    } catch (caught) {
      const error = parseApiError(caught);
      if (isOver()) return false;
      if (error.status === 412 && error.code === "edit_conflict")
        return settled === "no" ? combine(base, fields) : review({ kind: "conflict" });
      if (error.status >= 500 || error.code === "network_unreachable")
        return review({ kind: "uncertain", submitted });
      if (isAccessError(error)) setRecovery({ place, kind: "access" });
      else toast.error(caught);
      return false;
    }
    if (isOver()) return false;
    finish();
    if (settled === "combined") toast.success(uiText("documents.combined"));
    return true;
  }

  async function combine(base: DocumentRead, fields: DocumentFields): Promise<boolean> {
    const { isOver } = visit();
    const { data: latest, error } = await refetch();
    if (isOver()) return false;
    const merged = latest && combineDraft(documentFields(base), fields, documentFields(latest));
    if (
      error ||
      !latest ||
      !merged ||
      merged.conflicts.length ||
      latest.edit_epoch !== base.edit_epoch
    )
      return settle({ kind: "conflict" }, latest, error);
    draft.start(latest, merged.fields);
    return send(latest, merged.fields, "combined");
  }

  async function review(attempt: Attempt): Promise<boolean> {
    const { isOver } = visit();
    setRecovery({ place, ...attempt, read: "loading" });
    const { data, error } = await refetch();
    return isOver() ? false : settle(attempt, data, error);
  }

  function settle(
    attempt: Attempt,
    latest: DocumentRead | undefined,
    error: Error | null,
  ): boolean {
    if (isAccessError(error)) {
      setRecovery({ place, kind: "access" });
      return false;
    }
    if (error || !latest) {
      setRecovery({ place, ...attempt, read: "failed" });
      return false;
    }
    if (attempt.kind === "uncertain" && holds(documentFields(latest), attempt.submitted)) {
      finish();
      toast.success(uiText("documents.saveConfirmed"));
      return true;
    }
    setRecovery({ place, ...attempt, read: "ready" });
    return false;
  }

  function saveMine(latest: DocumentRead): Promise<boolean> {
    if (!draft.base || !draft.fields) return Promise.resolve(false);
    const { fields } = combineDraft(
      documentFields(draft.base),
      draft.fields,
      documentFields(latest),
    );
    draft.start(latest, fields);
    setRecovery(null);
    return send(latest, fields, "decided");
  }

  function takeSaved(latest: DocumentRead) {
    if (!draft.base || !draft.fields) return;
    const saved = documentFields(latest);
    draft.start(latest, yieldDraft(documentFields(draft.base), draft.fields, saved));
    setRecovery(null);
  }

  const active = recovery?.place === place ? recovery : null;
  return {
    recovery: active,
    send,
    saveMine,
    takeSaved,
    retryReview: () => active && active.kind !== "access" && void review(active),
    closeReview: () => setRecovery(null),
  };
}
