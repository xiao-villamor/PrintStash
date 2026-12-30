import { useId, type ReactNode } from "react";
import { RadioOption } from "@/components/ui/radio-option";
import { cn } from "@/lib/utils";

/** Visible choices keep the available printer and revision decisions together. */
export function ChoiceField<T extends string | number>({
  label,
  value,
  options,
  onChange,
  disabled = false,
  inline = false,
}: {
  label: ReactNode;
  value: T | null;
  options: readonly { value: T; label: ReactNode; description?: ReactNode; disabled?: boolean }[];
  onChange: (value: T) => void;
  disabled?: boolean;
  inline?: boolean;
}) {
  const name = useId();
  return (
    <fieldset className="min-w-0" disabled={disabled}>
      <legend className="mb-1.5 text-field font-medium">{label}</legend>
      <div
        className={cn(
          "max-h-72 overflow-auto *:rounded-lg *:border *:border-border *:has-checked:border-ring",
          inline ? "flex flex-wrap gap-1.5" : "grid gap-2 *:px-3",
        )}
      >
        {options.map((option) => (
          <RadioOption
            key={option.value}
            name={name}
            value={option.value}
            checked={value === option.value}
            disabled={option.disabled}
            onChange={() => onChange(option.value)}
          >
            <span>{option.label}</span>
            {option.description && (
              <small className="mt-0.5 block text-xs text-muted-foreground">
                {option.description}
              </small>
            )}
          </RadioOption>
        ))}
      </div>
    </fieldset>
  );
}
