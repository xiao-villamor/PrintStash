import { ListOrdered, Pause, Play, Square } from "lucide-react";
import type { ComponentType, ReactNode } from "react";

import { CommandReceipt } from "@/components/printer-controls";
import { PrinterProgress } from "@/components/printer-progress";
import { Button, buttonVariants } from "@/components/ui/button";
import { identifyPrintJob } from "@/features/printers/artifact-identity";
import { BedLabelButton } from "@/features/printers/bed";
import {
  finishPhotoOf,
  OUTCOME_LABELS,
  overruledReport,
  PrintPhoto,
  PrintReviewControl,
  shownOutcome,
} from "@/features/printers/outcomes";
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
import { LastReading } from "./printer-heading";
import {
  connectionLabel,
  lastReadingAt,
  useCurrentReading,
  type PrinterTelemetry,
} from "./use-printer-telemetry";
import type { PrinterTabs } from "./use-printer-tabs";
import type { PrinterWork } from "./use-printer-work";

function StatusFact({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex min-w-0 items-baseline gap-1.5">
      <dt>{label}</dt>
      <dd className="break-words font-mono font-semibold tabular-nums text-foreground">{value}</dd>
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
      <Icon className="size-4" aria-hidden="true" />
      {label}
    </Button>
  );
}

function PrintControls({
  capabilities,
  state,
  connected,
  commands,
  children,
}: {
  capabilities: PrinterRead["capabilities"];
  state: "printing" | "paused";
  connected: boolean;
  commands: PrinterCommands;
  children?: ReactNode;
}) {
  const disabled = !connected || commands.busy;
  return (
    <div className="flex flex-wrap items-center justify-between gap-x-8 gap-y-2">
      <div className="flex flex-wrap items-center gap-2">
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
        {children}
      </div>
      {capabilities.can_cancel && (
        <ControlButton
          onClick={commands.cancellation.ask}
          disabled={disabled}
          icon={Square}
          label={uiText("printer.cancelPrint")}
          destructive
        />
      )}
    </div>
  );
}

function printedPercent(snapshot: PrinterSnapshot) {
  const fraction = finiteReading(snapshot.virtual_sdcard?.progress);
  return fraction === null ? null : fraction * 100;
}

function percentText(value: number) {
  return `${formatNumber(value, { maximumFractionDigits: 1 })}%`;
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
  const progress = printedPercent(snapshot);
  const currentLayer = finiteReading(stats?.external_current_layer);
  const totalLayers = finiteReading(stats?.external_total_layers);
  const finish = moving ? finishTime(stats?.remaining_minutes) : null;
  return (
    <div className="space-y-2">
      {progress !== null && <PrinterProgress value={progress} />}
      <dl className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground">
        {currentLayer !== null && (
          <StatusFact
            label={uiText("Layer")}
            value={
              totalLayers !== null && totalLayers > 0
                ? `${formatNumber(currentLayer)} / ${formatNumber(totalLayers)}`
                : formatNumber(currentLayer)
            }
          />
        )}
        {stats?.remaining_minutes != null && (
          <StatusFact
            label={uiText("Time remaining")}
            value={formatMinutes(stats.remaining_minutes)}
          />
        )}
        {t && finish && <StatusFact label={t("finish.label")} value={finish} />}
        {elapsed !== null && (
          <StatusFact label={uiText("Elapsed")} value={formatDuration(elapsed)} />
        )}
        {printTime !== null && (
          <StatusFact
            label={uiText(provider === "moonraker" || elapsed !== null ? "Print time" : "Elapsed")}
            value={formatDuration(printTime)}
          />
        )}
      </dl>
    </div>
  );
}

function RunningPrint({
  printer,
  snapshot,
  state,
  connected,
  commands,
}: {
  printer: PrinterRead;
  snapshot: PrinterSnapshot;
  state: "printing" | "paused";
  connected: boolean;
  commands: PrinterCommands;
}) {
  return (
    <>
      <PrintProgress
        provider={printer.provider}
        snapshot={snapshot}
        moving={state === "printing"}
      />
      <PrintControls
        capabilities={printer.capabilities}
        state={state}
        connected={connected}
        commands={commands}
      >
        <SkipObject
          printer={printer}
          snapshot={snapshot}
          printing
          disabled={!connected || commands.busy}
          sending={commands.pending === "skip-object"}
          run={(command, report) =>
            void commands.run("skip-object", command, uiMessage("Object skipped"), report)
          }
        />
      </PrintControls>
    </>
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

function StartHold({ printer, unreleased }: { printer: PrinterRead; unreleased: boolean }) {
  if (unreleased) {
    return (
      <p className="text-xs text-warning">
        {uiText("printers.hold.partHelp")}{" "}
        {printer.access.can_print && (
          <Link
            href="/printers?tab=queue&queue=recent"
            className="whitespace-nowrap font-medium underline"
          >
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

function LastJob({ job, title }: { job: PrintJobRead; title: string }) {
  const reported = overruledReport(job);
  return (
    <>
      <p className="break-words text-xs text-muted-foreground">
        {uiText("Last job")} · {title} · {uiText(OUTCOME_LABELS[shownOutcome(job)])} ·{" "}
        {uiText("Run #{value1}", { value1: String(job.id) })}
      </p>
      {reported && <p className="text-xs text-muted-foreground">{reported}</p>}
      {job.state === "failed" && job.error && (
        <p className="text-xs text-muted-foreground wrap-anywhere">{printErrorText(job.error)}</p>
      )}
    </>
  );
}

function UnconfirmedJob({ job }: { job: PrintJobRead }) {
  return (
    <p className="break-words text-xs text-muted-foreground">
      {[
        uiText("Run #{value1}", { value1: String(job.id) }),
        uiText("printer.lastConfirmed", { state: uiText(OUTCOME_LABELS[shownOutcome(job)]) }),
        percentText(job.progress * 100),
      ].join(" · ")}
    </p>
  );
}

/**
 * The job on the machine, the one before it and the one after, with what may be done now.
 * Progress uses whichever clocks and counters the provider reports. Without
 * a live report, a print that never ended stands as last confirmed.
 */
export function PrinterCurrentWork({
  printer,
  telemetry,
  work: { activeState, running, started, last, unreleased, next, inventory },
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
  const current = useCurrentReading(telemetry);
  const readAt = lastReadingAt(printer, telemetry);
  const progress = printedPercent(telemetry.snapshot);
  const unconfirmed = !activeState && !telemetry.live ? started : undefined;
  const finished = !bambu && !activeState && !unconfirmed ? last : undefined;
  const lastTitle = finished && identifyPrintJob(finished, inventory).title;
  const lastPhoto = finished ? finishPhotoOf(finished, finished.printer_id, lastTitle ?? "") : null;
  const browseFiles = capabilities.can_list_files && (
    <Button variant="outline" size="xs" onClick={() => tabs.open("files")}>
      {uiText("Browse files")}
    </Button>
  );
  return (
    <section
      aria-label={uiText("Current job")}
      className="printer-desk-section content-start"
      data-panel="job"
    >
      <div className="printer-desk-heading">
        <h2>{uiText("Current job")}</h2>
        <span className="first-letter:uppercase">
          {activeState && knownUiText(activeState)}
          {availability.readyIdle && !unreleased && current && uiText("Ready")}
          {telemetry.live && !current && readAt && <LastReading at={readAt} />}
          {!activeState && !telemetry.live && connectionLabel(printer, telemetry.state)}
        </span>
      </div>
      <div
        className={cn(
          "flex items-center justify-between gap-x-4 gap-y-2",
          !activeState && "printer-current-work-row flex-wrap",
        )}
      >
        <div className={cn("min-w-0", finished && "grow basis-64")}>
          <p className="break-words text-base font-semibold">
            {activeState
              ? (running?.title ?? uiText("Print name not reported"))
              : unconfirmed
                ? identifyPrintJob(unconfirmed, inventory).title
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
          {unconfirmed && <UnconfirmedJob job={unconfirmed} />}
          {finished && <LastJob job={finished} title={lastTitle ?? ""} />}
        </div>
        {activeState ? (
          <p className="shrink-0 self-start font-mono text-base font-semibold tabular-nums">
            <span className="sr-only">{uiText("Progress")} </span>
            <span>{progress === null ? "—" : percentText(progress)}</span>
          </p>
        ) : (
          <div className="flex flex-wrap items-center gap-2">
            {access.can_print && capabilities.can_upload && capabilities.can_start && (
              <Button size="xs" onClick={onAddJob}>
                {uiText("Add to queue")}
              </Button>
            )}
            {browseFiles}
          </div>
        )}
      </div>
      {activeState && (
        <RunningPrint
          printer={printer}
          snapshot={telemetry.snapshot}
          state={activeState}
          connected={availability.connected}
          commands={commands}
        />
      )}
      {finished && <LastPrint job={finished} photo={lastPhoto} />}
      {activeState && availability.readOnly && (
        <p className="break-words text-xs text-muted-foreground">
          {knownUiText("bambu_developer_mode_off")}
        </p>
      )}
      <CommandReceipt receipt={commands.receipts.job} pending={commands.pending === "job"} />
      {notice}
      <PrinterFaults printer={printer} snapshot={telemetry.snapshot} />
      {(telemetry.state === "offline" ||
        ((telemetry.state === "waiting" || telemetry.state === "silent") &&
          printer.status === "offline")) && (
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
          {access.can_admin && printer.operator_release_required && (
            <BedLabelButton printer={printer} size="xs" />
          )}
          {access.can_print && (
            <Link
              href={`/printers?tab=queue&printer=${printer.id}`}
              className={buttonVariants({ variant: "outline", size: "xs" })}
            >
              <ListOrdered className="size-4" aria-hidden="true" />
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
