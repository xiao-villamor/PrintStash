import { Copy } from "lucide-react";
import { useState, type ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { copyText } from "@/lib/clipboard";
import { uiText } from "@/lib/locale";

/** An address to paste somewhere else: what it is for, its value and a copy button. */
export function CopyField({
  label,
  detail,
  value,
  copyLabel,
  failed,
  action,
}: {
  label: string;
  detail: string;
  value: string;
  copyLabel: string;
  failed: string;
  /** A second action on the same address, after the copy button. */
  action?: ReactNode;
}) {
  const [status, setStatus] = useState<{ value: string; copied: boolean } | null>(null);
  const current = status?.value === value ? status : null;
  return (
    <div className="settings-list-row">
      <div>
        <p className="text-sm font-medium">{label}</p>
        <p className="text-field text-muted-foreground">{detail}</p>
        {current && !current.copied && (
          <p role="alert" className="text-field text-destructive">
            {failed}
          </p>
        )}
      </div>
      <div>
        <code className="min-w-0 rounded-md border border-border bg-background px-3 py-1.5 text-field break-all">
          {value}
        </code>
        <Button
          variant="outline"
          size="sm"
          aria-label={copyLabel}
          onClick={() =>
            void copyText(value).then(
              () => setStatus({ value, copied: true }),
              () => setStatus({ value, copied: false }),
            )
          }
        >
          <Copy className="size-3.5" aria-hidden />
          {current?.copied ? uiText("Copied") : uiText("Copy")}
        </Button>
        {action}
        <span role="status" className="sr-only">
          {current?.copied && uiText("Copied")}
        </span>
      </div>
    </div>
  );
}
