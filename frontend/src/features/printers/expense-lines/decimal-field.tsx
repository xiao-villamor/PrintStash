import { Input } from "@/components/ui/input";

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
  return (
    <label className="grid gap-1 text-sm">
      {label}
      <Input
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
    </label>
  );
}
