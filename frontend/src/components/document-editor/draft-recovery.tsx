import { useState } from "react";

import { Button } from "@/components/ui/button";
import { timeAgo } from "@/lib/format";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import { startedFrom } from "./draft";
import {
  removeStoredDraft,
  storedDrafts,
  type DraftOwner,
  type StoredDraft,
} from "./draft-storage";
import type { EditableDocument } from "./use-document-draft";

/** Offers a draft that an interrupted visit left behind. Mount it once per owner. */
export function DocumentDraftRecovery({
  owner,
  document,
  editorKey,
  onRecover,
}: {
  owner: DraftOwner;
  document: EditableDocument;
  editorKey: string | null;
  onRecover: (draft: StoredDraft) => void;
}) {
  useUiLocale();
  const [drafts, setDrafts] = useState(() => storedDrafts(owner, editorKey));
  const draft = drafts.find(({ base }) => startedFrom(base, document));
  if (!draft) return null;
  return (
    <section
      aria-label={uiText("documents.recovery")}
      className="flex shrink-0 flex-wrap items-center gap-2 border-b border-border bg-muted px-4 py-3 text-sm"
    >
      <p className="min-w-0 flex-1 basis-60 wrap-anywhere">
        {uiText("documents.recoverDescription", {
          name: draft.fields.name,
          time: timeAgo(draft.savedAt),
        })}
      </p>
      <Button size="sm" onClick={() => onRecover(draft)}>
        {uiText("documents.recoverDraft")}
      </Button>
      <Button
        variant="outline"
        size="sm"
        onClick={() => {
          removeStoredDraft(draft.key);
          setDrafts((current) => current.filter(({ key }) => key !== draft.key));
        }}
      >
        {uiText("documents.discardDraft")}
      </Button>
    </section>
  );
}
