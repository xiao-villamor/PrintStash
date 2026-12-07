import type { ReactNode } from "react";
import { useId } from "react";

import { Card } from "@/components/ui/card";
import { cn } from "@/lib/utils";

/**
 * One framed Statistics panel: a header strip with the title and its status,
 * then the content, as the printer page frames its sections.
 */
export function StatsPanel({
  title,
  status,
  children,
  className,
}: {
  title: ReactNode;
  status?: ReactNode;
  children: ReactNode;
  className?: string;
}) {
  const titleId = useId();
  return (
    <Card
      aria-labelledby={titleId}
      role="region"
      className={cn("min-w-0 overflow-hidden", className)}
    >
      <div className="flex min-h-10 flex-wrap items-center justify-between gap-x-3 gap-y-1 border-b bg-muted/30 px-4 py-2">
        <h2 id={titleId} className="text-sm font-semibold">
          {title}
        </h2>
        {status && <div className="text-xs text-muted-foreground">{status}</div>}
      </div>
      {children}
    </Card>
  );
}
