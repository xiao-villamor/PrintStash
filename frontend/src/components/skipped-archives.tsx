import { ChevronDown, ChevronRight } from "lucide-react";
import { useId } from "react";

import { Button } from "@/components/ui/button";
import { ARCHIVE_SKIP_REASONS } from "@/lib/archive-skip-reasons";
import { formatBytes } from "@/lib/format";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import type { SkippedArchive } from "@/types";

/** The archives inside a ZIP that were not opened, and why. */
export function SkippedArchives({
  archives,
  pathOf,
  open,
  onToggle,
}: {
  archives: readonly SkippedArchive[];
  pathOf: (path: string) => string;
  open: boolean;
  onToggle: () => void;
}) {
  useUiLocale();
  const listId = useId();
  return (
    <section aria-label={uiText("Archives not opened")}>
      <Button
        type="button"
        variant="ghost"
        className="w-full justify-start"
        aria-controls={listId}
        aria-expanded={open}
        onClick={onToggle}
      >
        {open ? (
          <ChevronDown className="h-4 w-4 shrink-0" aria-hidden />
        ) : (
          <ChevronRight className="h-4 w-4 shrink-0" aria-hidden />
        )}
        <span>{uiText("Archives not opened")}</span>{" "}
        <span className="ml-auto text-muted-foreground">{archives.length}</span>
      </Button>
      <div id={listId} hidden={!open}>
        <p className="px-3 pb-2 text-sm text-muted-foreground">
          {uiText("Their files can't be imported from this upload.")}
        </p>
        <ul className="max-h-48 divide-y divide-border overflow-y-auto overscroll-contain border-t border-border px-3">
          {archives.map((archive) => (
            <li
              key={archive.path}
              className="flex min-w-0 items-start justify-between gap-3 py-2 text-sm"
            >
              <span className="block min-w-0" title={pathOf(archive.path)}>
                <span className="block wrap-anywhere font-medium">
                  {archive.path.split("/").at(-1)}
                </span>
                <span className="block text-muted-foreground">
                  {uiText(ARCHIVE_SKIP_REASONS[archive.reason])}
                </span>
              </span>
              <span className="shrink-0 whitespace-nowrap text-right text-muted-foreground">
                {formatBytes(archive.size_bytes)}
              </span>
            </li>
          ))}
        </ul>
      </div>
    </section>
  );
}
