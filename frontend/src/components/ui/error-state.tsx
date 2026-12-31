import { ErrorState as ErrorStateBase, type ErrorStateProps } from "@printstash/ui";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";

export type { ErrorStateProps } from "@printstash/ui";

/** The shared failed read, whose Retry speaks the reader's language. */
export function ErrorState({ retryLabel = uiText("Retry"), ...props }: ErrorStateProps) {
  useUiLocale();
  return <ErrorStateBase retryLabel={retryLabel} {...props} />;
}
