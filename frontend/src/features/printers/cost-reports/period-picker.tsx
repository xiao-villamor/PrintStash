import { CalendarDays, ChevronDown } from "lucide-react";
import { useId, useState } from "react";
import { Button } from "@/components/ui/button";
import { DropdownMenu } from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import { RangeCalendar, RangePreset } from "@/components/ui/range-calendar";
import { addDays, dayKey, parseDay, pickRangeDay } from "@/lib/calendar-days";
import { useUiLocale } from "@/lib/i18n";
import { resolveFilters, type ReportDraft } from "./filters";
import { periodError, reportText as t, type ReportMessage } from "./text";

/**
 * Ready-made periods, all within the report's 93-day limit, computed from
 * today in the reader's own calendar.
 */
const PRESETS = [
  {
    key: "presetThisMonth",
    range: (today: Date) => [new Date(today.getFullYear(), today.getMonth(), 1), today],
  },
  {
    key: "presetLastMonth",
    range: (today: Date) => [
      new Date(today.getFullYear(), today.getMonth() - 1, 1),
      new Date(today.getFullYear(), today.getMonth(), 0),
    ],
  },
  { key: "presetLast30", range: (today: Date) => [addDays(today, -29), today] },
  { key: "presetLast90", range: (today: Date) => [addDays(today, -89), today] },
  {
    key: "presetThisQuarter",
    range: (today: Date) => [
      new Date(today.getFullYear(), Math.floor(today.getMonth() / 3) * 3, 1),
      today,
    ],
  },
  {
    key: "presetLastQuarter",
    range: (today: Date) => {
      const first = Math.floor(today.getMonth() / 3) * 3;
      return [new Date(today.getFullYear(), first - 3, 1), new Date(today.getFullYear(), first, 0)];
    },
  },
] as const satisfies readonly {
  key: ReportMessage;
  range: (today: Date) => readonly [Date, Date];
}[];

type PeriodError = Parameters<typeof periodError>[0];

/**
 * The report period as one control: the applied range on a button, and a
 * panel with ready-made periods, a two-month range calendar and the
 * currency, applied together so the report reads once per change.
 */
export function PeriodPicker({
  applied,
  exact,
  timezone,
  open,
  onOpenChange,
  onApply,
}: {
  applied: ReportDraft;
  exact: string | null;
  timezone: string;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onApply: (draft: ReportDraft) => void;
}) {
  const locale = useUiLocale();
  const errorId = useId();
  const currencyId = useId();
  const today = dayKey(new Date());
  const [start, setStart] = useState(applied.start);
  const [through, setThrough] = useState<string | null>(applied.through);
  const [currency, setCurrency] = useState(applied.currency);
  const [error, setError] = useState<PeriodError | null>(null);
  const [anchor, setAnchor] = useState(() => parseDay(applied.through));
  const format = new Intl.DateTimeFormat(locale, { dateStyle: "medium" });
  const label =
    exact ??
    t("appliedRange", {
      start: format.format(parseDay(applied.start)),
      end: format.format(parseDay(applied.through)),
    });

  function reset() {
    setStart(applied.start);
    setThrough(applied.through);
    setCurrency(applied.currency);
    setError(null);
    setAnchor(parseDay(applied.through));
  }

  function toggle(next: boolean) {
    if (next) reset();
    onOpenChange(next);
  }

  function pick(day: string) {
    setError(null);
    const next = pickRangeDay({ start, through }, day);
    setStart(next.start);
    setThrough(next.through);
  }

  function apply() {
    const draft = { start, through: through ?? start, currency };
    const result = resolveFilters(draft, timezone);
    if (result.error) {
      setError(result.error);
      return;
    }
    onApply({ ...draft, currency: currency.trim().toUpperCase() });
    onOpenChange(false);
  }

  const preset = PRESETS.find(({ range }) => {
    const [from, to] = range(parseDay(today));
    return dayKey(from) === start && dayKey(to) === through;
  })?.key;

  return (
    <DropdownMenu
      open={open}
      onOpenChange={toggle}
      portal
      className="min-w-0 max-w-full"
      role="dialog"
      align="start"
      aria-label={t("periodTitle")}
      contentClassName="w-max max-w-[calc(100vw-2rem)] overflow-hidden border border-border bg-popover text-popover-foreground shadow-lg"
      trigger={
        <Button
          data-menu-trigger
          size="sm"
          variant="outline"
          type="button"
          className="h-auto min-h-8 max-w-full py-1 pointer-coarse:min-h-11"
          aria-haspopup="dialog"
          aria-expanded={open}
          onClick={() => toggle(!open)}
        >
          <CalendarDays className="size-4" aria-hidden />
          <span className="font-semibold whitespace-normal text-balance">{label}</span>
          <span className="text-muted-foreground">{applied.currency}</span>
          <ChevronDown className="size-4 text-muted-foreground" aria-hidden />
        </Button>
      }
    >
      <div className="grid md:grid-cols-[11rem_auto]">
        <ul className="grid grid-cols-2 content-start gap-0.5 border-b p-2 md:grid-cols-1 md:border-r md:border-b-0">
          {PRESETS.map(({ key, range }) => (
            <RangePreset
              key={key}
              selected={preset === key}
              onSelect={() => {
                const [from, to] = range(parseDay(today));
                setStart(dayKey(from));
                setThrough(dayKey(to));
                setAnchor(to);
                setError(null);
              }}
            >
              {t(key)}
            </RangePreset>
          ))}
        </ul>
        <div className="p-3">
          <RangeCalendar
            locale={locale}
            anchor={anchor}
            onAnchorChange={setAnchor}
            start={start}
            through={through}
            today={today}
            onPick={pick}
            previousLabel={t("previousMonth")}
            nextLabel={t("nextMonth")}
            status={
              through === null
                ? t("pickLastDay")
                : t("appliedRange", {
                    start: format.format(parseDay(start)),
                    end: format.format(parseDay(through)),
                  })
            }
          />
        </div>
      </div>
      <div className="flex flex-wrap items-center gap-3 border-t p-3">
        <label htmlFor={currencyId} className="text-sm text-muted-foreground">
          {t("currency")}
        </label>
        <Input
          id={currencyId}
          className="h-8 w-20 uppercase pointer-coarse:h-11 pointer-coarse:text-base"
          maxLength={3}
          autoComplete="off"
          spellCheck={false}
          aria-invalid={error === "invalidCurrency"}
          aria-describedby={error ? errorId : undefined}
          value={currency}
          onChange={(event) => {
            setError(null);
            setCurrency(event.target.value);
          }}
        />
        <p className="text-xs text-muted-foreground">{t("zone", { timezone })}</p>
        <div className="ms-auto flex gap-2">
          <Button
            size="sm"
            className="pointer-coarse:h-11"
            variant="ghost"
            type="button"
            onClick={() => onOpenChange(false)}
          >
            {t("cancel")}
          </Button>
          <Button
            size="sm"
            className="pointer-coarse:h-11"
            type="button"
            disabled={through === null}
            onClick={apply}
          >
            {t("apply")}
          </Button>
        </div>
        {error && (
          <p id={errorId} role="alert" className="basis-full text-sm text-destructive">
            {periodError(error, through ?? start)}
          </p>
        )}
      </div>
    </DropdownMenu>
  );
}
