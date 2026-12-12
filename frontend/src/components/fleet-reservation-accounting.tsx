import { useState, type Ref } from "react";
import { Button } from "@/components/ui/button";
import { inputClasses } from "@/components/ui/input";
import { uiText, type MessageKey } from "@/lib/locale";
import type {
  ReservationAccountingInput,
  ReservationAccountingResolution,
} from "@/types/spool-reservations";

const resolutions = {
  already_accounted: "spoolman.review.alreadyAccounted",
  adjusted_externally: "spoolman.review.adjustedExternally",
  no_adjustment_needed: "spoolman.review.noAdjustment",
} satisfies Record<ReservationAccountingResolution, MessageKey>;

const resolutionOptions = Object.keys(resolutions).filter(
  (value): value is ReservationAccountingResolution => Object.hasOwn(resolutions, value),
);

export function FleetReservationAccounting({
  spoolIds,
  blocked,
  busy,
  expired,
  focusRef,
  onSave,
  onCancel,
}: {
  spoolIds: readonly number[];
  blocked: boolean;
  busy: boolean;
  expired: boolean;
  focusRef: Ref<HTMLFormElement>;
  onSave: (input: ReservationAccountingInput) => void;
  onCancel: () => void;
}) {
  const [choices, setChoices] = useState(new Map<number, ReservationAccountingResolution>());
  const spools = spoolIds.flatMap((id) => {
    const resolution = choices.get(id);
    return resolution ? [{ spool_id: id, resolution }] : [];
  });
  const ready = spools.length > 0 && spools.length === spoolIds.length;
  return (
    <form
      ref={focusRef}
      tabIndex={-1}
      className="space-y-2 outline-none"
      onSubmit={(event) => {
        event.preventDefault();
        if (ready && !blocked && !busy) onSave({ spools });
      }}
    >
      <p>{uiText("fleet.reservations.accountingHelp")}</p>
      {spoolIds.map((id) => (
        <label key={id} className="block space-y-1">
          <span>{uiText("Spool {value1}", { value1: String(id) })}</span>
          <select
            className={inputClasses}
            disabled={busy || expired}
            value={choices.get(id) ?? ""}
            onChange={(event) => {
              const resolution = resolutionOptions.find((option) => option === event.target.value);
              setChoices((previous) => {
                const next = new Map(previous);
                if (resolution) next.set(id, resolution);
                else next.delete(id);
                return next;
              });
            }}
          >
            <option value="">{uiText("fleet.reservations.chooseResolution")}</option>
            {resolutionOptions.map((option) => (
              <option key={option} value={option}>
                {uiText(resolutions[option])}
              </option>
            ))}
          </select>
        </label>
      ))}
      <div className="flex flex-wrap gap-2">
        <Button size="sm" type="submit" disabled={blocked || busy || !ready}>
          {uiText("fleet.reservations.saveAccounting")}
        </Button>
        <Button size="sm" type="button" variant="outline" disabled={busy} onClick={onCancel}>
          {uiText("Cancel")}
        </Button>
      </div>
    </form>
  );
}
