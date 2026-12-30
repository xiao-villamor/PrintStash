import { ListOrdered, Pause, Play, Square } from "lucide-react";
import type { ComponentType, ReactNode } from "react";

import { CommandReceipt } from "@/components/printer-controls";
import { PrinterProgress } from "@/components/printer-progress";
import { Button, buttonVariants } from "@/components/ui/button";
import { identifyPrintJob } from "@/features/printers/artifact-identity";
import { finishPhotoOf, PrintPhoto, PrintReviewControl } from "@/features/printers/outcomes";
import type { printerControlAvailability } from "@/features/printers/controls";
import {
  finishTime,
  OfflineHelp,
  PrinterFaults,
  PrintStageLine,
  useObservedText,
} from "@/features/printers/observed";
import { printErrorText } from "@/features/printers/print-error";
import { drainReasonText } from "@/features/printers/routing-hold";
import { SkipObject, SkippedObjects } from "@/features/printers/objects";
import { finiteReading } from "@/features/printers/telemetry";
import { formatDuration, formatMinutes, formatNumber } from "@/lib/format";
import { useUiLocale } from "@/lib/i18n";
import { Link } from "@/lib/link";
import { knownUiText, uiMessage, uiText } from "@/lib/locale";
import { cn } from "@/lib/utils";
import type { PrinterRead, PrinterSnapshot, PrintJobRead } from "@/types";
import type { PrinterCommands } from "./use-printer-commands";
import { connectionLabel, type PrinterTelemetry } from "./use-printer-telemetry";
import type { PrinterTabs } from "./use-printer-tabs";
import type { PrinterWork } from "./use-printer-work";

function StatusMetric({ label, value }: { label: string; value: string }) {
  return (
    <div className="min-w-0">
      <div className="text-xs text-muted-foreground">{label}</div>
      <div className="break-words font-mono text-sm font-semibold tabular-nums">{value}</div>
    </div>
  );
}

function ControlButton({
  onClick,
  disabled,
  icon: Icon,
  label,
  destructive,
}: {
  onClick: () => void;
  disabled?: boolean;
  icon: ComponentType<{ className?: string }>;
  label: string;
  destructive?: boolean;
}) {
  useUiLocale();
  return (
    <Button
      size="sm"
      variant={destructive ? "danger" : "default"}
      onClick={onClick}
      disabled={disabled}
    >
      <Icon className="size-3.5" aria-hidden="true" />
      {label}
    </Button>
  );
}

function PrintControls({
  capabilities,
  state,
  connected,
  commands,
}: {
  capabilities: PrinterRead["capabilities"];
  state: "printing" | "paused";
  connected: boolean;
  commands: PrinterCommands;
}) {
  const disabled = !connected || commands.busy;
  return (
    <>
      {state === "printing" && capabilities.can_pause && (
        <ControlButton
          onClick={commands.pause}
          disabled={disabled}
          icon={Pause}
          label={uiText("Pause")}
        />
      )}
      {state === "paused" && capabilities.can_resume && (
        <ControlButton
          onClick={commands.resume}
          disabled={disabled}
          icon={Play}
          label={uiText("Resume")}
        />
      )}
      {capabilities.can_cancel && (
        <ControlButton
          onClick={commands.cancellation.ask}
          disabled={disabled}
          icon={Square}
          label={uiText("Cancel")}
          destructive
        />
      )}
    </>
  );
}

function PrintProgress({
  provider,
  snapshot,
  moving,
}: {
  provider: PrinterRead["provider"];
  snapshot: PrinterSnapshot;
  moving: boolean;
}) {
  const t = useObservedText();
  const stats = snapshot.print_stats;
  const elapsed = finiteReading(stats?.total_duration);
  const printTime = finiteReading(stats?.print_duration);
  const fraction = finiteReading(snapshot.virtual_sdcard?.progress);
  const progress = fraction === null ? null : fraction * 100;
  const currentLayer = finiteReading(stats?.external_current_layer);
  const totalLayers = finiteReading(stats?.external_total_layers);
  const finish = moving ? finishTime(stats?.remaining_minutes) : null;
  return (
    <div className="flex flex-wrap items-end gap-x-6 gap-y-2">
      <div className="min-w-32 space-y-1">
        <StatusMetric
          label={uiText("Progress")}
          value={
            progress === null ? "—" : `${formatNumber(progress, { maximumFractionDigits: 1 })}%`
          }
        />
        {progress !== null && <PrinterProgress value={progress} />}
      </div>
      {currentLayer !== null && (
        <StatusMetric
          label={uiText("Layer")}
          value={
            totalLayers !== null && totalLayers > 0
              ? `${formatNumber(currentLayer)} / ${formatNumber(totalLayers)}`
              : formatNumber(currentLayer)
          }
        />
      )}
      {stats?.remaining_minutes != null && (
        <StatusMetric
          label={uiText("Time remaining")}
          value={formatMinutes(stats.remaining_minutes)}
        />
      )}
      {t && finish && <StatusMetric label={t("finish.label")} value={finish} />}
      {elapsed !== null && (
        <StatusMetric label={uiText("Elapsed")} value={formatDuration(elapsed)} />
      )}
      {printTime !== null && (
        <StatusMetric
          label={uiText(provider === "moonraker" || elapsed !== null ? "Print time" : "Elapsed")}
          value={formatDuration(printTime)}
        />
      )}
    </div>
  );
}

function LastPrint({
  job,
  photo,
}: {
  job: NonNullable<PrinterWork["last"]>;
  photo: ReturnType<typeof finishPhotoOf>;
}) {
  if (!photo && !job.can_review && !job.review) return null;
  return (
    <div className="printer-current-work-row flex flex-wrap items-center gap-3">
      <PrintPhoto photo={photo} className="w-32" />
      <PrintReviewControl key={job.id} job={job} modelId={job.model_id} variant="prompt" />
    </div>
  );
}

/** Why the queue starts nothing on this printer now, and where to change it. */
function StartHold({ printer, unreleased }: { printer: PrinterRead; unreleased: boolean }) {
  if (unreleased) {
    return (
      <p className="text-xs text-warning">
        {uiText("printers.hold.partHelp")}{" "}
        {printer.access.can_print && (
          <Link href="/printers?tab=queue&queue=recent" className="font-medium underline">
            {uiText("printers.releaseBed")}
          </Link>
        )}
      </p>
    );
  }
  const reason = printer.start_block
    ? knownUiText(printer.start_block)
    : printer.drain_mode && drainReasonText(printer.drain_reason);
  return reason && <p className="break-words text-xs text-muted-foreground">{reason}</p>;
}

/** The job that ended last and, when it failed, why. */
function LastJob({ job, title }: { job: PrintJobRead; title: string }) {
  return (
    <>
      <p className="break-words text-xs text-muted-foreground">
        {uiText("Last job")} · {title} · {knownUiText(job.state)}
      </p>
      {job.state === "failed" && job.error && (
        <p className="text-xs text-muted-foreground wrap-anywhere">{printErrorText(job.error)}</p>
      )}
    </>
  );
}

/**
 * The job on the machine, the one before it and the one after, with what may be done now.
 * Progress uses whichever clocks and counters the provider reports.
 */
export function PrinterCurrentWork({
  printer,
  telemetry,
  work: { activeState, running, last, unreleased, next, inventory },
  commands,
  availability,
  tabs,
  onAddJob,
  notice,
}: {
  printer: PrinterRead;
  telemetry: PrinterTelemetry;
  work: PrinterWork;
  commands: PrinterCommands;
  availability: ReturnType<typeof printerControlAvailability>;
  tabs: PrinterTabs;
  onAddJob: () => void;
  notice?: ReactNode;
}) {
  const { access, capabilities, provider } = printer;
  const bambu = provider === "bambu_lan";
  const finished = !bambu && !activeState ? last : undefined;
  const lastTitle = finished && identifyPrintJob(finished, inventory).title;
  const lastPhoto = finished ? finishPhotoOf(finished, finished.printer_id, lastTitle ?? "") : null;
  const browseFiles = capabilities.can_list_files && (
    <Button variant="outline" size="xs" onClick={() => tabs.open("files")}>
      {uiText("Browse files")}
    </Button>
  );
  return (
    <section aria-label={uiText("Current job")} className="printer-desk-section">
      <div className="printer-desk-heading">
        <h2>{uiText("Current job")}</h2>
        <span className="first-letter:uppercase">
          {activeState && knownUiText(activeState)}
          {availability.readyIdle && !unreleased && uiText("Ready")}
          {!activeState && !telemetry.live && connectionLabel(printer, telemetry.state)}
        </span>
      </div>
      <div className="printer-current-work-row flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
        <div className={cn("min-w-0", finished && "grow basis-64")}>
          <p className="break-words text-base font-semibold">
            {activeState
              ? (running?.title ?? uiText("Print name not reported"))
              : telemetry.snapshot.print_stats?.state
                ? uiText("No active print")
                : uiText("Waiting for printer status")}
          </p>
          {running && running.title !== running.filename && (
            <p className="break-all text-xs text-muted-foreground">{running.filename}</p>
          )}
          {!activeState && <StartHold printer={printer} unreleased={unreleased} />}
          {activeState && <PrintStageLine snapshot={telemetry.snapshot} />}
          {activeState && <SkippedObjects snapshot={telemetry.snapshot} />}
          {finished && <LastJob job={finished} title={lastTitle ?? ""} />}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <SkipObject
            printer={printer}
            snapshot={telemetry.snapshot}
            printing={activeState !== null}
            disabled={!availability.connected || commands.busy}
            sending={commands.pending === "skip-object"}
            run={(command, report) =>
              void commands.run("skip-object", command, uiMessage("Object skipped"), report)
            }
          />
          {activeState ? (
            <PrintControls
              capabilities={capabilities}
              state={activeState}
              connected={availability.connected}
              commands={commands}
            />
          ) : (
            <>
              {access.can_print && capabilities.can_upload && capabilities.can_start && (
                <Button size="xs" onClick={onAddJob}>
                  {uiText("Add to queue")}
                </Button>
              )}
              {browseFiles}
            </>
          )}
        </div>
      </div>
      {finished && <LastPrint job={finished} photo={lastPhoto} />}
      {activeState && availability.readOnly && (
        <p className="break-words text-xs text-muted-foreground">
          {knownUiText("bambu_developer_mode_off")}
        </p>
      )}
      <CommandReceipt receipt={commands.receipts.job} pending={commands.pending === "job"} />
      {activeState && (
        <PrintProgress
          provider={provider}
          snapshot={telemetry.snapshot}
          moving={activeState === "printing"}
        />
      )}
      {notice}
      <PrinterFaults printer={printer} snapshot={telemetry.snapshot} />
      {(telemetry.state === "offline" ||
        (telemetry.state === "waiting" && printer.status === "offline")) && (
        <OfflineHelp
          printer={printer}
          openDiagnostics={access.can_admin ? () => tabs.open("diagnostics") : undefined}
        />
      )}
      <div className="printer-current-work-row flex flex-wrap items-center justify-between gap-2 border-t border-border pt-2">
        <p className="min-w-0 break-words text-xs text-muted-foreground">
          {next
            ? uiText("Up next: {value1}", { value1: identifyPrintJob(next, inventory).title })
            : uiText("No queued job for this printer")}
        </p>
        <div className="flex flex-wrap items-center gap-2">
          {activeState && browseFiles}
          {access.can_print && (
            <Link
              href="/printers?tab=queue"
              className={buttonVariants({ variant: "outline", size: "xs" })}
            >
              <ListOrdered className="size-3.5" aria-hidden="true" />
              {uiText("View queue")}
            </Link>
          )}
          {!bambu && (
            <Button size="xs" variant="outline" onClick={() => tabs.open("jobs")}>
              {uiText("Print history")}
            </Button>
          )}
        </div>
      </div>
    </section>
  );
}
