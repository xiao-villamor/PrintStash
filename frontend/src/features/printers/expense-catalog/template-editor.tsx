import { useState, type FormEvent } from "react";
import { useQuery } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { ErrorState } from "@/components/ui/error-state";
import { Input } from "@/components/ui/input";
import { Modal } from "@/components/ui/modal";
import {
  createExpenseItem,
  readExpenseItem,
  updateExpenseItem,
  type ExpenseItem,
  type ExpenseTemplate,
} from "@/lib/api/expense-catalog";
import { parseApiError, userMessage } from "@/lib/errors";
import { uiText } from "@/lib/locale";
import { getSessionVersion } from "@/lib/session-transport";
import type { ExpenseLine, ExpenseScope } from "../expense-lines";
import { CommandFeedback } from "./command-feedback";
import { useExpenseCommand } from "./use-expense-command";
import { validExpenseLine } from "./draft";
import { ExpenseFields } from "./expense-fields";
import { LineValue } from "./selections";
import { expenseCatalogKey } from "./queries";
import { catalogText, expenseDate, expenseScopes } from "./text";

export function TemplateEditor({
  id,
  defaultCurrency,
  onClose,
  onReceipt,
}: {
  id: number | null;
  defaultCurrency: string;
  onClose: () => void;
  onReceipt: (receipt: ExpenseItem) => void;
}) {
  if (id === null)
    return (
      <TemplateForm defaultCurrency={defaultCurrency} onClose={onClose} onReceipt={onReceipt} />
    );
  return <ExistingTemplate id={id} onClose={onClose} onReceipt={onReceipt} />;
}

function ExistingTemplate({
  id,
  onClose,
  onReceipt,
}: {
  id: number;
  onClose: () => void;
  onReceipt: (receipt: ExpenseItem) => void;
}) {
  const query = useQuery({
    queryKey: [...expenseCatalogKey, "item", getSessionVersion(), id],
    queryFn: ({ signal }) => readExpenseItem(id, signal),
    staleTime: 0,
  });

  if (query.data && query.isFetchedAfterMount)
    return (
      <TemplateForm
        base={query.data}
        defaultCurrency={query.data.revision.currency}
        onClose={onClose}
        onReceipt={onReceipt}
      />
    );
  return (
    <Modal open onClose={onClose} title={catalogText("editTemplate")}>
      {query.isError ? (
        <ErrorState message={userMessage(query.error)} onRetry={() => void query.refetch()} />
      ) : (
        <p role="status">{uiText("Loading")}</p>
      )}
    </Modal>
  );
}

function TemplateForm({
  base,
  defaultCurrency,
  onClose,
  onReceipt,
}: {
  base?: ExpenseItem;
  defaultCurrency: string;
  onClose: () => void;
  onReceipt: (receipt: ExpenseItem) => void;
}) {
  const [editing, setEditing] = useState(base);
  const [currency, setCurrency] = useState(defaultCurrency);
  const [scopes, setScopes] = useState<ExpenseScope[]>(base?.revision.scopes ?? ["period"]);
  const [line, setLine] = useState<ExpenseLine>(
    base?.revision.line ?? { kind: "fixed", label: "", category: "custom", amount: "" },
  );
  const [effectiveFrom, setEffectiveFrom] = useState("");
  const [invalid, setInvalid] = useState(false);
  const [review, setReview] = useState(false);
  const command = useExpenseCommand(onReceipt);
  const conflict = command.error !== null && parseApiError(command.error).status === 412;
  const id = editing?.id;
  const latest = useQuery({
    queryKey: [
      ...expenseCatalogKey,
      "review-item",
      getSessionVersion(),
      id,
      command.errorUpdatedAt,
    ],
    enabled: review && id !== undefined,
    queryFn: ({ signal }) => {
      if (id === undefined) throw new Error("Missing template identity");
      return readExpenseItem(id, signal);
    },
  });

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (command.locked || conflict || editing?.archived_at) return;
    const availableScopes =
      line.kind === "percentage" || line.category === "commission"
        ? scopes.every((scope) => scope === "lot" || scope === "shipment")
        : true;
    if (
      !event.currentTarget.checkValidity() ||
      !scopes.length ||
      !availableScopes ||
      !validExpenseLine(line)
    ) {
      setInvalid(true);
      return;
    }
    const template: ExpenseTemplate = {
      currency,
      scopes,
      line,
    };
    if (effectiveFrom) template.effective_from = new Date(effectiveFrom).toISOString();
    setInvalid(false);
    command.run((key) =>
      editing
        ? updateExpenseItem(
            editing.id,
            { action: "revise", version: editing.version, template },
            key,
          )
        : createExpenseItem(template, key),
    );
  }

  return (
    <Modal
      open
      dismissible={!command.locked}
      onClose={onClose}
      title={catalogText(base ? "editTemplate" : "newTemplate")}
    >
      <form noValidate onSubmit={submit} className="grid gap-3">
        {editing && (
          <p className="text-sm text-muted-foreground">
            {catalogText("historyEntry", {
              date: expenseDate(editing.revision.effective_from),
            })}
          </p>
        )}
        {editing?.archived_at && <p className="text-sm">{catalogText("archived")}</p>}
        <fieldset disabled={command.locked || !!editing?.archived_at} className="grid gap-3">
          <ExpenseFields
            line={line}
            onChange={setLine}
            currencyField={
              <label className="grid gap-1 text-sm">
                {uiText("Currency")}
                <Input
                  required
                  pattern="[A-Z]{3}"
                  maxLength={3}
                  value={currency}
                  onChange={(event) => setCurrency(event.target.value.toUpperCase())}
                />
              </label>
            }
          />
          <fieldset className="flex flex-wrap gap-3 border-t py-2">
            <legend className="pe-2 text-sm font-medium">{catalogText("allowedScopes")}</legend>
            {expenseScopes.map((scope) => (
              <label key={scope} className="flex items-center gap-2 text-sm">
                <Checkbox
                  checked={scopes.includes(scope)}
                  onChange={(checked) =>
                    setScopes(
                      checked ? [...scopes, scope] : scopes.filter((item) => item !== scope),
                    )
                  }
                />
                {catalogText(scope)}
              </label>
            ))}
          </fieldset>
          <label className="grid gap-1 text-sm">
            {catalogText("effectiveFrom")}
            <Input
              type="datetime-local"
              value={effectiveFrom}
              onChange={(event) => setEffectiveFrom(event.target.value)}
            />
          </label>
        </fieldset>
        {invalid && (
          <p role="alert" className="text-sm text-destructive">
            {catalogText("validate")}
          </p>
        )}
        <CommandFeedback
          error={command.error}
          uncertain={command.uncertain}
          retry={command.retry}
        />
        {conflict && (
          <div className="grid gap-2 rounded-md border border-border p-3 text-sm">
            {latest.isError && (
              <ErrorState
                message={userMessage(latest.error)}
                onRetry={() => void latest.refetch()}
              />
            )}
            {latest.data && (
              <p>
                {latest.data.revision.line.label} ·{" "}
                <LineValue
                  line={latest.data.revision.line}
                  currency={latest.data.revision.currency}
                />{" "}
                ·{" "}
                {catalogText("historyEntry", {
                  date: expenseDate(latest.data.revision.effective_from),
                })}
              </p>
            )}
            <Button
              type="button"
              variant="outline"
              disabled={latest.isFetching}
              onClick={() => {
                if (review && latest.data) {
                  setEditing(latest.data);
                  setReview(false);
                  command.reset();
                } else setReview(true);
              }}
            >
              {catalogText(review && latest.data ? "useRevision" : "reviewRevision")}
            </Button>
          </div>
        )}
        <div className="flex justify-end gap-2">
          <Button type="button" variant="outline" disabled={command.locked} onClick={onClose}>
            {uiText("Cancel")}
          </Button>
          <Button
            type="submit"
            loading={command.pending}
            disabled={command.locked || conflict || !!editing?.archived_at}
          >
            {uiText("Save")}
          </Button>
        </div>
      </form>
    </Modal>
  );
}
