import { Copy } from "lucide-react";
import { useState, type ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { copyText } from "@/lib/clipboard";
import { uiText } from "@/lib/locale";

function useCopied(value: string) {
  const [status, setStatus] = useState<{ value: string; copied: boolean } | null>(null);
  const current = status?.value === value ? status : null;
  return {
    copied: current?.copied === true,
    refused: current?.copied === false,
    copy: () =>
      void copyText(value).then(
        () => setStatus({ value, copied: true }),
        () => setStatus({ value, copied: false }),
      ),
  };
}

function CopyValue({
  value,
  copyLabel,
  copied,
  copy,
}: {
  value: string;
  copyLabel: string;
  copied: boolean;
  copy: () => void;
}) {
  return (
    <>
      <code className="min-w-0 rounded-md border border-border bg-background px-3 py-1.5 text-field break-all">
        {value}
      </code>
      <Button variant="outline" size="sm" aria-label={copyLabel} onClick={copy}>
        <Copy className="size-4" aria-hidden />
        {copied ? uiText("Copied") : uiText("Copy")}
      </Button>
      <span role="status" className="sr-only">
        {copied && uiText("Copied")}
      </span>
    </>
  );
}

interface CopyFieldProps {
  label: string;
  detail: string;
  value: string;
  copyLabel: string;
  failed: string;
}

/** An address to paste somewhere else: what it is for, its value and a copy button. */
export function CopyField({
  label,
  detail,
  value,
  copyLabel,
  failed,
  action,
}: CopyFieldProps & { action?: ReactNode }) {
  const { refused, ...status } = useCopied(value);
  return (
    <div className="settings-list-row">
      <div>
        <p className="text-sm font-medium">{label}</p>
        <p className="text-field text-muted-foreground">{detail}</p>
        {refused && (
          <p role="alert" className="text-field text-destructive">
            {failed}
          </p>
        )}
      </div>
      <div>
        <CopyValue value={value} copyLabel={copyLabel} {...status} />
        {action}
      </div>
    </div>
  );
}

/** The same address outside Settings, laid out like a form field. */
export function StackedCopyField({ label, detail, value, copyLabel, failed }: CopyFieldProps) {
  const { refused, ...status } = useCopied(value);
  return (
    <div className="space-y-1.5">
      <p className="text-xs font-medium">{label}</p>
      <div className="flex flex-wrap items-center gap-2">
        <CopyValue value={value} copyLabel={copyLabel} {...status} />
      </div>
      <p className="text-xs text-muted-foreground">{detail}</p>
      {refused && (
        <p role="alert" className="text-xs text-destructive">
          {failed}
        </p>
      )}
    </div>
  );
}

export function CopyMessageRow({ label, detail, value, copyLabel, failed }: CopyFieldProps) {
  const { copied, refused, copy } = useCopied(value);
  return (
    <div className="settings-list-row">
      <div>
        <p className="text-sm font-medium">{label}</p>
        <p className="text-field text-muted-foreground">{detail}</p>
        {refused && (
          <>
            <p role="alert" className="text-field text-destructive">
              {failed}
            </p>
            <p className="mt-1 select-all text-field break-words">{value}</p>
          </>
        )}
      </div>
      <div>
        <Button variant="outline" size="sm" onClick={copy} aria-live="polite">
          <Copy className="size-4" aria-hidden />
          {copied ? uiText("Copied") : copyLabel}
        </Button>
      </div>
    </div>
  );
}
