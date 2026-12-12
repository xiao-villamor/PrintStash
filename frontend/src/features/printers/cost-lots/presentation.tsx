import { RefreshCw } from "lucide-react";
import type { ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { ErrorState } from "@/components/ui/error-state";
import { uiText } from "@/lib/locale";
import { reason } from "./format";
import { lotText, type LotMessage } from "./text";

export function MissingList({ codes }: { codes: string[] }) {
  const labels = [...new Set(codes.map((code) => reason(code, "missing")))];
  if (labels.length === 0) return null;
  return (
    <ul className="list-disc space-y-1 ps-5 text-sm text-warning">
      {labels.map((label) => (
        <li key={label}>{label}</li>
      ))}
    </ul>
  );
}

export function Facts({ fields }: { fields: [string, ReactNode][] }) {
  return (
    <dl className="grid gap-x-6 gap-y-2 sm:grid-cols-3">
      {fields.map(([label, value]) => (
        <div key={label} className="min-w-0">
          <dt className="text-sm text-muted-foreground">{label}</dt>
          <dd className="text-sm font-medium break-words">{value}</dd>
        </div>
      ))}
    </dl>
  );
}

export function Loading() {
  return (
    <p role="status" className="text-sm text-muted-foreground">
      {lotText("pending")}
    </p>
  );
}

export function ReadFailure({
  message,
  retry,
  busy,
}: {
  message: LotMessage;
  retry: () => void;
  busy?: boolean;
}) {
  return (
    <ErrorState
      message={lotText(message)}
      onRetry={retry}
      retrying={busy}
      retryLabel={uiText("Retry")}
    />
  );
}

export function RefreshButton({
  children,
  onClick,
  disabled,
}: {
  children: ReactNode;
  onClick: () => void;
  disabled?: boolean;
}) {
  return (
    <Button size="sm" type="button" variant="outline" onClick={onClick} disabled={disabled}>
      <RefreshCw className="size-4" aria-hidden />
      {children}
    </Button>
  );
}
