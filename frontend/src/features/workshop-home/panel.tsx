import { useId, type ReactNode } from "react";
import { ErrorState } from "@/components/ui/error-state";
import { useI18n } from "@/lib/i18n";

/** One framed Home region: a titled header with its scope or action, then the body. */
export function Panel({
  title,
  status,
  action,
  children,
}: {
  title: string;
  /** Scope or freshness, read before the action. */
  status?: ReactNode;
  action?: ReactNode;
  children: ReactNode;
}) {
  const id = useId();
  return (
    <section
      aria-labelledby={id}
      className="min-w-0 overflow-hidden rounded-lg border border-border bg-card"
    >
      <div className="flex min-h-12 flex-wrap items-center justify-between gap-x-3 gap-y-1 border-b border-border px-4 py-2">
        <div className="flex min-w-0 items-baseline gap-2">
          <h2 id={id} className="text-sm font-semibold text-foreground">
            {title}
          </h2>
          {status && <span className="truncate text-xs text-muted-foreground">{status}</span>}
        </div>
        {action}
      </div>
      {children}
    </section>
  );
}

export function Note({ children }: { children: ReactNode }) {
  return (
    <p role="status" className="px-4 py-3 text-sm text-muted-foreground">
      {children}
    </p>
  );
}

export function ReadError({ message, retry }: { message: string; retry: () => void }) {
  const { t } = useI18n();
  return <ErrorState className="m-3" message={message} retryLabel={t("Retry")} onRetry={retry} />;
}
