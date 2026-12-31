import type { ReactNode } from "react";

import { Button } from "@/components/ui/button";
import { ErrorState } from "@/components/ui/error-state";
import { Modal } from "@/components/ui/modal";
import { SettingsRowMenu } from "@/components/settings-card";
import { useServices } from "@/features/printers/queries";
import { userMessage } from "@/lib/errors";
import { formatNumber } from "@/lib/format";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import type { MaintenanceWindow } from "@/types";

import { careLabel, dateTile, plannedTime, shortDate, visits } from "./care";
import type { RecordTarget } from "./record-deletion";
import { useCareText } from "./text";

const LATEST = 6;

function CarePanel({
  title,
  action,
  children,
}: {
  title: string;
  action?: ReactNode;
  children: ReactNode;
}) {
  return (
    <section
      aria-label={title}
      className="min-w-0 overflow-hidden rounded-lg border border-border bg-card"
    >
      <div className="flex min-h-14 items-center justify-between gap-3 bg-plate px-5 py-2">
        <h2 className="text-field font-semibold">{title}</h2>
        {action}
      </div>
      {children}
    </section>
  );
}

function Nothing({ children }: { children: string }) {
  return (
    <p className="border-t border-border px-5 py-4 text-sm text-muted-foreground">{children}</p>
  );
}

function RecordMenu({ target, onDelete }: { target: RecordTarget; onDelete: DeleteRecord }) {
  return (
    <SettingsRowMenu
      label={uiText(
        target.kind === "delete-window" ? "Delete maintenance window" : "Delete maintenance log",
      )}
      items={[{ label: uiText("Delete"), danger: true, onSelect: () => onDelete(target) }]}
    />
  );
}

export type DeleteRecord = (target: RecordTarget) => void;

/** When each printer steps aside, soonest first. */
export function PlannedPanel({
  windows,
  printerName,
  onDelete,
}: {
  windows: readonly MaintenanceWindow[];
  printerName: (id: number) => string;
  onDelete: DeleteRecord;
}) {
  const text = useCareText();
  return (
    <CarePanel title={text("planned")}>
      {windows.length === 0 ? (
        <Nothing>{text("nothingPlanned")}</Nothing>
      ) : (
        <ul>
          {windows.map((window) => {
            const tile = dateTile(window.starts_at);
            return (
              <li
                key={window.id}
                className="flex items-center gap-4 border-t border-border py-4 pr-3 pl-5"
              >
                {tile && (
                  <span
                    aria-hidden
                    className="flex size-13 shrink-0 flex-col items-center justify-center rounded-md bg-muted"
                  >
                    <span className="text-xs text-muted-foreground">{tile.month}</span>
                    <span className="text-lg leading-tight font-semibold tabular-nums">
                      {tile.day}
                    </span>
                  </span>
                )}
                <div className="min-w-0 flex-1">
                  <h3 className="text-field font-semibold wrap-anywhere">
                    {window.reason || uiText("Maintenance")}
                  </h3>
                  <p className="text-xs text-muted-foreground wrap-anywhere">
                    {printerName(window.printer_id)} ·{" "}
                    {plannedTime(text, window.starts_at, window.ends_at)} · {text("noNewJobs")}
                  </p>
                </div>
                <RecordMenu
                  target={{
                    kind: "delete-window",
                    printerId: window.printer_id,
                    id: window.id,
                  }}
                  onDelete={onDelete}
                />
              </li>
            );
          })}
        </ul>
      )}
    </CarePanel>
  );
}

/** The latest visits, with the rest one press away. */
export function DonePanel({
  printerId,
  printerName,
  onSeeAll,
}: {
  printerId: number | null;
  printerName: (id: number) => string;
  onSeeAll: () => void;
}) {
  const text = useCareText();
  const services = useServices(printerId);
  const records = services.data?.pages.flatMap((page) => page.items) ?? [];
  const total = services.data?.pages[0]?.total ?? 0;
  return (
    <CarePanel
      title={text("done")}
      action={
        total > 0 && (
          <Button size="sm" variant="ghost" onClick={onSeeAll}>
            {text("seeAll", { count: formatNumber(total) })}
          </Button>
        )
      }
    >
      {services.isError && records.length === 0 ? (
        <ErrorState
          message={userMessage(services.error)}
          layout="inline"
          onRetry={() => void services.refetch()}
        />
      ) : records.length === 0 ? (
        <Nothing>{services.isPending ? uiText("Loading…") : text("nothingDone")}</Nothing>
      ) : (
        <ul>
          {visits(text, records)
            .slice(0, LATEST)
            .map((visit) => (
              <li
                key={visit.id}
                className="grid grid-cols-[4.5rem_minmax(0,1fr)_minmax(0,1.4fr)] items-baseline gap-4 border-t border-border px-5 py-3 text-sm"
              >
                <span className="text-xs text-muted-foreground tabular-nums">
                  {shortDate(visit.performedAt)}
                </span>
                <span className="truncate font-semibold" title={printerName(visit.printerId)}>
                  {printerName(visit.printerId)}
                </span>
                <span className="min-w-0">
                  <span className="block wrap-anywhere">{visit.done.join(", ")}</span>
                  {visit.notes.length > 0 && (
                    <span className="block truncate text-xs text-muted-foreground">
                      {visit.notes.join(" · ")}
                    </span>
                  )}
                </span>
              </li>
            ))}
        </ul>
      )}
    </CarePanel>
  );
}

/** Every recorded service with its whole note, and the way to delete one. */
export function ServiceHistoryDialog({
  open,
  onClose,
  printerId,
  printerName,
  onDelete,
}: {
  open: boolean;
  onClose: () => void;
  printerId: number | null;
  printerName: (id: number) => string;
  onDelete: DeleteRecord;
}) {
  const text = useCareText();
  useUiLocale();
  const services = useServices(printerId);
  const records = services.data?.pages.flatMap((page) => page.items) ?? [];
  return (
    <Modal
      open={open}
      onClose={onClose}
      title={uiText("Service history")}
      description={printerId === null ? undefined : printerName(printerId)}
      className="max-w-2xl"
    >
      {records.length === 0 && (
        <p className="text-sm text-muted-foreground">{text("nothingDone")}</p>
      )}
      <ul className="divide-y divide-border">
        {records.map((record) => (
          <li
            key={record.id}
            className="grid grid-cols-[4.5rem_minmax(0,1fr)_auto] items-start gap-4 py-3 text-sm"
          >
            <span className="text-xs leading-5 text-muted-foreground tabular-nums">
              {shortDate(record.performed_at)}
            </span>
            <div className="min-w-0 wrap-anywhere">
              <p>
                <span className="font-semibold">{printerName(record.printer_id)}</span> ·{" "}
                {careLabel(text, record.category)}
              </p>
              {record.note && (
                <p className="text-xs whitespace-pre-wrap text-muted-foreground">{record.note}</p>
              )}
            </div>
            <RecordMenu
              target={{ kind: "delete-log", printerId: record.printer_id, id: record.id }}
              onDelete={onDelete}
            />
          </li>
        ))}
      </ul>
      {services.hasNextPage && (
        <Button
          variant="outline"
          className="mt-3 w-full"
          loading={services.isFetchingNextPage}
          onClick={() => void services.fetchNextPage()}
        >
          {uiText("Load more")}
        </Button>
      )}
    </Modal>
  );
}
