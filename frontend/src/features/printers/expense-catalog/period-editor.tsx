import { useId, useState, type FormEvent } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Modal } from "@/components/ui/modal";
import { postExpensePeriod, type ExpensePeriod } from "@/lib/api/expense-catalog";
import { uiText } from "@/lib/locale";
import { CommandFeedback } from "./command-feedback";
import { useExpenseCommand } from "./use-expense-command";
import { ExpenseSelectionEditor } from "./selections";
import { expenseDraft, periodScopes, selectionsFor, validExpenseDraft } from "./draft";
import { reportText } from "../cost-reports/text";
import { catalogText, periodSpan, type CatalogMessage } from "./text";

function localMinute(value: Date) {
  return new Date(value.getTime() - value.getTimezoneOffset() * 60_000).toISOString().slice(0, 16);
}

// Construct each midnight locally. The two boundaries can have different UTC offsets.
function monthBounds(today: Date, offset: number) {
  const month = today.getMonth() + offset;
  return {
    start: localMinute(new Date(today.getFullYear(), month, 1)),
    end: localMinute(new Date(today.getFullYear(), month + 1, 1)),
  };
}

export function PeriodEditor({
  defaultCurrency,
  onClose,
  onReceipt,
}: {
  defaultCurrency: string;
  onClose: () => void;
  onReceipt: (receipt: ExpensePeriod) => void;
}) {
  const [currency, setCurrency] = useState(defaultCurrency);
  const [reference, setReference] = useState("");
  const formId = useId();
  const [today] = useState(() => new Date());
  const [{ start, end }, setBounds] = useState(() => monthBounds(today, 0));
  const [date, setDate] = useState(() => localMinute(today));
  const [dateEdited, setDateEdited] = useState(false);
  const [draft, setDraft] = useState(() => expenseDraft());
  const [invalid, setInvalid] = useState<CatalogMessage | null>(null);
  const command = useExpenseCommand(onReceipt);
  const lines = selectionsFor(draft, periodScopes);
  const starts = Date.parse(start);
  const ends = Date.parse(end);
  const effective = Date.parse(date);
  const validDates = starts <= effective && effective < ends;
  const effectiveAt = validDates ? new Date(effective).toISOString() : undefined;

  function periodIssue(fieldsValid: boolean): CatalogMessage | null {
    if (!effectiveAt || !reference.trim() || !/^[A-Z]{3}$/.test(currency)) return "invalidPeriod";
    if (!lines.length) return "needsExpense";
    return validExpenseDraft(draft) && fieldsValid ? null : "invalidLines";
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (command.locked) return;
    const issue = periodIssue(event.currentTarget.checkValidity());
    setInvalid(issue);
    if (issue || !effectiveAt) return;
    const payload = {
      reference: reference.trim(),
      currency,
      starts_at: new Date(starts).toISOString(),
      ends_at: new Date(ends).toISOString(),
      effective_at: effectiveAt,
      lines,
    };
    command.run((key) => postExpensePeriod(payload, key));
  }

  return (
    <Modal
      open
      onClose={onClose}
      dismissible={!command.locked}
      title={catalogText("newPeriod")}
      className="max-w-4xl"
      footer={
        <div className="flex justify-end gap-2">
          <Button type="button" variant="outline" disabled={command.locked} onClick={onClose}>
            {uiText("Cancel")}
          </Button>
          <Button type="submit" form={formId} loading={command.pending} disabled={command.locked}>
            {uiText("Save")}
          </Button>
        </div>
      }
    >
      <form id={formId} noValidate onSubmit={submit} className="grid gap-3">
        <fieldset disabled={command.locked} className="grid min-w-0 gap-5">
          <div className="grid grid-cols-[minmax(0,1fr)_8rem] gap-3">
            <label className="field-label">
              {catalogText("reference")}
              <Input
                data-autofocus=""
                placeholder={catalogText("referenceExample")}
                value={reference}
                required
                maxLength={200}
                onChange={(event) => setReference(event.target.value)}
              />
            </label>
            <label className="field-label">
              {uiText("Currency")}
              <Input
                required
                pattern="[A-Z]{3}"
                maxLength={3}
                disabled={lines.length > 0}
                value={currency}
                onChange={(event) => setCurrency(event.target.value.toUpperCase())}
              />
            </label>
          </div>
          <div className="grid gap-3 border-y py-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <p className="text-sm font-medium">
                {uiText("Period")}
                {starts < ends && (
                  <span className="ms-2 font-normal text-muted-foreground">
                    {periodSpan(start, end)}
                  </span>
                )}
              </p>
              <div className="flex flex-wrap gap-2">
                {[0, -1].map((offset) => {
                  const bounds = monthBounds(today, offset);
                  return (
                    <Button
                      key={offset}
                      type="button"
                      size="sm"
                      variant="ghost"
                      className="aria-pressed:bg-accent aria-pressed:text-accent-foreground"
                      aria-pressed={bounds.start === start && bounds.end === end}
                      onClick={() => {
                        setBounds(bounds);
                        // Only adjust the suggested date. A user-entered date needs explicit correction.
                        if (!dateEdited) {
                          const lastDay = new Date(
                            today.getFullYear(),
                            today.getMonth(),
                            0,
                            today.getHours(),
                            today.getMinutes(),
                          );
                          setDate(localMinute(offset === 0 ? today : lastDay));
                        }
                      }}
                    >
                      {reportText(offset === 0 ? "presetThisMonth" : "presetLastMonth")}
                    </Button>
                  );
                })}
              </div>
            </div>
            <div className="grid gap-3 md:grid-cols-3">
              <label className="field-label">
                {catalogText("startsAt")}
                <Input
                  type="datetime-local"
                  value={start}
                  required
                  onChange={(event) => setBounds({ start: event.target.value, end })}
                />
              </label>
              <label className="field-label">
                {catalogText("endsAt")}
                <Input
                  type="datetime-local"
                  value={end}
                  required
                  onChange={(event) => setBounds({ start, end: event.target.value })}
                />
              </label>
              <label className="field-label">
                {catalogText("effectiveAt")}
                <Input
                  type="datetime-local"
                  value={date}
                  aria-invalid={!validDates}
                  required
                  onChange={(event) => {
                    setDateEdited(true);
                    setDate(event.target.value);
                  }}
                />
              </label>
            </div>
            {!validDates && (
              <p role="status" className="text-sm text-destructive">
                {catalogText("dateHelp")}
              </p>
            )}
          </div>
          <ExpenseSelectionEditor
            value={draft}
            onChange={setDraft}
            currency={currency}
            scopes={periodScopes}
            effectiveAt={effectiveAt}
            allowCatalog={validDates}
          />
        </fieldset>
        {invalid && (
          <p role="alert" className="text-sm text-destructive">
            {catalogText(invalid)}
          </p>
        )}
        <CommandFeedback
          error={command.error}
          uncertain={command.uncertain}
          retry={command.retry}
        />
      </form>
    </Modal>
  );
}
