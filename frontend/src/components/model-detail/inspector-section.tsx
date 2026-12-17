import { useId, type ReactNode } from "react";
import { ChevronRight } from "lucide-react";
import { Card } from "@/components/ui/card";
import { cn } from "@/lib/utils";

/**
 * A small label above a soft card, with at most one action on the label line.
 * See DESIGN.md "Sections and records" (Inspector).
 */
export function InspectorSection({
  title,
  actions,
  children,
}: {
  title: ReactNode;
  actions?: ReactNode;
  children?: ReactNode;
}) {
  const headingId = useId();
  return (
    <section aria-labelledby={headingId} className="min-w-0 space-y-1.5">
      <div className="flex min-h-7 flex-wrap items-center justify-between gap-x-3 gap-y-1 ps-1">
        <h2 id={headingId} className="text-sm font-medium text-muted-foreground">
          {title}
        </h2>
        {actions}
      </div>
      {children}
    </section>
  );
}

/** A soft surface whose rows are divided by hairlines. */
export function SoftCard({ children, className }: { children: ReactNode; className?: string }) {
  return (
    <Card
      className={cn(
        "min-w-0 divide-y divide-border overflow-hidden rounded-lg border border-border bg-card",
        className,
      )}
    >
      {children}
    </Card>
  );
}

/** Label/value rows inside a soft card. */
export function PropertyList({ children, label }: { children: ReactNode; label?: string }) {
  return (
    <dl aria-label={label} className="@container/properties divide-y divide-border">
      {children}
    </dl>
  );
}

export function PropertyRow({
  label,
  icon,
  children,
  layout = "inline",
}: {
  label: ReactNode;
  icon?: ReactNode;
  children: ReactNode;
  layout?: "inline" | "stacked";
}) {
  return (
    <div
      className={cn(
        "grid min-h-10 min-w-0 px-4 py-2",
        layout === "stacked"
          ? "grid-cols-1 gap-1"
          : "grid-cols-1 gap-1 @min-[21rem]/properties:grid-cols-[8.5rem_minmax(0,1fr)] @min-[21rem]/properties:items-center @min-[21rem]/properties:gap-3",
      )}
    >
      <dt className="flex min-w-0 items-center gap-2 text-sm text-muted-foreground">
        {icon && (
          <span className="shrink-0 [&_svg]:size-4" aria-hidden>
            {icon}
          </span>
        )}
        <span className="min-w-0 truncate">{label}</span>
      </dt>
      <dd
        className={cn(
          "min-w-0 text-sm wrap-anywhere",
          layout === "inline" && "flex flex-wrap items-center gap-1.5",
        )}
      >
        {children}
      </dd>
    </div>
  );
}

/** A full-width row that opens another view in the app. */
export function CardLinkRow({ children }: { children: ReactNode }) {
  return (
    <span className="flex min-h-10 items-center justify-between gap-3 px-4 py-2 text-sm">
      <span className="min-w-0">{children}</span>
      <ChevronRight className="size-4 shrink-0 text-muted-foreground" aria-hidden />
    </span>
  );
}
