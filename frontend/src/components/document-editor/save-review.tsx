import type { ReactNode } from "react";

import { CopyTextButton } from "@/components/copy-text-button";
import { DocumentVisibilitySummary } from "@/components/document-visibility-select";
import { Button } from "@/components/ui/button";
import { userMessage } from "@/lib/errors";
import { useUiLocale } from "@/lib/i18n";
import { uiText, type MessageKey } from "@/lib/locale";
import { changedFields, type DocumentField, type DocumentFields } from "./draft";

const FIELD_LABELS = {
  name: "documents.name",
  body: "Markdown source",
  model_visibility: "documents.showIn",
} as const satisfies Record<DocumentField, MessageKey>;

function FieldValue({ field, fields }: { field: DocumentField; fields: DocumentFields }) {
  if (field === "model_visibility")
    return fields.model_visibility && <DocumentVisibilitySummary value={fields.model_visibility} />;
  return (
    <pre
      tabIndex={0}
      className="max-h-48 overflow-auto rounded-md border border-border bg-background p-3 font-mono text-sm whitespace-pre-wrap wrap-anywhere focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
    >
      {fields[field]}
    </pre>
  );
}

function Version({
  title,
  copyLabel,
  shown,
  fields,
}: {
  title: string;
  copyLabel: string;
  shown: readonly DocumentField[];
  fields: DocumentFields;
}) {
  const text = shown
    .flatMap((field) => (field === "model_visibility" ? [] : [fields[field]]))
    .join("\n\n");
  return (
    <section aria-label={title} className="min-w-0 space-y-3">
      <div className="flex min-h-8 items-center justify-between gap-2">
        <h2 className="font-semibold">{title}</h2>
        {text !== "" && <CopyTextButton text={text} label={copyLabel} />}
      </div>
      {shown.map((field) => (
        <div key={field} className="space-y-1">
          <h3 className="text-xs text-muted-foreground">{uiText(FIELD_LABELS[field])}</h3>
          <FieldValue field={field} fields={fields} />
        </div>
      ))}
    </section>
  );
}

/**
 * Sets a refused draft beside what is saved now. The draft stays as it is until
 * one of the three choices is taken, and going back to the editor changes neither.
 */
export function DocumentSaveReview({
  reason,
  read,
  draft,
  conflicts,
  busy,
  canSave,
  onSaveMine,
  onUseSaved,
  onKeepEditing,
}: {
  reason: ReactNode;
  read:
    | { state: "loading" }
    | { state: "failed"; error: unknown; retry: () => void }
    | { state: "ready"; saved: DocumentFields };
  draft: DocumentFields;
  conflicts: readonly DocumentField[];
  busy: boolean;
  canSave: boolean;
  onSaveMine: () => void;
  onUseSaved: () => void;
  onKeepEditing: () => void;
}) {
  useUiLocale();
  const shown =
    read.state !== "ready"
      ? []
      : conflicts.length > 0
        ? conflicts
        : changedFields(read.saved, draft);
  return (
    <div
      role="alert"
      className="max-h-1/2 shrink-0 space-y-3 overflow-y-auto border-b border-border p-4 text-sm"
    >
      <p>{reason}</p>
      {read.state === "loading" && <p aria-busy="true">{uiText("Loading…")}</p>}
      {read.state === "failed" && <p>{userMessage(read.error)}</p>}
      {read.state === "ready" && (
        <div className="grid grid-cols-1 gap-4 @min-[60rem]/document:grid-cols-2">
          <Version
            title={uiText("documents.yourVersion")}
            copyLabel={uiText("documents.copyYours")}
            shown={shown}
            fields={draft}
          />
          <Version
            title={uiText("documents.latestVersion")}
            copyLabel={uiText("documents.copySaved")}
            shown={shown}
            fields={read.saved}
          />
        </div>
      )}
      <div className="flex flex-wrap gap-2">
        {read.state === "ready" && (
          <>
            <Button size="sm" loading={busy} disabled={!canSave} onClick={onSaveMine}>
              {uiText("documents.saveMine")}
            </Button>
            <Button variant="outline" size="sm" disabled={busy} onClick={onUseSaved}>
              {uiText("documents.useSaved")}
            </Button>
          </>
        )}
        {read.state === "failed" && (
          <Button variant="outline" size="sm" onClick={read.retry}>
            {uiText("Retry")}
          </Button>
        )}
        <Button variant="outline" size="sm" disabled={busy} onClick={onKeepEditing}>
          {uiText("documents.keepEditing")}
        </Button>
      </div>
    </div>
  );
}
