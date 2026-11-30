import { ErrorState } from "@/components/ui/error-state";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import { userMessage } from "@/lib/errors";

export function ReadFailure({
  title,
  error,
  description,
  onRetry,
  retrying,
}: {
  title: string;
  onRetry?: () => void;
  retrying?: boolean;
} & ({ error: Error | null; description?: never } | { description: string; error?: never })) {
  useUiLocale();
  const reason = error ? userMessage(error) : description;
  return (
    <ErrorState
      layout="block"
      className="mx-auto my-4 w-full max-w-sm rounded-lg border border-border bg-card py-6"
      title={title}
      message={reason && <p className="mt-1 text-pretty text-muted-foreground">{reason}</p>}
      retryLabel={uiText("Retry")}
      primaryRetry
      onRetry={onRetry}
      retrying={retrying}
    />
  );
}
