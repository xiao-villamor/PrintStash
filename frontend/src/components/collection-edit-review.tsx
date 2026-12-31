import { useEffect, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";

import { CopyTextButton } from "@/components/copy-text-button";
import { Button } from "@/components/ui/button";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import { queryKeys } from "@/lib/query-client";
import { toast } from "@/lib/toast";
import type { EditingBase } from "@/types/editing";

function KeepEditingButton({ busy, onClick }: { busy: boolean; onClick: () => void }) {
  return (
    <Button type="button" variant="outline" size="sm" disabled={busy} onClick={onClick}>
      {uiText("documents.keepEditing")}
    </Button>
  );
}

function Version({ title, copyLabel, text }: { title: string; copyLabel: string; text: string }) {
  return (
    <section aria-label={title} className="space-y-2">
      <div className="flex min-h-8 items-center justify-between gap-2">
        <h3 className="font-semibold">{title}</h3>
        {text !== "" && <CopyTextButton text={text} label={copyLabel} />}
      </div>
      <pre className="max-h-48 overflow-auto font-sans text-sm whitespace-pre-wrap wrap-anywhere">
        {text || uiText("None")}
      </pre>
    </section>
  );
}

/**
 * Shows what is saved now beside a Collection draft refused as stale. The draft
 * stays with its editor, which gives it up, sends it again on top of the version
 * shown here, or takes it back unchanged. Both texts can be copied first.
 */
export function CollectionEditReview<Latest extends EditingBase>({
  busy,
  read,
  text,
  draft,
  onUseLatest,
  onSaveDraft,
  onKeepEditing,
}: {
  busy: boolean;
  read: (signal: AbortSignal) => Promise<Latest>;
  text: (latest: Latest) => string;
  draft: string;
  onUseLatest: (latest: Latest) => void;
  onSaveDraft: (latest: Latest) => Promise<void>;
  onKeepEditing: () => void;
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
        <div className="space-y-3">
          <Version
            title={uiText("documents.yourVersion")}
            copyLabel={uiText("documents.copyYours")}
            text={draft}
          />
          <Version
            title={uiText("library.latestVersion")}
            copyLabel={uiText("documents.copySaved")}
            text={text(latest)}
          />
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
            <KeepEditingButton busy={busy} onClick={onKeepEditing} />
          </div>
        </div>
      ) : (
        <div className="flex flex-wrap gap-2">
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
          <KeepEditingButton busy={busy} onClick={onKeepEditing} />
        </div>
      )}
    </div>
  );
}
