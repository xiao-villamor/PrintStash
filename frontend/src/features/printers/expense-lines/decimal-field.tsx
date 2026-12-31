import { useId } from "react";
import { Input } from "@/components/ui/input";
import { uiText } from "@/lib/locale";

const decimalPattern = "[0-9]{1,19}(?:[.][0-9]{1,6})?";

type DecimalFieldProps = {
  label: string;
  value: string;
  onChange: (value: string) => void;
  pattern?: string;
  required?: boolean;
  placeholder?: string;
};

export function DecimalField({
  label,
  value,
  onChange,
  pattern = decimalPattern,
  required = true,
  placeholder,
}: DecimalFieldProps) {
  const id = useId();
  const negative = /^\s*[-−]/.test(value);
  return (
    <div className="field-label">
      <label htmlFor={id}>{label}</label>
      <Input
        id={id}
        aria-invalid={negative || undefined}
        aria-describedby={negative ? `${id}-error` : undefined}
        type="text"
        inputMode="decimal"
        pattern={pattern}
        maxLength={26}
        required={required}
        value={value}
        placeholder={placeholder}
        onChange={(event) => onChange(event.target.value.replace(",", "."))}
        className="tabular-nums"
      />
      {negative && (
        <p id={`${id}-error`} className="text-sm font-normal text-destructive">
          {uiText("expenseCatalog.negative")}
        </p>
      )}
    </div>
  );
}
