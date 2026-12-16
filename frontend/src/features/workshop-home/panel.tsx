import { ArrowUpRight } from "lucide-react";
import { useId, useRef, type ReactNode } from "react";
import { buttonVariants } from "@/components/ui/button";
import { ErrorState } from "@/components/ui/error-state";
import { useI18n } from "@/lib/i18n";
import { Link } from "@/lib/link";
import { useFitItems } from "./grid/use-fit-items";

/**
 * One framed Home widget: a titled header with its scope or action, then the
 * body. It fills its grid cell, and its lists end on the last entry the cell holds.
 */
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
  const body = useRef<HTMLDivElement>(null);
  useFitItems(body);
  return (
    <section
      aria-labelledby={id}
      className="flex h-full min-h-0 min-w-0 flex-col overflow-hidden rounded-lg border border-border bg-card"
    >
      <div className="flex min-h-12 shrink-0 flex-wrap items-center justify-between gap-x-3 gap-y-1 border-b border-border px-4 py-2">
        <div className="flex min-w-0 items-baseline gap-2">
          <h2 id={id} className="truncate text-sm font-semibold text-foreground">
            {title}
          </h2>
          {status && <span className="truncate text-xs text-muted-foreground">{status}</span>}
        </div>
        {action}
      </div>
      <div ref={body} className="min-h-0 flex-1 overflow-hidden">
        {children}
      </div>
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

/** Where a widget's full view lives: one quiet arrow in the header, named for the place it opens. */
export function PanelLink({ href, label }: { href: string; label: string }) {
  return (
    <Link
      href={href}
      aria-label={label}
      title={label}
      className={buttonVariants({
        variant: "ghost",
        size: "icon-sm",
        className: "-me-2 size-8 shrink-0",
      })}
    >
      <ArrowUpRight className="size-4" aria-hidden />
    </Link>
  );
}
