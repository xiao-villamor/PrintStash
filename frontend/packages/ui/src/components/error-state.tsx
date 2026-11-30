import { AlertCircle, RefreshCw } from "lucide-react";
import { useId, type ReactNode } from "react";

import { cn } from "../lib/utils";
import { Button } from "./button";

export interface ErrorStateProps {
  /** What failed, in a sentence a person can act on. */
  message: ReactNode;
  title?: string;
  /** Label of the retry button; the button shows only when `onRetry` is set. */
  retryLabel?: string;
  primaryRetry?: boolean;
  onRetry?: () => void;
  retrying?: boolean;
  /** Extra actions shown before Retry, e.g. "Back to Library". */
  actions?: ReactNode;
  /** `inline` sits inside a form or panel; `block` fills an empty surface. */
  layout?: "inline" | "block";
  className?: string;
}

/**
 * The one way a failed read is shown: alert icon, message and a Retry action in
 * a fixed position. Never pair it with a toast for the same failure.
 */
export function ErrorState({
  message,
  title,
  retryLabel = "Retry",
  primaryRetry = false,
  onRetry,
  retrying,
  actions,
  layout = "inline",
  className,
}: ErrorStateProps) {
  const heading = useId();
  return (
    <div
      role="alert"
      aria-labelledby={title ? heading : undefined}
      className={cn(
        "flex items-center gap-3 text-sm",
        layout === "block"
          ? "flex-col justify-center px-6 py-12 text-center"
          : "flex-wrap rounded-md border border-border bg-muted/30 px-3 py-2",
        className,
      )}
    >
      <AlertCircle
        className={cn("shrink-0 text-destructive", layout === "block" ? "size-6" : "size-4")}
        aria-hidden
      />
      <div className="min-w-0 flex-1 text-foreground">
        {title && (
          <h2 id={heading} className="text-base font-semibold">
            {title}
          </h2>
        )}
        {message}
      </div>
      {actions}
      {onRetry && (
        <Button
          type="button"
          variant={primaryRetry ? "default" : "outline"}
          size={layout === "block" ? "default" : "sm"}
          loading={retrying}
          onClick={onRetry}
        >
          {!retrying && <RefreshCw className="size-4" aria-hidden />}
          {retryLabel}
        </Button>
      )}
    </div>
  );
}
