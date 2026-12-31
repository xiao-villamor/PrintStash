import { useCallback, useEffect, useRef, useState } from "react";
import { requestKey } from "@/lib/request-key";
import {
  dropExpiredDrafts,
  isDraftStored,
  ownerPrefix,
  removeStoredDraft,
  writeDraft,
  type DraftContent,
  type DraftOwner,
  type StoredDraft,
} from "./draft-storage";

const WRITE_DELAY_MS = 300;

/**
 * Keeps an unsaved draft in this browser until it is saved or discarded, so that a
 * closed tab or an ended session loses nothing. Each open editor writes its own copy,
 * and puts it back when another tab removes it while the text is still here.
 */
export function useKeptDraft(owner: DraftOwner | null, draft: DraftContent | null) {
  const [editor] = useState(requestKey);
  const key = owner && `${ownerPrefix(owner)}${editor}`;
  const hasDraft = draft !== null;
  const [refused, setRefused] = useState(false);
  const current = useRef<{ key: string; draft: DraftContent } | null>(null);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const flush = useCallback(() => {
    const waiting = timer.current !== null;
    if (timer.current !== null) clearTimeout(timer.current);
    timer.current = null;
    if (current.current === null) return;
    const { key: copy, draft: text } = current.current;
    if (waiting || !isDraftStored(copy)) setRefused(!writeDraft(copy, text));
  }, []);

  useEffect(dropExpiredDrafts, []);

  useEffect(() => {
    if (key === null || draft === null) return;
    current.current = { key, draft };
    timer.current ??= setTimeout(flush, WRITE_DELAY_MS);
  }, [key, draft, flush]);

  useEffect(() => {
    if (key === null) return;
    if (!hasDraft) {
      current.current = null;
      removeStoredDraft(key);
      return;
    }
    window.addEventListener("pagehide", flush);
    window.addEventListener("storage", flush);
    return () => {
      window.removeEventListener("pagehide", flush);
      window.removeEventListener("storage", flush);
      flush();
    };
  }, [key, hasDraft, flush]);

  return {
    key,
    refused: hasDraft && refused,
    adopt({ key: found, ...content }: StoredDraft) {
      if (key !== null && writeDraft(key, content)) removeStoredDraft(found);
    },
    forget() {
      current.current = null;
      if (key !== null) removeStoredDraft(key);
    },
  };
}
