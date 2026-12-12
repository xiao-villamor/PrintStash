import { Disclosure } from "../disclosure";
import { useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { inputClasses } from "@/components/ui/input";
import type { ExpenseRevision } from "@/lib/api/expense-catalog";
import { uiText } from "@/lib/locale";
import { ExpenseLines, type ExpenseLine, type ExpenseScope } from "../expense-lines";
import { DecimalField } from "../expense-lines/decimal-field";
import { CatalogRevisionPicker } from "./template-picker";
import { selectionsFor, usageFor, type ExpenseDraft } from "./draft";
import { ExpenseFields } from "./expense-fields";
import { catalogText } from "./text";

export function ExpenseSelectionEditor({
  value,
  onChange,
  currency,
  scopes,
  effectiveAt,
  allowCatalog,
  budget = false,
}: {
  value: ExpenseDraft;
  onChange: (draft: ExpenseDraft) => void;
  currency: string;
  scopes: readonly ExpenseScope[];
  effectiveAt?: string;
  allowCatalog: boolean;
  budget?: boolean;
}) {
  const nextRow = useRef(0);
  const [scope, setScope] = useState(scopes[0]);
  const [issue, setIssue] = useState<string | null>(null);
  const count = selectionsFor(value, scopes).length;

  function add(revision: ExpenseRevision) {
    if (
      value.selected.some(
        ({ selection }) =>
          selection.source === "catalog" &&
          selection.scope === scope &&
          selection.item_id === revision.item_id &&
          selection.version === revision.version,
      )
    ) {
      setIssue(catalogText("duplicate"));
      return;
    }
    setIssue(null);
    const key = `new-${nextRow.current++}`;
    onChange({
      ...value,
      selected: [
        ...value.selected,
        {
          key,
          line: revision.line,
          selection: {
            source: "catalog",
            scope,
            item_id: revision.item_id,
            version: revision.version,
          },
        },
      ],
    });
  }

  return (
    <div className="grid gap-3">
      {scopes.length > 1 && (
        <label className="grid gap-1 text-sm">
          {catalogText("selectScope")}
          <select
            className={inputClasses}
            value={scope}
            onChange={(event) => {
              const next = scopes.find((item) => item === event.target.value);
              if (next) setScope(next);
            }}
          >
            {scopes.map((item) => (
              <option key={item} value={item}>
                {catalogText(item)}
              </option>
            ))}
          </select>
        </label>
      )}
      {value.selected
        .filter(({ selection }) => selection.scope === scope)
        .map((row) => {
          const { key, line, selection } = row;
          return (
            <div key={key} className="grid gap-2 rounded-md border border-border p-3 text-sm">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                  <p className="font-medium">{line.label}</p>
                  <p className="text-muted-foreground">
                    {selection.source === "catalog"
                      ? catalogText("templateSource", {
                          id: selection.item_id,
                          version: selection.version,
                        })
                      : catalogText("manualSource")}
                  </p>
                </div>
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  aria-label={catalogText("removeLine", { name: line.label })}
                  onClick={() => {
                    setIssue(null);
                    onChange({
                      ...value,
                      selected: value.selected.filter((item) => item.key !== key),
                    });
                  }}
                >
                  {uiText("Remove")}
                </Button>
              </div>
              <LineValue line={line} currency={currency} />
              {selection.source === "catalog" ? (
                <UsageInput
                  line={line}
                  onChange={(next) => {
                    onChange({
                      ...value,
                      selected: value.selected.map((item) =>
                        item.key === key
                          ? { key, selection: { ...selection, usage: usageFor(next) }, line: next }
                          : item,
                      ),
                    });
                  }}
                />
              ) : (
                <Disclosure
                  triggerClassName="cursor-pointer rounded-sm focus-visible:outline-2 focus-visible:outline-ring"
                  label={<> {uiText("Edit")} </>}
                >
                  <div className="mt-2">
                    <ExpenseFields
                      budget={budget}
                      allowCommission={scope === "lot"}
                      line={line}
                      onChange={(next) => {
                        onChange({
                          ...value,
                          selected: value.selected.map((item) =>
                            item.key === key
                              ? { key, selection: { ...selection, line: next }, line: next }
                              : item,
                          ),
                        });
                      }}
                    />
                  </div>
                </Disclosure>
              )}
            </div>
          );
        })}
      <ExpenseLines
        allowTemplates={false}
        key={scope}
        value={value.manual[scope] ?? []}
        onChange={(lines) => {
          if (count - (value.manual[scope]?.length ?? 0) + lines.length > 64) {
            setIssue(catalogText("limit"));
            return;
          }
          setIssue(null);
          onChange({ ...value, manual: { ...value.manual, [scope]: lines } });
        }}
        currency={currency}
        scope={scope}
      />
      {allowCatalog && count < 64 && (
        <CatalogRevisionPicker
          currency={currency}
          scope={scope}
          effectiveAt={effectiveAt}
          budget={budget}
          onSelect={add}
        />
      )}
      {issue && (
        <p role="alert" className="text-sm text-destructive">
          {issue}
        </p>
      )}
    </div>
  );
}

function UsageInput({
  line,
  onChange,
}: {
  line: ExpenseLine;
  onChange: (line: ExpenseLine) => void;
}) {
  switch (line.kind) {
    case "fixed":
      return null;
    case "unit":
      return (
        <DecimalField
          label={catalogText("quantity")}
          value={line.quantity}
          onChange={(quantity) => onChange({ ...line, quantity })}
        />
      );
    case "duration":
      return (
        <DecimalField
          label={catalogText("minutes")}
          value={line.minutes}
          onChange={(minutes) => onChange({ ...line, minutes })}
        />
      );
    case "percentage":
      return (
        <DecimalField
          label={catalogText("baseAmount")}
          value={line.base_amount}
          onChange={(base_amount) => onChange({ ...line, base_amount })}
        />
      );
  }
}

export function LineValue({ line, currency }: { line: ExpenseLine; currency: string }) {
  switch (line.kind) {
    case "fixed":
      return (
        <span>
          {line.amount} {currency}
        </span>
      );
    case "unit":
      return (
        <span>
          {line.unit_price} {currency} / {line.unit}
        </span>
      );
    case "duration":
      return (
        <span>
          {line.hourly_rate} {currency} / {uiText("costs.hourUnit")}
        </span>
      );
    case "percentage":
      return (
        <span>
          {catalogText("percentageRate")} {line.rate}
        </span>
      );
  }
}
