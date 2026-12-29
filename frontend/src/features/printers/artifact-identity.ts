import {
  printJobArtifactLabel,
  resolvePrintJobReproducibility,
} from "@/lib/print-job-reproducibility";
import type { PrinterFileRead, PrinterSnapshot, PrintJobRead } from "@/types";

export function remoteFileName(path: string) {
  return path.slice(path.lastIndexOf("/") + 1);
}

export function printerFileTitle(file: PrinterFileRead) {
  return file.model_name ?? file.original_filename ?? remoteFileName(file.remote_filename);
}

/** Index the permission-filtered inventory already available on this printer. */
export function printerArtifactInventory(files: readonly PrinterFileRead[]) {
  const byPath = new Map<string, PrinterFileRead>();
  const byFileId = new Map<number, PrinterFileRead>();
  for (const file of files) {
    if (file.missing_since) continue;
    byPath.set(file.remote_filename, file);
    if (file.file_id !== null && file.model_id !== null) byFileId.set(file.file_id, file);
  }
  return { byPath, byFileId };
}

type PrinterArtifactInventory = ReturnType<typeof printerArtifactInventory>;

export function identifyPrintJob(job: PrintJobRead, inventory: PrinterArtifactInventory) {
  const file = inventory.byFileId.get(job.file_id);
  const visibleMatch = file?.model_id === job.model_id ? file : undefined;
  const identity = resolvePrintJobReproducibility(job).identity;
  const artifact =
    job.source === "external" && !identity.gcode_file && inventory.byPath.has(job.remote_filename)
      ? remoteFileName(job.remote_filename)
      : printJobArtifactLabel(job);
  const isNamedByLibrary = job.source !== "external" || job.display_name !== job.remote_filename;
  return {
    title:
      visibleMatch?.model_name ??
      visibleMatch?.original_filename ??
      (isNamedByLibrary ? job.display_name : (identity.display_name ?? artifact)),
    artifact,
    original: visibleMatch?.original_filename,
  };
}

interface RunningPrintIdentity {
  title: string;
  filename: string;
}

type ReportedPrint = NonNullable<PrinterSnapshot["print_stats"]>;

/** X1, P2 and H2 only report `plate_1.gcode`, so the IDs of the run count as well. */
function isReported(job: PrintJobRead, print: ReportedPrint) {
  const sameId = (ours: string | null, theirs: string | null | undefined) =>
    ours !== null && ours !== "0" && ours === theirs;
  return (
    job.remote_filename === print.filename ||
    sameId(job.external_subtask_id, print.external_subtask_id) ||
    sameId(job.external_task_id, print.external_task_id)
  );
}

export function identifyRunningPrint(
  printerId: number,
  print: ReportedPrint | undefined,
  jobs: readonly PrintJobRead[],
  inventory: PrinterArtifactInventory,
): RunningPrintIdentity | null {
  const onThePrinter = jobs.filter(
    (job) =>
      job.printer_id === printerId &&
      job.finished_at === null &&
      (job.state === "started" || job.state === "printing" || job.state === "paused"),
  );
  const reportedFilename = print?.filename;
  if (print && reportedFilename?.trim()) {
    const reported = inventory.byPath.get(reportedFilename);
    if (reported?.model_id) {
      return { title: printerFileTitle(reported), filename: reportedFilename };
    }
    const job = onThePrinter.find((candidate) => isReported(candidate, print));
    return {
      title: job ? identifyPrintJob(job, inventory).title : reportedFilename,
      filename: reportedFilename,
    };
  }

  // The printer is active, but a sparse transition can omit the unchanged
  // filename on an exact repeat. Never borrow a queued, uploading or past run.
  const managed = onThePrinter.find((job) => job.source === "vault");
  return managed
    ? { title: identifyPrintJob(managed, inventory).title, filename: managed.remote_filename }
    : null;
}
