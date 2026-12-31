import { useId } from "react";
import { formatBytes } from "@/components/settings/settings-format";
import type { RetentionText } from "@/components/settings/snapshot-retention/text";
import {
  PERIODS,
  type Retention,
  type RetentionOutcome,
} from "@/components/settings/snapshot-retention/use-retention";
import { SettingsNotice } from "@/components/settings-card";
import { FieldErrors } from "@/components/ui/field-errors";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { PRUNE_DELAY_HOURS } from "@/lib/api/snapshot-retention";
import { useFormValidation } from "@/lib/form-validation";

function Outcome({ outcome, text }: { outcome: RetentionOutcome; text: RetentionText }) {
  const failed = outcome.kind === "failed";
  return (
    <SettingsNotice
      role={failed ? "alert" : "status"}
      tone={failed ? "danger" : "success"}
      title={outcome.message}
    >
      {outcome.kind === "removed" && (
        <p className="text-sm">{text("done.forget.next", { hours: PRUNE_DELAY_HOURS })}</p>
      )}
      {outcome.kind === "freed" && (
        <p className="text-sm">
          {outcome.markedBytes > 0
            ? text("done.prune.next", {
                size: formatBytes(outcome.markedBytes),
                hours: PRUNE_DELAY_HOURS,
              })
            : text("done.prune.nothing")}
        </p>
      )}
    </SettingsNotice>
  );
}

export function PolicyForm({
  formId,
  retention,
  text,
}: {
  formId: string;
  retention: Retention;
  text: RetentionText;
}) {
  const id = useId();
  const validation = useFormValidation();
  const { draft, outcome } = retention;
  return (
    <form
      id={formId}
      {...validation.formProps}
      className="grid gap-5"
      onSubmit={(event) =>
        validation.handle(event, () => {
          event.preventDefault();
          void retention.preview();
        })
      }
    >
      {outcome && <Outcome outcome={outcome} text={text} />}
      <p className="text-sm">{text("policy")}</p>
      <FieldErrors errors={validation.errors}>
        <div className="grid items-start gap-4 sm:grid-cols-3">
          {PERIODS.map((period) => (
            <FormField
              key={period}
              label={text(period)}
              htmlFor={`${id}-${period}`}
              hint={text(`${period}.hint`)}
              hintId={`${id}-${period}-hint`}
            >
              <Input
                id={`${id}-${period}`}
                type="number"
                inputMode="numeric"
                required
                min={1}
                max={100}
                step={1}
                className="font-mono"
                aria-describedby={`${id}-${period}-hint`}
                value={draft[period]}
                disabled={retention.pending !== null}
                onChange={(event) => retention.edit(period, event.target.value)}
              />
            </FormField>
          ))}
        </div>
      </FieldErrors>
      <p className="text-sm text-muted-foreground">{text("policy.safe")}</p>
    </form>
  );
}
