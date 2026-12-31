import { useId } from "react";

import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import type { ArchiveReviewDraft } from "@/lib/task-center";
import type { TrashedPieces } from "@/lib/use-trashed-pieces";

/** Ask what to do with chosen pieces that are in the Trash, before they are imported. */
export function ArchiveTrashedPieces({
  trash: { pieces, others },
  draft: { restoresTrashed = false },
  pathOf,
  disabled,
  onChange,
}: {
  trash: TrashedPieces;
  draft: ArchiveReviewDraft;
  pathOf: (name: string) => string;
  disabled: boolean;
  onChange: (edit: Partial<ArchiveReviewDraft>) => void;
}) {
  useUiLocale();
  const titleId = useId();
  if (pieces.length === 0) return null;
  return (
    <section
      aria-labelledby={titleId}
      className="space-y-3 rounded-md border border-warning/40 bg-warning/10 p-3 text-sm"
    >
      <h3 id={titleId} className="font-medium">
        {uiText("archive.trashed.title", { count: pieces.length })}
      </h3>
      <ul className="max-h-40 space-y-1 overflow-y-auto overscroll-contain">
        {pieces.map((piece) => (
          <li key={piece.entry_name} className="wrap-anywhere">
            {pathOf(piece.entry_name)}{" "}
            <span className="text-muted-foreground">
              {[piece.model_name, piece.collection_label].filter(Boolean).join(" · ")}
            </span>
          </li>
        ))}
      </ul>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <label className="flex items-start gap-2">
          <Checkbox
            ariaLabel={uiText("archive.trashed.restore")}
            checked={restoresTrashed}
            className="shrink-0"
            disabled={disabled}
            onChange={() => onChange({ restoresTrashed: !restoresTrashed })}
          />
          {uiText("archive.trashed.restore")}
        </label>
        <Button
          type="button"
          size="sm"
          variant="outline"
          disabled={disabled}
          onClick={() => onChange({ selected: others })}
        >
          {uiText("archive.trashed.leaveOut")}
        </Button>
      </div>
    </section>
  );
}
