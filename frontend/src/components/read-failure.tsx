import { ErrorState } from "@/components/ui/error-state";
import { useUiLocale } from "@/lib/i18n";
import { uiText, type MessageKey } from "@/lib/locale";
import { userMessage } from "@/lib/errors";

export function ReadFailure({
  title,
  error,
  onRetry,
  retrying,
}: {
  title: MessageKey;
  error: Error | null;
  onRetry: () => void;
  retrying: boolean;
}) {
  useUiLocale();
  return (
    <ErrorState
      layout="block"
      className="mx-auto my-4 w-full max-w-sm rounded-lg border border-border bg-card py-6"
      title={uiText(title)}
      message={
        error && <p className="mt-1 text-pretty text-muted-foreground">{userMessage(error)}</p>
      }
      retryLabel={uiText("Retry")}
      primaryRetry
      onRetry={onRetry}
      retrying={retrying}
    />
  );
}
