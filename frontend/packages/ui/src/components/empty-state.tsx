import type { LucideIcon } from "lucide-react";
import type { ReactNode } from "react";

import { cn } from "../lib/utils";

export interface EmptyStateProps {
  icon: LucideIcon;
  title: string;
  description?: ReactNode;
  action?: ReactNode;
  className?: string;
}

/**
 * What an empty list says, the same everywhere: its icon, one sentence, what the
 * place is for and the button that starts it. Leave the button out only when the
 * same one is already beside the list.
 */
export function EmptyState({ icon: Icon, title, description, action, className }: EmptyStateProps) {
  return (
    <div
      className={cn(
        "flex flex-col items-center justify-center py-16 px-6 text-center text-muted-foreground",
        className,
      )}
    >
      <Icon className="size-7" aria-hidden />
      <p className="mt-3 text-base font-semibold text-foreground">{title}</p>
      {description && <p className="mt-1 max-w-md text-sm">{description}</p>}
      {action && <div className="mt-4">{action}</div>}
    </div>
  );
}
