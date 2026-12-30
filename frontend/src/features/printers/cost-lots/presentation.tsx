import { CircleAlert, RefreshCw } from "lucide-react";
import type { ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { ErrorState } from "@/components/ui/error-state";
import { exactMoneyTitle, formatAmount, formatMoney } from "@/lib/currency";
import { uiText } from "@/lib/locale";
import { splitUnit } from "@/lib/statistics-readings";
import { cn } from "@/lib/utils";
import { missingText } from "./format";
import { lotText, type LotMessage } from "./text";

/**
 * A lot amount at its currency's precision; the stored decimal stays in the
 * title. `showUnit={false}` leaves the currency to the column's heading.
 */
export function Money({
  value,
  currency,
  showUnit = true,
}: {
  value: string | null | undefined;
  currency: string | null;
  showUnit?: boolean;
}) {
  if (value == null)
    return (
      <span className="font-sans text-sm font-normal text-muted-foreground">
        {lotText("notPriced")}
      </span>
    );
  const { number, space, unit } = splitUnit(
    showUnit ? formatMoney(value, currency) : formatAmount(value, currency),
  );
  return (
    <span title={exactMoneyTitle(value, currency)}>
      {number}
      {space}
      {unit && <span className="text-xs font-normal text-muted-foreground">{unit}</span>}
    </span>
  );
}

/**
 * What a lot or a print still lacks, drawn like the report's setup checklist:
 * the warning icon carries the state and the words stay in body text.
 */
export function MissingList({ codes, compact }: { codes: string[]; compact?: boolean }) {
  const labels = [...new Set(codes.map(missingText))];
  if (labels.length === 0) return null;
  return (
    <ul className={cn("grid gap-1.5", compact ? "text-xs text-muted-foreground" : "text-sm")}>
      {labels.map((label) => (
        <li key={label} className="flex items-start gap-2">
          <CircleAlert
            aria-hidden
            className={cn("shrink-0 text-warning", compact ? "mt-px size-4" : "mt-0.5 size-4")}
          />
          <span className="min-w-0">{label}</span>
        </li>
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
