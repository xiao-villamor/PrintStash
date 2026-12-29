import { useQuery } from "@tanstack/react-query";
import { Copy, Download } from "lucide-react";

import { Button } from "@/components/ui/button";
import { printerReportOptions } from "@/features/printers/queries";
import { saveBlob } from "@/lib/api/request";
import { userMessage } from "@/lib/errors";
import { copyValue } from "../copy-value";
import { useObservedText } from "../text";

/** The report someone else can read to help. It is shown in full before it is copied. */
export function DiagnosticReport({ printerId }: { printerId: number }) {
  const t = useObservedText();
  const { data, error, isFetching, refetch } = useQuery(printerReportOptions(printerId));
  if (!t) return null;
  const report = data && !isFetching ? JSON.stringify(data, null, 2) : null;
  return (
    <section aria-label={t("report.title")} className="printer-sections-panel">
      <header>
        <h2>{t("report.title")}</h2>
        <div className="flex flex-wrap gap-2">
          {report && (
            <>
              <Button size="xs" variant="outline" onClick={() => void copyValue(report)}>
                <Copy className="size-3.5" aria-hidden="true" />
                {t("report.copy")}
              </Button>
              <Button
                size="xs"
                variant="outline"
                onClick={() =>
                  saveBlob(
                    new Blob([report], { type: "application/json" }),
                    "printstash-printer-report.json",
                  )
                }
              >
                <Download className="size-3.5" aria-hidden="true" />
                {t("report.download")}
              </Button>
            </>
          )}
          <Button size="xs" loading={isFetching} onClick={() => void refetch()}>
            {t("report.create")}
          </Button>
        </div>
      </header>
      <div className="printer-sections-body space-y-2">
        <p className="text-sm text-muted-foreground">
          {isFetching ? t("report.preparing") : t("report.about")}
        </p>
        {error && !isFetching && (
          <p role="alert" className="text-sm text-destructive">
            {userMessage(error)}
          </p>
        )}
        {report && (
          <pre
            tabIndex={0}
            aria-label={t("report.title")}
            className="max-h-80 overflow-auto rounded-md border border-border bg-muted/30 p-3 font-mono text-xs"
          >
            {report}
          </pre>
        )}
      </div>
    </section>
  );
}
