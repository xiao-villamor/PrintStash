import { useId, useState } from "react";
import { Switch } from "@/components/ui/switch";
import { FILTER_LAYOUT } from "@/components/library-filter-layout";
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
import type { ReadyFilter } from "@/types/ready-filter";

const FIELD = "h-8 w-full min-w-0 truncate px-2 text-xs text-foreground";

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
    <div>
      <div className={FILTER_LAYOUT.quickRow}>
        <span className="flex h-6 w-6 shrink-0 items-center justify-center rounded-sm bg-muted text-muted-foreground">
          <Printer3D className="size-4" aria-hidden />
        </span>
        <span className={FILTER_LAYOUT.quickLabel}>{t("ready.title")}</span>
        <Switch
          label={t("ready.title")}
          checked={active}
          stateLabels={null}
          onChange={(checked) => onChange(checked ? ANY_READY : null)}
        />
      </div>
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
  const selected = printers.find((printer) => printer.id === value.printer_id);
  const missing = value.printer_id !== null && !selected;
  const preset = READY_LIMITS.find((limit) => limit === value.within_s);
  const custom = typing || (value.within_s !== null && preset === undefined);
  return (
    <div className="mt-1 grid grid-cols-[fit-content(40%)_minmax(0,1fr)] items-center gap-x-3 gap-y-1.5 px-2 pb-1 text-xs text-muted-foreground">
      <label htmlFor={`${id}-printer`}>{t("Printer")}</label>
      <select
        id={`${id}-printer`}
        title={selected?.name}
        className={FIELD}
        value={value.printer_id ?? ""}
        onChange={(event) => onChange({ ...value, printer_id: Number(event.target.value) || null })}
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
    <>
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
      {refused && (
        <p id={`${id}-error`} role="alert" className="col-span-full text-sm text-destructive">
          {t("ready.hoursInvalid")}
        </p>
      )}
    </>
  );
}
