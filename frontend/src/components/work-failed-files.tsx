import { ChevronDown, ChevronRight } from "lucide-react";
import { useId, useState } from "react";

import { Button } from "@/components/ui/button";
import {
  derivativeFailureCause,
  derivativeFailureMessage,
  type DerivativeFailureCause,
} from "@/lib/derivative-failures";
import { derivativeKindLabel } from "@/lib/derivative-kind-label";
import { useUiLocale } from "@/lib/i18n";
import { Link } from "@/lib/link";
import { uiText } from "@/lib/locale";
import type { WorkFailedFile } from "@/types";

function byCause(file: WorkFailedFile): [DerivativeFailureCause, string[]][] {
  const causes = new Map<DerivativeFailureCause, string[]>();
  for (const { kind, reason } of file.operations) {
    const cause = derivativeFailureCause(reason);
    causes.set(cause, [...(causes.get(cause) ?? []), derivativeKindLabel(kind)]);
  }
  return [...causes];
}

/** Which outputs each file misses, grouped by the cause they share. */
export function WorkFailedFiles({ files, total }: { files: WorkFailedFile[]; total: number }) {
  const kinds = new Intl.ListFormat(useUiLocale(), { style: "narrow" });
  const [open, setOpen] = useState(false);
  const listId = useId();
  if (files.length === 0) return null;
  const Chevron = open ? ChevronDown : ChevronRight;
  return (
    <section aria-label={uiText("Files with something missing")} className="border-b">
      <Button
        type="button"
        variant="ghost"
        className="w-full justify-start"
        aria-controls={listId}
        aria-expanded={open}
        onClick={() => setOpen(!open)}
      >
        <Chevron className="h-4 w-4 shrink-0" aria-hidden />
        {uiText("work.failedFiles.show")}
      </Button>
      <div id={listId} hidden={!open}>
        <ul className="max-h-96 divide-y divide-border overflow-y-auto border-t">
          {files.map((file) => (
            <li key={file.file_id} className="space-y-2 px-4 py-3 sm:px-5">
              <div>
                <Link
                  href={`/models/${file.model_id}?tab=files`}
                  className="break-words text-sm font-medium hover:underline"
                >
                  {file.model_name}
                </Link>
                <p className="break-words text-xs text-muted-foreground">{file.filename}</p>
              </div>
              {byCause(file).map(([cause, labels]) => (
                <div key={cause} className="text-xs">
                  <p className="font-medium">{kinds.format(labels)}</p>
                  <p className="max-w-[80ch] text-muted-foreground">
                    {derivativeFailureMessage(cause)}
                  </p>
                </div>
              ))}
            </li>
          ))}
        </ul>
        {files.length < total && (
          <p className="border-t px-4 py-3 text-xs text-muted-foreground sm:px-5">
            {uiText("work.failedFiles.partial", { shown: files.length, total })}
          </p>
        )}
      </div>
    </section>
  );
}
