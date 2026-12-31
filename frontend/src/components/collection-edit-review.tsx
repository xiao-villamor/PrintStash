import { useEffect, useRef, useState, type ReactNode } from "react";
import { useQueryClient } from "@tanstack/react-query";

import { Button } from "@/components/ui/button";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import { queryKeys } from "@/lib/query-client";
import { toast } from "@/lib/toast";
import type { EditingBase } from "@/types/editing";

/**
 * Shows what is saved now beside a Collection draft refused as stale. The draft
 * stays with its editor, which either gives it up or sends it again on top of
 * the version shown here.
 */
export function CollectionEditReview<Latest extends EditingBase>({
  busy,
  read,
  show,
  onUseLatest,
  onSaveDraft,
}: {
  busy: boolean;
  read: (signal: AbortSignal) => Promise<Latest>;
  show: (latest: Latest) => ReactNode;
  onUseLatest: (latest: Latest) => void;
  onSaveDraft: (latest: Latest) => Promise<void>;
}) {
  useUiLocale();
  const client = useQueryClient();
  const [latest, setLatest] = useState<Latest | null>(null);
  const [reading, setReading] = useState(false);
  const request = useRef<AbortController | null>(null);
  useEffect(() => () => request.current?.abort(), []);

  async function review() {
    const controller = new AbortController();
    request.current?.abort();
    request.current = controller;
    setReading(true);
    try {
      const current = await read(controller.signal);
      if (!controller.signal.aborted) setLatest(current);
    } catch (error) {
      if (!controller.signal.aborted) toast.error(error);
    } finally {
      if (!controller.signal.aborted) setReading(false);
    }
  }

  function useLatest(current: Latest) {
    void client.invalidateQueries({ queryKey: queryKeys.collections });
    onUseLatest(current);
  }

  async function saveDraft(base: Latest) {
    await onSaveDraft(base);
    setLatest(null);
  }

  return (
    <div
      role="alert"
      className="min-w-0 space-y-3 rounded border border-border bg-muted p-3 text-sm text-foreground"
    >
      <p>{uiText("library.editConflict")}</p>
      {latest ? (
        <section aria-label={uiText("library.latestVersion")} className="space-y-3">
          <h3 className="font-semibold">{uiText("library.latestVersion")}</h3>
          {show(latest)}
          <div className="flex flex-wrap gap-2">
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={busy}
              onClick={() => useLatest(latest)}
            >
              {uiText("library.useLatest")}
            </Button>
            <Button
              type="button"
              size="sm"
              className="h-auto min-h-8 whitespace-normal"
              loading={busy}
              onClick={() => void saveDraft(latest)}
            >
              {uiText("library.retryDraft")}
            </Button>
          </div>
        </section>
      ) : (
        <Button
          type="button"
          variant="outline"
          size="sm"
          loading={reading}
          disabled={busy}
          onClick={() => void review()}
        >
          {uiText("library.reviewLatest")}
        </Button>
      )}
    </div>
  );
}
