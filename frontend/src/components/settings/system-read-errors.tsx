import type { SystemStatus } from "@/components/settings/use-system-status";
import { ErrorState } from "@/components/ui/error-state";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";

/** Failed server checks, shown above whichever section is open. */
export function SystemReadErrors({ system }: { system: SystemStatus }) {
  useUiLocale();
  return (
    <>
      {system.healthFailed && (
        <ErrorState
          message={uiText("settings.healthLoadFailed")}
          retryLabel={uiText("Retry health check")}
          onRetry={system.retryHealth}
        />
      )}
      {system.releaseFailed && (
        <ErrorState
          message={uiText("settings.releaseLoadFailed")}
          retryLabel={uiText("Retry update check")}
          onRetry={() => void system.checkForUpdates(true)}
        />
      )}
    </>
  );
}
