import { useState, type FormEvent } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Modal } from "@/components/ui/modal";
import { postExpensePeriod, type ExpensePeriod } from "@/lib/api/expense-catalog";
import { uiText } from "@/lib/locale";
import { CommandFeedback } from "./command-feedback";
import { useExpenseCommand } from "./use-expense-command";
import { ExpenseSelectionEditor } from "./selections";
import { expenseDraft, periodScopes, selectionsFor, validExpenseDraft } from "./draft";
import { catalogText } from "./text";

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
  const [start, setStart] = useState("");
  const [end, setEnd] = useState("");
  const [date, setDate] = useState("");
  const [draft, setDraft] = useState(() => expenseDraft());
  const [invalid, setInvalid] = useState(false);
  const command = useExpenseCommand(onReceipt);
  const lines = selectionsFor(draft, periodScopes);
  const starts = Date.parse(start);
  const ends = Date.parse(end);
  const effective = Date.parse(date);
  const validDates = starts <= effective && effective < ends;
  const effectiveAt = validDates ? new Date(effective).toISOString() : undefined;

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (command.locked) return;
    if (
      !effectiveAt ||
      !reference.trim() ||
      !lines.length ||
      !/^[A-Z]{3}$/.test(currency) ||
      !validExpenseDraft(draft) ||
      !event.currentTarget.checkValidity()
    ) {
      setInvalid(true);
      return;
    }
    setInvalid(false);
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
    <Modal open onClose={onClose} dismissible={!command.locked} title={catalogText("newPeriod")}>
      <form noValidate onSubmit={submit} className="grid gap-3">
        <fieldset disabled={command.locked} className="grid gap-3">
          <div className="grid grid-cols-2 gap-3">
            <label className="grid gap-1 text-sm">
              {catalogText("reference")}
              <Input
                value={reference}
                required
                maxLength={200}
                onChange={(event) => setReference(event.target.value)}
              />
            </label>
            <label className="grid gap-1 text-sm">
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
          <div className="grid gap-3 sm:grid-cols-2">
            {(
              [
                ["startsAt", start, setStart],
                ["endsAt", end, setEnd],
                ["effectiveAt", date, setDate],
              ] as const
            ).map(([label, value, setValue]) => (
              <label key={label} className="grid gap-1 text-sm">
                {catalogText(label)}
                <Input
                  type="datetime-local"
                  value={value}
                  required
                  onChange={(event) => setValue(event.target.value)}
                />
              </label>
            ))}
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
            {catalogText("invalidPeriod")}
          </p>
        )}
        <CommandFeedback
          error={command.error}
          uncertain={command.uncertain}
          retry={command.retry}
        />
        <div className="flex justify-end gap-2">
          <Button type="button" variant="outline" disabled={command.locked} onClick={onClose}>
            {uiText("Cancel")}
          </Button>
          <Button type="submit" loading={command.pending} disabled={command.locked}>
            {uiText("Save")}
          </Button>
        </div>
      </form>
    </Modal>
  );
}
