import { useId, useRef } from "react";
import { Button } from "@/components/ui/button";
import { FormField } from "@/components/ui/form-field";
import { Input, inputClasses } from "@/components/ui/input";
import {
  blankDay,
  dayName,
  splitPeriod,
  type CalendarDraft,
  type DaySelection,
  type DraftPeriod,
} from "./draft";
import { tariffText as t } from "./text";

export function CalendarFields({
  draft,
  onChange,
  selection,
  select,
  locale,
}: {
  draft: CalendarDraft;
  onChange: (draft: CalendarDraft) => void;
  selection: DaySelection;
  select: (selection: DaySelection) => void;
  locale: string;
}) {
  const id = useId();
  const dayControl = useRef<HTMLSelectElement>(null);
  const days = [
    ...draft.week.map((periods, index) => ({ key: `week:${index}` as const, periods })),
    ...draft.exceptions.map(({ id, periods }) => ({ key: `exception:${id}` as const, periods })),
  ];
  const periods = days.find((item) => item.key === selection)?.periods ?? draft.week[0];
  const exception = draft.exceptions.find((item) => selection === `exception:${item.id}`);
  const split = splitPeriod(periods);

  const updatePeriods = (next: DraftPeriod[]) =>
    onChange({
      ...draft,
      week: draft.week.map((day, index) => (selection === `week:${index}` ? next : day)),
      exceptions: draft.exceptions.map((item) =>
        item === exception ? { ...item, periods: next } : item,
      ),
    });

  return (
    <div className="space-y-4">
      <div className="grid gap-3 sm:grid-cols-2">
        <FormField label={t("currency")} htmlFor={`${id}-currency`}>
          <Input
            id={`${id}-currency`}
            required
            pattern="[A-Za-z]{3}"
            maxLength={3}
            value={draft.currency}
            autoCapitalize="characters"
            onChange={(event) => onChange({ ...draft, currency: event.target.value })}
          />
        </FormField>
        <FormField
          label={t("zone")}
          htmlFor={`${id}-zone`}
          hint={t("zoneHint")}
          hintId={`${id}-zone-hint`}
        >
          <Input
            id={`${id}-zone`}
            required
            maxLength={128}
            spellCheck={false}
            aria-describedby={`${id}-zone-hint`}
            value={draft.zone}
            onChange={(event) => onChange({ ...draft, zone: event.target.value })}
          />
        </FormField>
      </div>
      <section className="space-y-3 border-t border-border pt-4" aria-labelledby={`${id}-periods`}>
        <h3 id={`${id}-periods`} className="text-sm font-semibold">
          {t("periods")}
        </h3>
        <p className="text-sm text-muted-foreground">
          {t("periodHint")} {t("decimalHint")}
        </p>
        <div className="flex flex-wrap items-end gap-3">
          <FormField label={t("weekday")} htmlFor={`${id}-day`} className="flex-1">
            <select
              ref={dayControl}
              id={`${id}-day`}
              className={inputClasses}
              value={selection}
              onChange={(event) => {
                const selected = days.find(({ key }) => key === event.target.value);
                if (selected) select(selected.key);
              }}
            >
              <optgroup label={t("weekday")}>
                {days.slice(0, 7).map(({ key }) => (
                  <option key={key} value={key}>
                    {dayName(draft, key, locale)}
                  </option>
                ))}
              </optgroup>
              {draft.exceptions.length > 0 && (
                <optgroup label={t("exceptions")}>
                  {days.slice(7).map(({ key }) => (
                    <option key={key} value={key}>
                      {dayName(draft, key, locale)}
                    </option>
                  ))}
                </optgroup>
              )}
            </select>
          </FormField>
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={draft.exceptions.length >= 366}
            onClick={() => {
              const exceptionId = (draft.exceptions.at(-1)?.id ?? -1) + 1;
              onChange({
                ...draft,
                exceptions: [
                  ...draft.exceptions,
                  { id: exceptionId, day: "", periods: blankDay() },
                ],
              });
              select(`exception:${exceptionId}`);
            }}
          >
            {t("addException")}
          </Button>
        </div>
        {exception && (
          <div className="flex flex-wrap items-end gap-3">
            <FormField
              label={t("exceptionDate")}
              htmlFor={`${id}-exception`}
              hint={t("exceptionsHint")}
              hintId={`${id}-exception-hint`}
            >
              <Input
                id={`${id}-exception`}
                required
                type="date"
                aria-describedby={`${id}-exception-hint`}
                value={exception.day}
                onChange={(event) =>
                  onChange({
                    ...draft,
                    exceptions: draft.exceptions.map((item) =>
                      item === exception ? { ...item, day: event.target.value } : item,
                    ),
                  })
                }
              />
            </FormField>
            <Button
              type="button"
              variant="ghost"
              size="sm"
              onClick={() => {
                onChange({
                  ...draft,
                  exceptions: draft.exceptions.filter((item) => item !== exception),
                });
                select("week:0");
                dayControl.current?.focus();
              }}
            >
              {t("removeException")}
            </Button>
          </div>
        )}
        {periods.map((period, index) => (
          <fieldset
            key={`${selection}:${period.id}`}
            className="grid grid-cols-2 items-end gap-2 rounded-md border border-border p-3 sm:grid-cols-3"
          >
            <legend className="px-1 text-sm font-medium">
              {t("period", { number: index + 1 })}
            </legend>
            <FormField label={t("start")}>
              <Input readOnly tabIndex={-1} value={periods[index - 1]?.end ?? "00:00"} />
            </FormField>
            <FormField label={t("end")}>
              <Input
                readOnly={index === periods.length - 1}
                tabIndex={index === periods.length - 1 ? -1 : undefined}
                maxLength={5}
                value={period.end}
                onChange={(event) =>
                  updatePeriods(
                    periods.map((item) =>
                      item === period ? { ...item, end: event.target.value } : item,
                    ),
                  )
                }
              />
            </FormField>
            <FormField label={t("rate")}>
              <Input
                inputMode="decimal"
                maxLength={26}
                value={period.price}
                onChange={(event) =>
                  updatePeriods(
                    periods.map((item) =>
                      item === period ? { ...item, price: event.target.value } : item,
                    ),
                  )
                }
              />
            </FormField>
            {periods.length > 1 && (
              <Button
                type="button"
                variant="ghost"
                size="sm"
                className="justify-self-start sm:col-span-3"
                onClick={() => {
                  const rest = periods.filter((item) => item !== period);
                  updatePeriods(
                    rest.map((item, position) =>
                      position === rest.length - 1 ? { ...item, end: "24:00" } : item,
                    ),
                  );
                  dayControl.current?.focus();
                }}
              >
                {t("removePeriod", { number: index + 1 })}
              </Button>
            )}
          </fieldset>
        ))}
        <Button
          type="button"
          size="sm"
          variant="outline"
          disabled={!split || periods.length >= 1440}
          onClick={() => {
            if (!split) return;
            updatePeriods(split);
          }}
        >
          {t("addPeriod")}
        </Button>
      </section>
    </div>
  );
}
