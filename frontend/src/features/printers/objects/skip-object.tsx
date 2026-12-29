import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useState } from "react";

import type { CommandResult } from "@/components/printer-bed-surface";
import { Button } from "@/components/ui/button";
import { ConfirmModal } from "@/components/ui/confirm-modal";
import { ErrorState } from "@/components/ui/error-state";
import { Modal } from "@/components/ui/modal";
import { RadioOption } from "@/components/ui/radio-option";
import { getPrintObjects, skipPrintObject, type SkippedObject } from "@/lib/api/printer-controls";
import { userMessage } from "@/lib/errors";
import { formatNumber } from "@/lib/format";
import { uiText } from "@/lib/locale";
import type { PrinterRead, PrinterSnapshot } from "@/types";
import type { PrintObject } from "@/types/printers";
import { useObjectText, type ObjectText } from "./text";

const REREAD_MS = 5_000;

type Counts = NonNullable<PrinterSnapshot["print_objects"]>;

function ObjectOption({
  entry,
  last,
  chosen,
  onChoose,
  t,
}: {
  entry: PrintObject;
  last: boolean;
  chosen: boolean;
  onChoose: () => void;
  t: ObjectText;
}) {
  const state = entry.skipped ? t("skipped") : entry.printing ? t("printing") : null;
  const place = entry.center && {
    x: formatNumber(entry.center[0], { maximumFractionDigits: 0 }),
    y: formatNumber(entry.center[1], { maximumFractionDigits: 0 }),
  };
  return (
    <RadioOption
      name="print-object"
      value={entry.name}
      checked={chosen}
      disabled={entry.skipped || last}
      onChange={onChoose}
    >
      <span className="flex items-baseline justify-between gap-4">
        <span className="min-w-0 wrap-anywhere">{entry.name}</span>{" "}
        <span className="flex shrink-0 gap-3 text-xs tabular-nums">
          {state && <span className="font-medium">{state}</span>}{" "}
          {place && <span>{t("position", place)}</span>}
        </span>
      </span>
    </RadioOption>
  );
}

function ObjectDialog({
  printerId,
  counts,
  sending,
  skip,
  onClose,
  t,
}: {
  printerId: number;
  counts: Counts | undefined;
  sending: boolean;
  skip: (object: SkippedObject, report: (result: CommandResult) => void) => void;
  onClose: () => void;
  t: ObjectText;
}) {
  const [picked, setPicked] = useState<SkippedObject | null>(null);
  const [asking, setAsking] = useState(false);
  const [outcome, setOutcome] = useState<CommandResult | null>(null);
  const listing = useQuery({
    queryKey: ["printers", printerId, "objects", counts?.count, counts?.skipped],
    queryFn: ({ signal }) => getPrintObjects(printerId, { signal }),
    placeholderData: keepPreviousData,
    refetchInterval: asking ? false : REREAD_MS,
    gcTime: 0,
    retry: false,
  });
  const shown = listing.isError ? undefined : listing.data;
  const objects = shown?.objects ?? [];
  const last = objects.filter((entry) => !entry.skipped).length === 1;
  const chosen =
    shown !== undefined &&
    picked?.filename === shown.filename &&
    objects.some((entry) => entry.name === picked.name && !entry.skipped)
      ? picked
      : null;
  const notice = listing.isPending
    ? t("loading")
    : outcome?.kind === "success"
      ? uiText("Object skipped")
      : null;

  function confirm() {
    if (!picked) return;
    skip(picked, (result) => {
      setAsking(false);
      setPicked(null);
      setOutcome(result);
      void listing.refetch();
    });
  }

  return (
    <>
      <Modal
        open={!asking}
        onClose={onClose}
        title={t("title")}
        description={t("hint")}
        footer={
          <>
            <Button variant="outline" className="border-input" onClick={onClose}>
              {uiText("Close")}
            </Button>
            <Button
              variant="danger"
              disabled={chosen === null || last}
              onClick={() => setAsking(true)}
            >
              {t("choose")}
            </Button>
          </>
        }
      >
        <div className="space-y-3">
          {outcome?.kind === "error" && <ErrorState message={userMessage(outcome.error)} />}
          {notice && (
            <p role="status" className="text-sm text-muted-foreground">
              {notice}
            </p>
          )}
          {listing.isError && (
            <ErrorState
              message={userMessage(listing.error)}
              onRetry={() => void listing.refetch()}
              retrying={listing.isFetching}
            />
          )}
          {shown && objects.length === 0 && <p className="text-sm">{t("empty")}</p>}
          {last && <p className="text-sm text-warning">{t("last")}</p>}
          {shown && objects.length > 0 && (
            <fieldset>
              <legend className="sr-only">{t("legend")}</legend>
              {objects.map((entry) => (
                <ObjectOption
                  key={entry.name}
                  entry={entry}
                  last={last}
                  chosen={chosen?.name === entry.name}
                  onChoose={() => {
                    setPicked({
                      name: entry.name,
                      filename: shown.filename,
                      started_at: shown.started_at,
                    });
                    setOutcome(null);
                  }}
                  t={t}
                />
              ))}
            </fieldset>
          )}
        </div>
      </Modal>
      <ConfirmModal
        open={asking}
        onClose={() => setAsking(false)}
        onConfirm={confirm}
        busy={sending}
        title={t("confirmTitle", { name: picked?.name ?? "" })}
        description={t("confirmBody")}
        confirmLabel={t("confirm")}
      />
    </>
  );
}

function skipsObjects(printer: PrinterRead): boolean {
  return printer.capabilities.controls.includes("skip_object");
}

/**
 * Leaves out one part of the running print. The list is read from the printer while it is
 * open, because the status only counts the objects. Skipping is final, so it asks first.
 */
export function SkipObject({
  printer,
  snapshot,
  printing,
  disabled,
  sending,
  run,
}: {
  printer: PrinterRead;
  snapshot: PrinterSnapshot;
  printing: boolean;
  disabled: boolean;
  sending: boolean;
  run: (command: () => Promise<void>, report: (result: CommandResult) => void) => void;
}) {
  const t = useObjectText();
  const [open, setOpen] = useState(false);
  const counts = snapshot.print_objects;
  if (!t || !skipsObjects(printer)) return null;
  return (
    <>
      {printing && counts !== undefined && counts.count > 1 && (
        <Button size="sm" variant="outline" disabled={disabled} onClick={() => setOpen(true)}>
          {t("action")}
        </Button>
      )}
      {open && (
        <ObjectDialog
          printerId={printer.id}
          counts={counts}
          sending={sending}
          skip={(object, report) => run(() => skipPrintObject(printer.id, object), report)}
          onClose={() => setOpen(false)}
          t={t}
        />
      )}
    </>
  );
}

/** How many objects of the running print were skipped, once there is one. */
export function SkippedObjects({ snapshot }: { snapshot: PrinterSnapshot }) {
  const t = useObjectText();
  const counts = snapshot.print_objects;
  if (!t || !counts || counts.skipped === 0) return null;
  return (
    <p className="text-xs text-muted-foreground">
      {t("counted", {
        skipped: formatNumber(counts.skipped),
        count: formatNumber(counts.count),
      })}
    </p>
  );
}
