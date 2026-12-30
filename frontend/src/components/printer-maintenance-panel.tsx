import { useState } from "react";
import { createPortal } from "react-dom";

import { Button } from "@/components/ui/button";
import { ErrorState } from "@/components/ui/error-state";
import {
  careLabel,
  CareWords,
  DeleteRecordDialog,
  LogServiceDialog,
  PlanMaintenanceDialog,
  routingHoldText,
  useCareText,
  useRecordDeletion,
  useRoutingActions,
  type RecordTarget,
} from "@/features/printers/care";
import { usePrinterMaintenance } from "@/features/printers/queries";
import { userMessage } from "@/lib/errors";
import { parseApiInstant } from "@/lib/format";
import { useUiLocale } from "@/lib/i18n";
import { currentLocale, uiText } from "@/lib/locale";
import type { PrinterRead } from "@/types";
import "./fleet-panels.css";

function dateTime(instant: string) {
  return parseApiInstant(instant)?.toLocaleString(currentLocale()) ?? uiText("Not recorded");
}

function RecordRow({
  title,
  detail,
  target,
  onDelete,
}: {
  title: string;
  detail: string;
  target: RecordTarget;
  onDelete: (target: RecordTarget) => void;
}) {
  return (
    <div className="fleet-plain-row">
      <div>
        <h3 className="text-field font-medium">{title}</h3>
        <p className="mt-1 text-xs text-muted-foreground">{detail}</p>
      </div>
      <div>
        <Button
          size="xs"
          variant="danger"
          aria-label={uiText(
            target.kind === "delete-window"
              ? "Delete maintenance window"
              : "Delete maintenance log",
          )}
          onClick={() => onDelete(target)}
        >
          {uiText("Delete")}
        </Button>
      </div>
    </div>
  );
}

function RoutingRow({ printer, onChanged }: { printer: PrinterRead; onChanged: () => void }) {
  const routing = useRoutingActions(onChanged);
  return (
    <div className="fleet-plain-row">
      <div>
        <h3 className="text-field font-semibold">{uiText("Routing")}</h3>
        <p className="mt-1 text-xs text-muted-foreground">
          {printer.group ? `${printer.group} · ` : ""}
          {printer.is_default ? `${uiText("Default printer")} · ` : ""}
          {routingHoldText(printer) ?? uiText("Accepting scheduled work")}
        </p>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        {routing.actionsFor(printer).map(({ label, onSelect }) => (
          <Button
            key={label}
            size="xs"
            variant="outline"
            disabled={routing.pending}
            onClick={onSelect}
          >
            {label}
          </Button>
        ))}
      </div>
    </div>
  );
}

type DialogKind = "plan" | "log";

interface PrinterMaintenanceProps {
  printer: PrinterRead;
  onPrinterChanged: () => void;
  actionsHost: HTMLDivElement | null;
}

/** Where new jobs go, what is planned and what was done on one printer. */
export function PrinterMaintenancePanel(props: PrinterMaintenanceProps) {
  useUiLocale();
  return (
    <CareWords fallback={<p role="status">{uiText("Loading…")}</p>}>
      <PrinterMaintenance {...props} />
    </CareWords>
  );
}

function PrinterMaintenance({ printer, onPrinterChanged, actionsHost }: PrinterMaintenanceProps) {
  const text = useCareText();
  const maintenance = usePrinterMaintenance(printer.id);
  const deletion = useRecordDeletion();
  const [dialog, setDialog] = useState<{ kind: DialogKind; open: boolean; opened: number }>({
    kind: "plan",
    open: false,
    opened: 0,
  });
  const show = (kind: DialogKind) =>
    setDialog(({ opened }) => ({ kind, open: true, opened: opened + 1 }));
  const Dialog = dialog.kind === "plan" ? PlanMaintenanceDialog : LogServiceDialog;
  return (
    <div className="fleet-panels printer-reference-surface printer-maintenance-reference space-y-4">
      {actionsHost &&
        createPortal(
          <div className="flex flex-wrap gap-2">
            <Button size="sm" variant="outline" onClick={() => show("plan")}>
              {text("plan")}
            </Button>
            <Button size="sm" onClick={() => show("log")}>
              {uiText("Log service")}
            </Button>
          </div>,
          actionsHost,
        )}
      {maintenance.error && (
        <ErrorState
          layout="inline"
          message={userMessage(maintenance.error)}
          onRetry={() => void maintenance.retry()}
        />
      )}
      <section className="printer-reference-list" aria-label={uiText("Routing & service")}>
        <RoutingRow printer={printer} onChanged={onPrinterChanged} />
        <div className="printer-service-subhead">
          <h3>{uiText("Maintenance windows")}</h3>
          {!maintenance.windows.length && (
            <p>
              {uiText(
                maintenance.loadingWindows ? "Loading…" : "No maintenance windows scheduled.",
              )}
            </p>
          )}
        </div>
        {maintenance.windows.map((row) => (
          <RecordRow
            key={row.id}
            title={uiText("Maintenance window")}
            detail={[`${dateTime(row.starts_at)} – ${dateTime(row.ends_at)}`, row.reason]
              .filter(Boolean)
              .join(" · ")}
            target={{ kind: "delete-window", printerId: printer.id, id: row.id }}
            onDelete={deletion.ask}
          />
        ))}
        <div className="printer-service-subhead">
          <h3>{uiText("Service history")}</h3>
          {!maintenance.logs.length && (
            <p>{uiText(maintenance.loadingLogs ? "Loading…" : "No service entries recorded.")}</p>
          )}
        </div>
        {maintenance.logs.map((row) => (
          <RecordRow
            key={row.id}
            title={careLabel(text, row.category)}
            detail={[
              parseApiInstant(row.performed_at)?.toLocaleDateString(currentLocale()),
              row.note,
            ]
              .filter(Boolean)
              .join(" · ")}
            target={{ kind: "delete-log", printerId: printer.id, id: row.id }}
            onDelete={deletion.ask}
          />
        ))}
      </section>
      <p className="text-xs leading-relaxed text-muted-foreground">
        {uiText(
          "Scheduled windows and soft drain affect new assignments only. The current print keeps running.",
        )}
      </p>
      {dialog.opened > 0 && (
        <Dialog
          key={dialog.opened}
          open={dialog.open}
          onClose={() => setDialog((last) => ({ ...last, open: false }))}
          printers={[printer]}
          printerId={printer.id}
          due={[]}
        />
      )}
      <DeleteRecordDialog deletion={deletion} />
    </div>
  );
}
