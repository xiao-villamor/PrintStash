import { useId, useState } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Printer3D } from "@/components/ui/printer-3d";
import {
  ANY_READY,
  hoursOfLimit,
  limitFromHours,
  READY_LIMITS,
} from "@/features/library/ready-filter";
import { formatNumber, parseDecimalInput } from "@/lib/format";
import { useI18n } from "@/lib/i18n";
import { usePrinters } from "@/lib/queries";
import { cn } from "@/lib/utils";
import type { ReadyFilter } from "@/types/ready-filter";

const FIELD = "h-8 w-40 min-w-0 shrink-0 px-2 text-xs text-foreground";

/** "Ready to print": which printer, and how long the print may take. */
export function LibraryReadyFilter({
  value,
  onChange,
}: {
  value: ReadyFilter | null;
  onChange: (value: ReadyFilter | null) => void;
}) {
  const { t } = useI18n();
  const active = value !== null;
  return (
    <div className="shrink-0 px-2.5 pb-2">
      <Button
        type="button"
        variant="ghost"
        size="xs"
        aria-pressed={active}
        onClick={() => onChange(active ? null : ANY_READY)}
        className={cn(
          "h-8 w-full justify-start gap-2 px-2 text-sm",
          active && "bg-accent text-accent-foreground",
        )}
      >
        <Printer3D className="h-4 w-4 shrink-0" aria-hidden />
        {t("ready.title")}
      </Button>
      {value && <ReadyFields value={value} onChange={onChange} />}
    </div>
  );
}

function ReadyFields({
  value,
  onChange,
}: {
  value: ReadyFilter;
  onChange: (value: ReadyFilter) => void;
}) {
  const { t } = useI18n();
  const id = useId();
  const [typing, setTyping] = useState(false);
  const read = usePrinters();
  const printers = (read.data ?? []).filter((printer) => printer.access.can_print);
  const missing =
    value.printer_id !== null && !printers.some((printer) => printer.id === value.printer_id);
  const preset = READY_LIMITS.find((limit) => limit === value.within_s);
  const custom = typing || (value.within_s !== null && preset === undefined);
  return (
    <div className="mt-1 grid gap-1.5 px-2 pb-1 text-xs text-muted-foreground">
      <div className="flex items-center justify-between gap-3">
        <label htmlFor={`${id}-printer`}>{t("Printer")}</label>
        <select
          id={`${id}-printer`}
          className={FIELD}
          value={value.printer_id ?? ""}
          onChange={(event) =>
            onChange({ ...value, printer_id: Number(event.target.value) || null })
          }
        >
          <option value="">{t("ready.anyPrinter")}</option>
          {missing && (
            <option value={value.printer_id ?? ""}>
              {read.isPending ? t("Loading…") : t("ready.printerGone")}
            </option>
          )}
          {printers.map((printer) => (
            <option key={printer.id} value={printer.id}>
              {printer.name}
            </option>
          ))}
        </select>
      </div>
      <div className="flex items-center justify-between gap-3">
        <label htmlFor={`${id}-limit`}>{t("ready.doneWithin")}</label>
        <select
          id={`${id}-limit`}
          className={FIELD}
          value={custom ? "custom" : (preset ?? "")}
          onChange={(event) => {
            const chosen = event.target.value;
            setTyping(chosen === "custom");
            if (chosen !== "custom") onChange({ ...value, within_s: Number(chosen) || null });
          }}
        >
          <option value="">{t("ready.anyTime")}</option>
          {READY_LIMITS.map((limit) => (
            <option key={limit} value={limit}>
              {t("ready.hours", { value1: formatNumber(hoursOfLimit(limit)) })}
            </option>
          ))}
          <option value="custom">{t("ready.customTime")}</option>
        </select>
      </div>
      {custom && (
        <CustomLimit
          key={value.within_s}
          value={value.within_s}
          autoFocus={typing}
          onChange={(within_s) => {
            setTyping(false);
            onChange({ ...value, within_s });
          }}
        />
      )}
    </div>
  );
}

function CustomLimit({
  value,
  autoFocus,
  onChange,
}: {
  value: number | null;
  autoFocus: boolean;
  onChange: (value: number) => void;
}) {
  const { t } = useI18n();
  const id = useId();
  const [text, setText] = useState(value === null ? "" : String(hoursOfLimit(value)));
  const [refused, setRefused] = useState(false);
  function apply() {
    if (text.trim() === "") return;
    const limit = limitFromHours(parseDecimalInput(text));
    setRefused(limit === null);
    if (limit !== null && limit !== value) onChange(limit);
  }
  return (
    <div>
      <div className="flex items-center justify-between gap-3">
        <label htmlFor={id}>{t("ready.hoursField")}</label>
        <Input
          id={id}
          inputMode="decimal"
          // oxlint-disable-next-line jsx-a11y/no-autofocus -- choosing Custom asks for this value
          autoFocus={autoFocus}
          className={FIELD}
          value={text}
          aria-invalid={refused || undefined}
          aria-describedby={refused ? `${id}-error` : undefined}
          onChange={(event) => setText(event.target.value)}
          onBlur={apply}
          onKeyDown={(event) => {
            if (event.key === "Enter" && !event.nativeEvent.isComposing) apply();
          }}
        />
      </div>
      {refused && (
        <p id={`${id}-error`} role="alert" className="mt-1 text-sm text-destructive">
          {t("ready.hoursInvalid")}
        </p>
      )}
    </div>
  );
}
