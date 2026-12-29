import { CheckCircle2, XCircle } from "lucide-react";

import { ReadFailure } from "@/components/read-failure";
import { Button } from "@/components/ui/button";
import { OptionPicker } from "@/components/ui/option-picker";
import { uiText } from "@/lib/locale";
import { usePrinters } from "@/lib/queries";

import type { HistoryImport } from "./use-history-import";

function ImportResults({ results }: { results: NonNullable<HistoryImport["results"]> }) {
  if (results.length === 0)
    return (
      <p className="text-xs text-on-surface-variant">
        {uiText("No matching jobs found on this printer.")}
      </p>
    );
  return (
    <div className="space-y-1">
      {results.map((run) => (
        <div
          key={`${run.filename}:${run.startTime ?? ""}`}
          className="flex items-center gap-2 text-xs"
        >
          {run.imported ? (
            <CheckCircle2 className="h-3.5 w-3.5 text-success shrink-0" />
          ) : (
            <XCircle className="h-3.5 w-3.5 text-on-surface-variant shrink-0" />
          )}
          <span className={run.imported ? "text-on-surface" : "text-on-surface-variant"}>
            {run.filename}
          </span>
          <span className="opacity-50">
            {run.imported ? uiText("imported") : uiText("already exists")}
          </span>
        </div>
      ))}
    </div>
  );
}

function ImportPrinter({
  history,
  onRecordManually,
}: {
  history: HistoryImport;
  onRecordManually: () => void;
}) {
  const query = usePrinters();
  const printers = (query.data ?? []).filter((printer) => printer.capabilities.can_import_history);
  if (query.isPending) return <p role="status">{uiText("Loading printers…")}</p>;
  if (query.isError)
    return (
      <ReadFailure
        title={uiText("Couldn’t load printers.")}
        error={query.error}
        onRetry={() => void query.refetch()}
        retrying={query.isFetching}
      />
    );
  if (printers.length === 0)
    return (
      <div className="space-y-3 border-t border-border pt-3">
        <p className="text-sm">{uiText("No printer that keeps a print history is available.")}</p>
        <Button variant="outline" size="sm" onClick={onRecordManually}>
          {uiText("Add record manually")}
        </Button>
      </div>
    );
  return (
    <OptionPicker
      label={uiText("Printer")}
      searchPlaceholder={uiText("Search printers")}
      placeholder={uiText("Choose printer")}
      value={history.printerId}
      options={printers.map((printer) => ({ value: printer.id, label: printer.name }))}
      onChange={history.choosePrinter}
    />
  );
}

export function ImportFields({
  history,
  onRecordManually,
}: {
  history: HistoryImport;
  onRecordManually: () => void;
}) {
  return (
    <div className="space-y-2">
      <p className="text-xs text-on-surface-variant">
        {uiText(
          "Read the print history a printer keeps and import the runs of this model's G-code files.",
        )}
      </p>
      <ImportPrinter history={history} onRecordManually={onRecordManually} />
      {history.results && <ImportResults results={history.results} />}
    </div>
  );
}
