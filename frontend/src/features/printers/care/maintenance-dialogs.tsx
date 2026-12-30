import { useId, useState, type FormEvent, type ReactNode } from "react";

import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { FormField } from "@/components/ui/form-field";
import { Input, inputClasses } from "@/components/ui/input";
import { Modal } from "@/components/ui/modal";
import { useMaintenanceMutation } from "@/features/printers/queries";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import { getSessionVersion } from "@/lib/session-transport";
import { toast } from "@/lib/toast";
import type { CareInterval, MaintenanceCare, PrinterRead } from "@/types";

import { CARES, careLabel } from "./care";
import { useCareText } from "./text";

type Change = Parameters<ReturnType<typeof useMaintenanceMutation>["mutateAsync"]>[0];

function useSaved(onClose: () => void) {
  const mutation = useMaintenanceMutation();
  async function save(change: Change) {
    const scope = getSessionVersion();
    try {
      await mutation.mutateAsync(change);
      if (scope !== getSessionVersion()) return;
      onClose();
      toast.success(uiText("Maintenance updated"));
    } catch (error) {
      if (scope === getSessionVersion()) toast.error(error);
    }
  }
  return { save, saving: mutation.isPending };
}

interface DialogProps {
  open: boolean;
  onClose: () => void;
}

function MaintenanceForm({
  open,
  onClose,
  title,
  description,
  action,
  ready,
  saving,
  onSubmit,
  children,
}: DialogProps & {
  title: string;
  description?: string;
  action: string;
  ready: boolean;
  saving: boolean;
  onSubmit: () => void;
  children: ReactNode;
}) {
  const id = useId();
  function submit(event: FormEvent) {
    event.preventDefault();
    if (ready && !saving) onSubmit();
  }
  return (
    <Modal
      open={open}
      onClose={() => {
        if (!saving) onClose();
      }}
      title={title}
      description={description}
      footer={
        <>
          <Button variant="outline" onClick={onClose} disabled={saving}>
            {uiText("Cancel")}
          </Button>
          <Button type="submit" form={id} loading={saving} disabled={!ready}>
            {action}
          </Button>
        </>
      }
    >
      <form id={id} onSubmit={submit} className="space-y-5">
        {children}
      </form>
    </Modal>
  );
}

function PrinterField({
  printers,
  value,
  onChange,
}: {
  printers: readonly PrinterRead[];
  value: number | null;
  onChange: (id: number) => void;
}) {
  const id = useId();
  if (printers.length === 1) return null;
  return (
    <FormField label={uiText("Printer")} htmlFor={id}>
      <select
        id={id}
        className={inputClasses}
        value={value ?? ""}
        onChange={(event) => onChange(Number(event.target.value))}
      >
        <option value="" disabled>
          {uiText("Choose printer")}
        </option>
        {printers.map((printer) => (
          <option key={printer.id} value={printer.id}>
            {printer.name}
          </option>
        ))}
      </select>
    </FormField>
  );
}

function onlyPrinter(printers: readonly PrinterRead[], printerId: number | null) {
  return printers.length === 1 ? printers[0].id : printerId;
}

/** Keep new jobs away from a printer for a while. */
export function PlanMaintenanceDialog({
  open,
  onClose,
  printers,
  printerId,
}: DialogProps & { printers: readonly PrinterRead[]; printerId: number | null }) {
  const text = useCareText();
  useUiLocale();
  const { save, saving } = useSaved(onClose);
  const [printer, setPrinter] = useState(onlyPrinter(printers, printerId));
  const [reason, setReason] = useState("");
  const [startsAt, setStartsAt] = useState("");
  const [endsAt, setEndsAt] = useState("");
  const fields = useId();
  const backwards =
    startsAt !== "" && endsAt !== "" && new Date(endsAt).getTime() <= new Date(startsAt).getTime();
  const complete = printer !== null && startsAt !== "" && endsAt !== "" && !backwards;
  return (
    <MaintenanceForm
      open={open}
      onClose={onClose}
      title={text("plan")}
      description={text("planHelp")}
      action={text("planSave")}
      ready={complete}
      saving={saving}
      onSubmit={() => {
        if (printer === null) return;
        void save({
          kind: "plan",
          printerId: printer,
          payload: {
            starts_at: new Date(startsAt).toISOString(),
            ends_at: new Date(endsAt).toISOString(),
            reason: reason.trim() || null,
          },
        });
      }}
    >
      <PrinterField printers={printers} value={printer} onChange={setPrinter} />
      <FormField label={text("whatToDo")} htmlFor={`${fields}-reason`} optional>
        <Input
          id={`${fields}-reason`}
          value={reason}
          maxLength={512}
          onChange={(event) => setReason(event.target.value)}
        />
      </FormField>
      <div className="grid gap-4 sm:grid-cols-2">
        <FormField label={uiText("Starts")} htmlFor={`${fields}-start`}>
          <Input
            id={`${fields}-start`}
            type="datetime-local"
            value={startsAt}
            onChange={(event) => setStartsAt(event.target.value)}
          />
        </FormField>
        <FormField
          label={uiText("Ends")}
          htmlFor={`${fields}-end`}
          error={backwards && uiText("The maintenance end must be after its start.")}
        >
          <Input
            id={`${fields}-end`}
            type="datetime-local"
            value={endsAt}
            min={startsAt || undefined}
            onChange={(event) => setEndsAt(event.target.value)}
          />
        </FormField>
      </div>
    </MaintenanceForm>
  );
}

function localDay(date: Date): string {
  const part = (value: number) => String(value).padStart(2, "0");
  return `${date.getFullYear()}-${part(date.getMonth() + 1)}-${part(date.getDate())}`;
}

/** Record one visit to a printer, which may cover several kinds of care. */
export function LogServiceDialog({
  open,
  onClose,
  printers,
  printerId,
  due,
}: DialogProps & {
  printers: readonly PrinterRead[];
  printerId: number | null;
  due: readonly MaintenanceCare[];
}) {
  const text = useCareText();
  useUiLocale();
  const { save, saving } = useSaved(onClose);
  const [today] = useState(() => localDay(new Date()));
  const [printer, setPrinter] = useState(onlyPrinter(printers, printerId));
  const [cares, setCares] = useState<ReadonlySet<MaintenanceCare>>(() => new Set(due));
  const [other, setOther] = useState("");
  const [day, setDay] = useState(today);
  const [note, setNote] = useState("");
  const fields = useId();
  const done = [
    ...CARES.filter((care) => cares.has(care)),
    ...(other.trim() ? [other.trim()] : []),
  ];
  return (
    <MaintenanceForm
      open={open}
      onClose={onClose}
      title={uiText("Log service")}
      action={uiText("Save")}
      ready={printer !== null && done.length > 0 && day !== "" && day <= today}
      saving={saving}
      onSubmit={() => {
        if (printer === null) return;
        void save({
          kind: "record",
          printerId: printer,
          payload: {
            done,
            note: note.trim() || null,
            performed_at: day === today ? undefined : new Date(`${day}T00:00`).toISOString(),
          },
        });
      }}
    >
      <PrinterField printers={printers} value={printer} onChange={setPrinter} />
      <fieldset>
        <legend className="mb-2 text-field font-medium">{text("whatWasDone")}</legend>
        <div className="flex flex-wrap gap-x-6 gap-y-3">
          {CARES.map((care) => (
            <label key={care} className="flex items-center gap-2 text-sm">
              <Checkbox
                checked={cares.has(care)}
                onChange={(checked) => {
                  const next = new Set(cares);
                  if (checked) next.add(care);
                  else next.delete(care);
                  setCares(next);
                }}
              />
              {careLabel(text, care)}
            </label>
          ))}
        </div>
      </fieldset>
      <div className="grid gap-4 sm:grid-cols-2">
        <FormField label={text("somethingElse")} htmlFor={`${fields}-other`} optional>
          <Input
            id={`${fields}-other`}
            value={other}
            maxLength={64}
            onChange={(event) => setOther(event.target.value)}
          />
        </FormField>
        <FormField label={uiText("Date")} htmlFor={`${fields}-day`}>
          <Input
            id={`${fields}-day`}
            type="date"
            value={day}
            max={today}
            onChange={(event) => setDay(event.target.value)}
          />
        </FormField>
      </div>
      <FormField label={uiText("Service notes")} htmlFor={`${fields}-note`} optional>
        <textarea
          id={`${fields}-note`}
          rows={3}
          value={note}
          maxLength={4096}
          onChange={(event) => setNote(event.target.value)}
          className={`${inputClasses} min-h-20 py-2`}
        />
      </FormField>
    </MaintenanceForm>
  );
}

function validHours(value: string): number | null {
  const hours = Number(value);
  return /^\d+$/.test(value) && hours >= 1 && hours <= 100_000 ? hours : null;
}

/** How many print hours go between two rounds of each kind of care, on every printer. */
export function CareIntervalsDialog({
  open,
  onClose,
  intervals,
}: DialogProps & { intervals: readonly CareInterval[] }) {
  const text = useCareText();
  useUiLocale();
  const { save, saving } = useSaved(onClose);
  const [drafts, setDrafts] = useState(() =>
    intervals.map(({ care, print_hours }) => ({ care, hours: String(print_hours) })),
  );
  const fields = useId();
  const chosen = drafts.map(({ care, hours }) => ({ care, hours: validHours(hours) }));
  return (
    <MaintenanceForm
      open={open}
      onClose={onClose}
      title={text("editIntervals")}
      description={text("intervalsHelp")}
      action={uiText("Save")}
      ready={chosen.every(({ hours }) => hours !== null)}
      saving={saving}
      onSubmit={() => {
        const printHours: Partial<Record<MaintenanceCare, number>> = {};
        for (const { care, hours } of chosen) if (hours !== null) printHours[care] = hours;
        void save({ kind: "intervals", printHours });
      }}
    >
      {drafts.map(({ care, hours }) => (
        <FormField
          key={care}
          label={careLabel(text, care)}
          htmlFor={`${fields}-${care}`}
          error={validHours(hours) === null && text("intervalInvalid")}
        >
          <Input
            id={`${fields}-${care}`}
            type="number"
            inputMode="numeric"
            min={1}
            max={100_000}
            step={1}
            value={hours}
            onChange={(event) => {
              const next = event.target.value;
              setDrafts((current) =>
                current.map((draft) => (draft.care === care ? { care, hours: next } : draft)),
              );
            }}
          />
        </FormField>
      ))}
    </MaintenanceForm>
  );
}
