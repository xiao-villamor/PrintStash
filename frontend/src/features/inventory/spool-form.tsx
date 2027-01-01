import { useId, type ReactNode } from "react";

import { Button } from "@/components/ui/button";
import { ErrorState } from "@/components/ui/error-state";
import { FieldErrors } from "@/components/ui/field-errors";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Modal } from "@/components/ui/modal";
import { useFormValidation } from "@/lib/form-validation";
import { uiText } from "@/lib/locale";
import type { Spool } from "@/types/inventory";

import { MAX_GRAMS, gramsText, readWeight } from "./balance";
import { useInventoryText } from "./text";
import type { SaveProblem } from "./use-spool-save";

/** The frame of a dialog that writes one spool: fields, what went wrong, Cancel and Save. */
export function SpoolForm({
  open,
  onClose,
  title,
  saving,
  problem,
  useLatestLabel,
  onUseLatest,
  onSubmit,
  children,
}: {
  open: boolean;
  onClose: () => void;
  title: string;
  saving: boolean;
  problem: SaveProblem | null;
  useLatestLabel: string;
  onUseLatest: (latest: Spool) => void;
  onSubmit: () => void;
  children: ReactNode;
}) {
  const text = useInventoryText();
  const id = useId();
  const { errors, formProps, handle } = useFormValidation();
  const conflicted = problem?.kind === "conflict";
  return (
    <Modal
      open={open}
      onClose={onClose}
      dismissible={!saving}
      title={title}
      footer={
        <>
          <Button type="button" variant="outline" onClick={onClose} disabled={saving}>
            {uiText("Cancel")}
          </Button>
          <Button type="submit" form={id} loading={saving} disabled={conflicted}>
            {uiText("Save")}
          </Button>
        </>
      }
    >
      <form
        {...formProps}
        id={id}
        className="space-y-5"
        onSubmit={(event) =>
          handle(event, (valid) => {
            valid.preventDefault();
            if (!saving && !conflicted) onSubmit();
          })
        }
      >
        <FieldErrors errors={errors}>{children}</FieldErrors>
        {problem?.kind === "refused" && <ErrorState message={problem.message} />}
        {problem?.kind === "conflict" && (
          <ErrorState
            message={text("conflict")}
            actions={
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => onUseLatest(problem.latest)}
              >
                {useLatestLabel}
              </Button>
            }
          />
        )}
      </form>
    </Modal>
  );
}

interface FieldProps {
  label: string;
  value: string;
  onChange: (value: string) => void;
  optional?: boolean;
  hint?: string;
  autoFocus?: boolean;
  maxLength?: number;
}

function Field({
  label,
  value,
  onChange,
  optional = false,
  hint,
  autoFocus = false,
  maxLength,
  problem,
  weight = false,
}: FieldProps & { problem: string | null; weight?: boolean }) {
  const id = useId();
  return (
    <FormField
      label={label}
      htmlFor={id}
      optional={optional}
      hint={hint}
      hintId={hint ? `${id}-hint` : undefined}
    >
      <Input
        id={id}
        ref={(input) => {
          input?.setCustomValidity(problem ?? "");
        }}
        value={value}
        required={!optional}
        maxLength={maxLength}
        inputMode={weight ? "decimal" : undefined}
        autoComplete="off"
        aria-describedby={hint ? `${id}-hint` : undefined}
        data-autofocus={autoFocus ? "" : undefined}
        onChange={(event) => onChange(event.target.value)}
      />
    </FormField>
  );
}

export function TextField(props: FieldProps) {
  const blank = props.value !== "" && !props.value.trim() && !props.optional;
  return <Field {...props} problem={blank ? uiText("This field is required.") : null} />;
}

/** A weight as typed. `check` refuses a readable weight that makes no sense for this spool. */
export function WeightField({
  check,
  ...props
}: FieldProps & { check?: (grams: number) => string | null }) {
  const text = useInventoryText();
  const problem = (() => {
    if (!props.value.trim()) return null;
    const read = readWeight(props.value);
    if ("problem" in read) return text(`error.${read.problem}`);
    if (Math.abs(read.grams) > MAX_GRAMS)
      return text("error.tooHeavy", { weight: gramsText(MAX_GRAMS) });
    return check?.(read.grams) ?? null;
  })();
  return <Field {...props} weight problem={problem} />;
}
