import { useState } from "react";

import { getModelPrintJobs, importPrintJobsFromPrinter } from "@/lib/api";
import { uiText } from "@/lib/locale";
import { toast } from "@/lib/toast";
import type { ModelPrintJobRead } from "@/types";

interface ImportedRun {
  filename: string;
  startTime: number | null;
  imported: boolean;
}

/** Reading the runs a printer already kept, once per request. */
export function useHistoryImport(modelId: number, onJobCreated: (job: ModelPrintJobRead) => void) {
  const [printerId, setPrinterId] = useState<number | null>(null);
  const [importing, setImporting] = useState(false);
  const [results, setResults] = useState<ImportedRun[] | null>(null);

  function choosePrinter(id: number) {
    setPrinterId(id);
    setResults(null);
  }

  async function run() {
    if (printerId === null || importing) return;
    setImporting(true);
    setResults(null);
    try {
      const found = await importPrintJobsFromPrinter(modelId, printerId);
      setResults(
        found.map((item) => ({
          filename: item.filename,
          startTime: item.start_time ?? null,
          imported: item.imported,
        })),
      );
      const imported = found.filter((item) => item.imported).length;
      if (imported === 0) {
        toast.success(uiText("No new jobs to import"));
        return;
      }
      (await getModelPrintJobs(modelId)).forEach(onJobCreated);
      toast.success(uiText("jobs.imported", { value1: String(imported), count: imported }));
    } catch (error) {
      toast.error(error);
    } finally {
      setImporting(false);
    }
  }

  return { printerId, choosePrinter, importing, results, run };
}

export type HistoryImport = ReturnType<typeof useHistoryImport>;
