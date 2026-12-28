import { useMutation } from "@tanstack/react-query";
import { ArrowLeft } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import type { ScopeChoices } from "@/components/statistics/dashboard-panel";
import { ImportDashboardForm } from "@/components/statistics/import-dashboard-form";
import { ImportDashboardPreview } from "@/components/statistics/import-dashboard-preview";
import { ImportDashboardSource } from "@/components/statistics/import-dashboard-source";
import { Button } from "@/components/ui/button";
import { previewDashboardImport, type Dashboard } from "@/lib/api/dashboards";
import { importSubjects, matchedTargets, type ImportTargets } from "@/lib/dashboard-import";
import { parseApiError, userMessage } from "@/lib/errors";
import { readJsonFile, UnreadableJsonFile } from "@/lib/json-file";
import { uiText } from "@/lib/locale";
import type { OverviewWindows } from "@/lib/statistics-overview";

function readError(error: Error) {
  return error instanceof UnreadableJsonFile || parseApiError(error).status === 422
    ? uiText("dashboards.importUnreadable")
    : userMessage(error);
}

/** Loads a dashboard file, asks what its printers and collections are here, and stores it. */
export function ImportDashboard({
  choices,
  windows,
  currency,
  onClose,
  onImported,
}: {
  choices: ScopeChoices;
  windows: OverviewWindows | null;
  currency: string | null;
  onClose: () => void;
  onImported: (dashboard: Dashboard) => void;
}) {
  const heading = useRef<HTMLHeadingElement>(null);
  const [targets, setTargets] = useState<ImportTargets>(new Map());
  const read = useMutation({
    mutationFn: async (source: File | string) => {
      const file = await readJsonFile(source);
      return {
        name: source instanceof File ? source.name : uiText("dashboards.importPasted"),
        file,
        preview: await previewDashboardImport(file),
      };
    },
    onSuccess: ({ preview }) => setTargets(matchedTargets(importSubjects(preview))),
  });
  useEffect(() => heading.current?.focus(), [read.isSuccess]);
  return (
    <section aria-labelledby="import-dashboard">
      <Button
        type="button"
        variant="ghost"
        size="sm"
        className="-ml-3 pointer-coarse:h-11"
        onClick={onClose}
      >
        <ArrowLeft aria-hidden className="size-4" />
        {uiText("dashboards.tab")}
      </Button>
      <div className="mt-3">
        <h2
          id="import-dashboard"
          ref={heading}
          tabIndex={-1}
          className="text-lg font-semibold outline-none"
        >
          {uiText("dashboards.importTitle")}
        </h2>
        <p className="mt-1 mb-6 text-sm text-muted-foreground">
          {uiText("dashboards.importSubtitle")}
        </p>
        {read.isSuccess ? (
          <div className="grid items-start gap-8 @min-[64rem]/page:grid-cols-[minmax(20rem,28rem)_minmax(0,1fr)]">
            <ImportDashboardForm
              source={read.data.name}
              file={read.data.file}
              preview={read.data.preview}
              choices={choices}
              targets={targets}
              onTargets={setTargets}
              onReplace={read.reset}
              onCancel={onClose}
              onImported={onImported}
            />
            <ImportDashboardPreview
              panels={read.data.preview.panels}
              subjects={importSubjects(read.data.preview)}
              targets={targets}
              windows={windows}
              currency={currency}
            />
          </div>
        ) : (
          <ImportDashboardSource
            busy={read.isPending}
            error={read.isError ? readError(read.error) : null}
            onLoad={(source) => read.mutate(source)}
            onCancel={onClose}
          />
        )}
      </div>
    </section>
  );
}
