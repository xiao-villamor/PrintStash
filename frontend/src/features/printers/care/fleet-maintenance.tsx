import { useState } from "react";
import { Wrench } from "lucide-react";

import { Button } from "@/components/ui/button";
import { EmptyState } from "@/components/ui/empty-state";
import { ErrorState } from "@/components/ui/error-state";
import { Skeleton } from "@/components/ui/skeleton";
import { useFleetCare } from "@/features/printers/queries";
import { useAuth } from "@/lib/auth-context";
import { userMessage } from "@/lib/errors";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import type { CareInterval, FleetCare, MaintenanceCare, PrinterRead } from "@/types";

import { dueCares } from "./care";
import { CareTable } from "./care-table";
import { DeleteRecordDialog } from "./delete-record";
import {
  CareIntervalsDialog,
  LogServiceDialog,
  PlanMaintenanceDialog,
} from "./maintenance-dialogs";
import { useRecordDeletion } from "./record-deletion";
import { useRoutingActions } from "./routing";
import { DonePanel, PlannedPanel, ServiceHistoryDialog, type DeleteRecord } from "./service-lists";
import { useCareText } from "./text";
import { CareWords } from "./words";

type CareDialog =
  | { kind: "plan"; printerId: number | null }
  | { kind: "log"; printerId: number | null; due: readonly MaintenanceCare[] }
  | { kind: "intervals"; intervals: readonly CareInterval[] }
  | { kind: "history"; printerId: number | null };

function useCareDialog() {
  const [state, setState] = useState<{ dialog: CareDialog; open: boolean; opened: number } | null>(
    null,
  );
  return {
    state,
    show: (dialog: CareDialog) =>
      setState((last) => ({ dialog, open: true, opened: (last?.opened ?? 0) + 1 })),
    close: () => setState((last) => last && { ...last, open: false }),
  };
}

function CareLoading() {
  return (
    <div role="status" aria-label={uiText("Loading…")} className="flex flex-col gap-4">
      <Skeleton className="h-14 w-full" />
      <Skeleton className="h-64 w-full" />
    </div>
  );
}

interface FleetMaintenanceProps {
  printers: readonly PrinterRead[];
  onPrintersChanged: () => void;
}

/** What each printer needs, what is planned and what was done. */
export function FleetMaintenance(props: FleetMaintenanceProps) {
  useUiLocale();
  if (props.printers.length === 0)
    return (
      <EmptyState
        icon={Wrench}
        title={uiText("No printers to maintain")}
        description={uiText("maintenance.emptyHelp")}
        className="rounded-lg border border-border bg-card"
      />
    );
  return (
    <CareWords fallback={<CareLoading />}>
      <FleetCareWorkspace {...props} />
    </CareWords>
  );
}

function FleetCareWorkspace({ printers, onPrintersChanged }: FleetMaintenanceProps) {
  const text = useCareText();
  const { user } = useAuth();
  const care = useFleetCare();
  const [chosen, setChosen] = useState<number | null>(null);
  const { state, show, close } = useCareDialog();
  const deletion = useRecordDeletion();
  const selected = printers.find((printer) => printer.id === chosen) ?? null;
  const printerId = selected?.id ?? null;
  const names = new Map(printers.map((printer) => [printer.id, printer.name]));
  const printerName = (id: number) => names.get(id) ?? "";
  return (
    <div className="flex min-w-0 flex-col gap-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <select
          aria-label={uiText("Printer")}
          className="min-h-8 w-60 min-w-0 truncate px-2.5 py-1 text-sm text-foreground"
          value={printerId ?? ""}
          onChange={(event) => setChosen(event.target.value ? Number(event.target.value) : null)}
        >
          <option value="">{uiText("All printers")}</option>
          {printers.map((printer) => (
            <option key={printer.id} value={printer.id}>
              {printer.name}
            </option>
          ))}
        </select>
        <div className="flex flex-wrap gap-2">
          <Button size="sm" variant="outline" onClick={() => show({ kind: "plan", printerId })}>
            {text("plan")}
          </Button>
          <Button size="sm" onClick={() => show({ kind: "log", printerId, due: [] })}>
            {uiText("Log service")}
          </Button>
        </div>
      </div>
      {care.data ? (
        <CareOverview
          care={care.data}
          printers={printers}
          selected={selected}
          printerName={printerName}
          show={show}
          onDelete={deletion.ask}
          canEditIntervals={Boolean(user?.is_superuser)}
          onPrintersChanged={onPrintersChanged}
        />
      ) : care.isError ? (
        <ErrorState message={userMessage(care.error)} onRetry={() => void care.refetch()} />
      ) : (
        <CareLoading />
      )}
      {state && (
        <CareDialogContent
          key={state.opened}
          dialog={state.dialog}
          open={state.open}
          onClose={close}
          printers={printers}
          printerName={printerName}
          onDelete={deletion.ask}
        />
      )}
      <DeleteRecordDialog deletion={deletion} />
    </div>
  );
}

function CareOverview({
  care,
  printers,
  selected,
  printerName,
  show,
  onDelete,
  canEditIntervals,
  onPrintersChanged,
}: {
  care: FleetCare;
  printers: readonly PrinterRead[];
  selected: PrinterRead | null;
  printerName: (id: number) => string;
  show: (dialog: CareDialog) => void;
  onDelete: DeleteRecord;
  canEditIntervals: boolean;
  onPrintersChanged: () => void;
}) {
  const routing = useRoutingActions(onPrintersChanged);
  const shown = selected ? [selected] : printers;
  const ids = new Set(shown.map((printer) => printer.id));
  return (
    <div className="grid min-w-0 items-start gap-4 @min-[88rem]/fleet:grid-cols-[minmax(0,2fr)_minmax(20rem,1fr)]">
      <CareTable
        printers={shown}
        care={care}
        actions={{
          onLog: (printer, statuses) =>
            show({ kind: "log", printerId: printer.id, due: dueCares(statuses) }),
          onPlan: (printer) => show({ kind: "plan", printerId: printer.id }),
          routing: routing.actionsFor,
          busy: routing.pending,
        }}
        onEditIntervals={
          canEditIntervals ? () => show({ kind: "intervals", intervals: care.intervals }) : null
        }
      />
      <div className="grid min-w-0 items-start gap-4 @3xl/fleet:grid-cols-2 @min-[88rem]/fleet:grid-cols-1">
        <PlannedPanel
          windows={care.planned.filter((window) => ids.has(window.printer_id))}
          printerName={printerName}
          onDelete={onDelete}
        />
        <DonePanel
          printerId={selected?.id ?? null}
          printerName={printerName}
          onSeeAll={() => show({ kind: "history", printerId: selected?.id ?? null })}
        />
      </div>
    </div>
  );
}

function CareDialogContent({
  dialog,
  printers,
  printerName,
  onDelete,
  ...modal
}: {
  dialog: CareDialog;
  printers: readonly PrinterRead[];
  printerName: (id: number) => string;
  onDelete: DeleteRecord;
  open: boolean;
  onClose: () => void;
}) {
  switch (dialog.kind) {
    case "plan":
      return <PlanMaintenanceDialog {...modal} printers={printers} printerId={dialog.printerId} />;
    case "log":
      return (
        <LogServiceDialog
          {...modal}
          printers={printers}
          printerId={dialog.printerId}
          due={dialog.due}
        />
      );
    case "intervals":
      return <CareIntervalsDialog {...modal} intervals={dialog.intervals} />;
    case "history":
      return (
        <ServiceHistoryDialog
          {...modal}
          printerId={dialog.printerId}
          printerName={printerName}
          onDelete={onDelete}
        />
      );
  }
}
