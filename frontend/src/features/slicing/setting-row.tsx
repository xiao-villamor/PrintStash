import type { ReactNode } from "react";
import { RotateCcw } from "lucide-react";
import { Button } from "@/components/ui/button";
import type { SliceText } from "./text";

export function SettingRow({
  label,
  text,
  onReset,
  error,
  hint,
  children,
}: {
  label: string;
  text: SliceText;
  onReset?: (() => void) | undefined;
  error?: string | undefined;
  hint?: string | undefined;
  children: ReactNode;
}) {
  const name = text("resetOne", { name: label });
  return (
    <div className="grid min-h-8 grid-cols-[8.5rem_minmax(0,1fr)_1.75rem] items-center gap-x-3">
      <span className={onReset ? "text-chart-1" : "text-muted-foreground"}>{label}</span>
      {children}
      {onReset && (
        <Button
          size="sm"
          className="size-7 p-0"
          variant="ghost"
          aria-label={name}
          title={name}
          onClick={onReset}
        >
          <RotateCcw className="size-4" />
        </Button>
      )}
      {error && (
        <span role="alert" className="col-span-3 mt-1 text-xs text-destructive">
          {error}
        </span>
      )}
      {hint && <span className="col-span-3 mt-1 text-xs text-muted-foreground">{hint}</span>}
    </div>
  );
}
