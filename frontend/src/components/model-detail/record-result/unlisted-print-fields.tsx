import { useId } from "react";

import { PrintFailureCategoryField } from "@/components/print-failure-category";
import { SpoolPicker } from "@/components/spool-picker";
import { Button } from "@/components/ui/button";
import { ErrorState } from "@/components/ui/error-state";
import { FormField } from "@/components/ui/form-field";
import { Input, inputClasses } from "@/components/ui/input";
import { OptionPicker } from "@/components/ui/option-picker";
import { balanceAfter, gramsText } from "@/features/inventory";
import { chooseSpool } from "@/features/printers/spool-plan";
import { uiText } from "@/lib/locale";
import { spoolmanErrorMessage } from "@/lib/spoolman-failures";
import type { FileRead } from "@/types";

import { formatPlateEstimate } from "../format-plate-estimate";
import type { RecordOutcome, UnlistedPrintDraft } from "./use-result-draft";

function PrinterFields({ draft }: { draft: UnlistedPrintDraft }) {
  const { print, update } = draft;
  const nameId = useId();
  return (
    <>
      <OptionPicker
        label={uiText("Printer")}
        searchPlaceholder={uiText("Search printers")}
        value={draft.printerId}
        placeholder={uiText("Choose printer")}
        options={draft.printers.map((printer) => ({ value: printer.id, label: printer.name }))}
        onChange={(printerId) => update({ otherPrinter: false, printerId })}
        other={{
          label: uiText("Other (not listed)…"),
          selected: print.otherPrinter,
          onSelect: () => update({ otherPrinter: true, printerId: null }),
        }}
      />
      {print.otherPrinter && (
        <div>
          <label className="mb-1.5 block text-field font-medium" htmlFor={nameId}>
            {uiText("Printer name")}
          </label>
          <Input
            id={nameId}
            value={print.otherPrinterName}
            onChange={(event) => update({ otherPrinterName: event.target.value })}
            maxLength={128}
            placeholder={uiText("e.g. Garage Prusa MK4")}
          />
        </div>
      )}
    </>
  );
}

function TimeFields({ draft: { print, update } }: { draft: UnlistedPrintDraft }) {
  const id = useId();
  return (
    <div className="grid gap-3 md:grid-cols-2">
      <FormField label={uiText("Started")} htmlFor={`${id}-started`} optional>
        <Input
          id={`${id}-started`}
          type="datetime-local"
          value={print.startedAt}
          onChange={(event) => update({ startedAt: event.target.value })}
        />
      </FormField>
      <FormField label={uiText("Finished")} htmlFor={`${id}-finished`} optional>
        <Input
          id={`${id}-finished`}
          type="datetime-local"
          value={print.finishedAt}
          onChange={(event) => update({ finishedAt: event.target.value })}
        />
      </FormField>
    </div>
  );
}

function LocalUsage({ draft, disabled }: { draft: UnlistedPrintDraft; disabled: boolean }) {
  const id = useId();
  const { print, update, rolls, grams, localChanged } = draft;
  const roll = print.local;
  const after =
    roll && !localChanged && grams !== null && grams > 0 && grams <= roll.remaining_g
      ? balanceAfter(roll, "adjust", -grams)
      : null;
  return (
    <>
      <OptionPicker
        label={uiText("Spool")}
        disabled={disabled}
        placeholder={uiText("No spool")}
        searchPlaceholder={uiText("Search spools")}
        value={localChanged ? null : (roll?.label_ref ?? null)}
        options={rolls.map((item) => ({
          value: item.label_ref,
          label: `#${item.id} · ${item.name}`,
          description: [item.material, item.location, gramsText(item.remaining_g)]
            .filter(Boolean)
            .join(" · "),
          disabled: item.remaining_g === 0,
        }))}
        onChange={(ref) =>
          update({
            local: rolls.find((item) => item.label_ref === ref) ?? null,
            used: "",
            spool: null,
          })
        }
        other={{
          label: uiText("No spool"),
          selected: !roll,
          onSelect: () => update({ local: null, used: "" }),
        }}
      />
      {roll && !localChanged && (
        <FormField label={uiText("materials.usedGrams")} htmlFor={id}>
          <Input
            id={id}
            disabled={disabled}
            inputMode="decimal"
            value={print.used}
            onChange={(event) => update({ used: event.target.value })}
          />
          <p role="status" className="mt-1 text-sm text-muted-foreground">
            {after === null
              ? uiText("materials.remainingWeight", { weight: gramsText(roll.remaining_g) })
              : uiText("materials.afterPrint", { weight: gramsText(after) })}
          </p>
        </FormField>
      )}
    </>
  );
}

function SpoolFields({ draft, disabled }: { draft: UnlistedPrintDraft; disabled: boolean }) {
  const { print, update, spools, spoolsQuery, spoolmanEnabled, needsSpoolReview } = draft;
  if (draft.rolls.length || print.local) return <LocalUsage draft={draft} disabled={disabled} />;
  return (
    <>
      {spoolmanEnabled && spoolsQuery.isError && (
        <ErrorState
          title={uiText("Couldn't load Spoolman spools.")}
          message={spoolmanErrorMessage(spoolsQuery.error)}
          retryLabel={uiText("Retry")}
          onRetry={() => void spoolsQuery.refetch()}
          retrying={spoolsQuery.isFetching}
        />
      )}
      {spoolmanEnabled && spools.length > 0 && (
        <SpoolPicker
          label={`${uiText("Spool")} ${uiText("(optional)")}`}
          inventory={spools}
          value={print.spool?.spool_id ?? null}
          selectionChanged={needsSpoolReview}
          onChange={(value) => {
            const choice = value === null ? null : spools.find((spool) => spool.id === value);
            if (choice !== undefined) update({ spool: choice ? chooseSpool(choice) : null });
          }}
          disabled={disabled}
        />
      )}
      {needsSpoolReview &&
        (spools.length ? (
          <p role="status" className="text-sm text-muted-foreground">
            {uiText("spoolman.selection.required")}
          </p>
        ) : (
          <Button type="button" size="sm" variant="outline" onClick={() => update({ spool: null })}>
            {uiText("spoolman.selection.clear")}
          </Button>
        ))}
    </>
  );
}

function FailureNote({
  draft: { print, update },
  focused,
}: {
  draft: UnlistedPrintDraft;
  focused: boolean;
}) {
  const id = useId();
  return (
    <div>
      <label className="mb-1.5 block text-field font-medium" htmlFor={id}>
        {uiText("What went wrong")}
      </label>
      <textarea
        id={id}
        rows={3}
        maxLength={1024}
        className={`${inputClasses} h-auto resize-none py-2`}
        ref={(node) => {
          if (focused) node?.setAttribute("autofocus", "");
        }}
        value={print.error}
        onChange={(event) => update({ error: event.target.value })}
        placeholder={uiText("Describe what went wrong…")}
      />
      <p className="mt-1.5 text-sm text-muted-foreground">
        {uiText("Saved with the record and shown in Activity.")}
      </p>
    </div>
  );
}

/** What a person knows about a print PrintStash never recorded. */
export function UnlistedPrintFields({
  draft,
  revision,
  outcome,
  focusNote,
  disabled,
}: {
  draft: UnlistedPrintDraft;
  revision: FileRead | undefined;
  outcome: RecordOutcome | null;
  focusNote: boolean;
  disabled: boolean;
}) {
  const filament = revision?.metadata?.filament_weight_g;
  return (
    <>
      <PrinterFields draft={draft} />
      <TimeFields draft={draft} />
      {filament != null && (
        <p className="text-sm text-muted-foreground">
          {uiText("Filament estimate")} · {formatPlateEstimate("filament_weight_g", filament)} ·{" "}
          {uiText("G-code estimate")}
        </p>
      )}
      <SpoolFields draft={draft} disabled={disabled} />
      {(outcome === "failed" || outcome === "cancelled") && (
        <FailureNote draft={draft} focused={focusNote} />
      )}
      {outcome === "failed" && (
        <PrintFailureCategoryField
          value={draft.print.category}
          onChange={(category) => draft.update({ category })}
          disabled={disabled}
        />
      )}
    </>
  );
}
