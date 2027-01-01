import { useState, type Ref } from "react";
import { Button } from "@/components/ui/button";
import { gramsText, readWeight } from "@/features/inventory";
import { Input, inputClasses } from "@/components/ui/input";
import { uiText, type MessageKey } from "@/lib/locale";
import type {
  ReservationAccountingItem,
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
  localRolls,
  blocked,
  busy,
  expired,
  focusRef,
  onSave,
  onCancel,
}: {
  spoolIds: readonly number[];
  localRolls?: ReservationAccountingItem["local_rolls"];
  blocked: boolean;
  busy: boolean;
  expired: boolean;
  focusRef: Ref<HTMLFormElement>;
  onSave: (input: ReservationAccountingInput) => void;
  onCancel: () => void;
}) {
  const [choices, setChoices] = useState(
    new Map<number, ReservationAccountingResolution | "deduct">(),
  );
  const [amounts, setAmounts] = useState<Record<number, string>>({});
  const spools = spoolIds.flatMap((id): ReservationAccountingInput["spools"] => {
    const resolution = choices.get(id);
    if (resolution === "deduct") {
      const roll = localRolls?.[id];
      const input = readWeight(amounts[id] ?? "");
      if (!roll || !("grams" in input) || input.grams <= 0 || input.grams > roll.remaining_g)
        return [];
      return [{ spool_id: id, resolution, revision: roll.revision, grams: input.grams }];
    }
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
        <div key={id} className="space-y-2">
          <label className="field-label">
            <span>{uiText("Spool {value1}", { value1: String(id) })}</span>
            <select
              className={inputClasses}
              disabled={busy || expired}
              value={choices.get(id) ?? ""}
              onChange={(event) => {
                const resolution =
                  event.target.value === "deduct" && localRolls?.[id]
                    ? "deduct"
                    : resolutionOptions.find((option) => option === event.target.value);
                setChoices((previous) => {
                  const next = new Map(previous);
                  if (resolution) next.set(id, resolution);
                  else next.delete(id);
                  return next;
                });
              }}
            >
              <option value="">{uiText("fleet.reservations.chooseResolution")}</option>
              {localRolls?.[id] && <option value="deduct">{uiText("materials.usedGrams")}</option>}
              {resolutionOptions
                .filter((option) => !localRolls?.[id] || option !== "adjusted_externally")
                .map((option) => (
                  <option key={option} value={option}>
                    {uiText(resolutions[option])}
                  </option>
                ))}
            </select>
          </label>
          {choices.get(id) === "deduct" && localRolls?.[id] && (
            <label className="field-label">
              <span>
                {localRolls[id].name} · {uiText("materials.usedGrams")}
              </span>
              <Input
                inputMode="decimal"
                disabled={busy || expired}
                value={amounts[id] ?? ""}
                onChange={(event) => {
                  const amount = event.target.value;
                  setAmounts((before) => ({ ...before, [id]: amount }));
                }}
              />
              <span className="text-xs text-muted-foreground">
                {uiText("materials.remainingWeight", {
                  weight: gramsText(localRolls[id].remaining_g),
                })}
              </span>
            </label>
          )}
        </div>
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
