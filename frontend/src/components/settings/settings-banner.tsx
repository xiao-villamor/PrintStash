import type { LucideIcon } from "lucide-react";
import type { ReactNode } from "react";
import { cn } from "@/lib/utils";

/** What matters most on a page, above its groups: one sentence, its detail and what to do. */
export function SettingsBanner({
  icon: Icon,
  tone,
  label,
  title,
  detail,
  live = false,
  children,
}: {
  /** Absent while the state is not known yet. */
  icon?: LucideIcon;
  tone?: "success" | "warning";
  /** Names the banner when it holds the state of the page. */
  label?: string;
  title: string;
  detail?: ReactNode;
  /** The sentence changes while the page is open. */
  live?: boolean;
  children?: ReactNode;
}) {
  return (
    <section
      aria-label={label ?? title}
      className="flex flex-wrap items-center gap-x-4 gap-y-3 rounded-lg border border-border bg-card px-5 py-4"
    >
      <div className="flex min-w-0 flex-1 basis-60 items-center gap-3">
        {Icon && (
          <Icon
            className={cn(
              "size-4 shrink-0",
              tone === "success"
                ? "text-success"
                : tone === "warning"
                  ? "text-warning"
                  : "text-muted-foreground",
            )}
            aria-hidden
          />
        )}
        <div className="min-w-0" role={live ? "status" : undefined}>
          <p className="text-sm font-medium">{title}</p>
          {detail && <p className="text-field text-muted-foreground">{detail}</p>}
        </div>
      </div>
      {children && <div className="flex flex-wrap gap-2">{children}</div>}
    </section>
  );
}
