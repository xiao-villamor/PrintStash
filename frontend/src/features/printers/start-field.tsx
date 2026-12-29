import { useId } from "react";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { RadioOption } from "@/components/ui/radio-option";
import { uiText } from "@/lib/locale";
import {
  cheapestStartText,
  localMinute,
  START_LIMIT,
  type StartDraft,
  type StartSchedule,
} from "./start-schedule";

/** When a queued print may start. Cheap electricity is offered only when it can be worked out. */
export function QueueStartField({
  draft,
  schedule,
  onChange,
  disabled,
}: {
  draft: StartDraft;
  schedule: StartSchedule;
  onChange: (draft: StartDraft) => void;
  disabled?: boolean;
}) {
  const id = useId();
  const { cheapest, problem } = schedule;
  const { mode } = draft;
  const now = new Date();
  const offersCheapest = mode === "cheapest" || cheapest.checking || cheapest.start !== null;
  const reason = cheapest.failed ? "fleet.start.unavailable" : cheapest.refusal;
  const options = [
    { value: "asap", label: uiText("fleet.start.asap") },
    { value: "at_time", label: uiText("fleet.start.atTime") },
    { value: "cheapest", label: uiText("fleet.start.cheapest") },
  ] as const;
  return (
    <fieldset className="queue-compose-group space-y-3" disabled={disabled}>
      <legend>{uiText("fleet.start.legend")}</legend>
      <div className="queue-options">
        {options
          .filter(({ value }) => value !== "cheapest" || offersCheapest)
          .map(({ value, label }) => (
            <RadioOption
              key={value}
              name={id}
              checked={mode === value}
              disabled={value === "cheapest" && mode !== value && cheapest.start === null}
              onChange={() => onChange({ ...draft, mode: value })}
            >
              {label}
            </RadioOption>
          ))}
      </div>
      {mode !== "asap" && (
        <FormField
          className="max-w-72"
          label={uiText(mode === "at_time" ? "fleet.start.at" : "fleet.start.latest")}
          htmlFor={`${id}-time`}
          errorId={`${id}-problem`}
          error={problem && uiText(problem)}
        >
          <Input
            id={`${id}-time`}
            type="datetime-local"
            min={localMinute(now)}
            max={localMinute(new Date(now.getTime() + START_LIMIT[mode]))}
            value={mode === "at_time" ? draft.at : draft.latest}
            onChange={(event) =>
              onChange({ ...draft, [mode === "at_time" ? "at" : "latest"]: event.target.value })
            }
          />
        </FormField>
      )}
      {mode === "cheapest" && !problem && (
        <p role="status" className="text-sm font-medium">
          {cheapest.start
            ? cheapestStartText(cheapest.start, now)
            : cheapest.failed
              ? uiText("fleet.start.unavailable")
              : cheapest.checking && uiText("fleet.start.checking")}
        </p>
      )}
      {mode !== "asap" ? (
        <p className="text-sm text-muted-foreground">{uiText("fleet.start.unattended")}</p>
      ) : null}
      {mode !== "cheapest" && reason && (
        <p className="text-sm text-muted-foreground">{uiText(reason)}</p>
      )}
    </fieldset>
  );
}
