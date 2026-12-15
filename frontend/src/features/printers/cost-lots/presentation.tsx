import { RefreshCw } from "lucide-react";
import type { ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { ErrorState } from "@/components/ui/error-state";
import { exactMoneyTitle, formatMoney } from "@/lib/currency";
import { uiText } from "@/lib/locale";
import { splitUnit } from "@/lib/statistics-readings";
import { reason } from "./format";
import { lotText, type LotMessage } from "./text";

/**
 * A lot amount at its currency's precision, its code drawn quieter so a
 * column of amounts reads as numbers; the stored decimal stays in the title.
 */
export function Money({
  value,
  currency,
}: {
  value: string | null | undefined;
  currency: string | null;
}) {
  const { number, space, unit } = splitUnit(formatMoney(value, currency));
  return (
    <span title={exactMoneyTitle(value, currency)}>
      {number}
      {space}
      {unit && <span className="text-xs font-normal text-muted-foreground">{unit}</span>}
    </span>
  );
}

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
