import { useId, type ComponentProps, type ReactNode } from "react";
import { Input } from "@/components/ui/input";
import { cn } from "@/lib/utils";

/** One text setting: its name and hint on the left, the field and what goes with it on the right. */
export function PreferenceInput({
  label,
  hint,
  children,
  wide = false,
  className,
  ...props
}: ComponentProps<typeof Input> & {
  label: string;
  hint?: string;
  children?: ReactNode;
  wide?: boolean;
}) {
  const id = useId();
  const input = (
    <Input
      id={id}
      aria-describedby={hint ? `${id}-hint` : undefined}
      className={cn("min-w-0 flex-1", className)}
      {...props}
    />
  );
  return (
    <div className={cn("settings-preference-row", wide && "settings-preference-row--wide")}>
      <span>
        <label htmlFor={id}>{label}</label>
        {hint && (
          <span id={`${id}-hint`} className="settings-row-hint">
            {hint}
          </span>
        )}
      </span>
      <div className="flex min-w-0 items-center gap-2">
        {input}
        {children}
      </div>
    </div>
  );
}
