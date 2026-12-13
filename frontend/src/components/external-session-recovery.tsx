import { ErrorState } from "@/components/ui/error-state";
import type { ExternalSessionCheck } from "@/lib/auth-context";
import { useI18n } from "@/lib/i18n";

export function ExternalSessionRecovery({ check }: { check: ExternalSessionCheck }) {
  const { t } = useI18n();
  if (check.phase === "checking") {
    return <div className="min-h-screen w-full bg-background" aria-busy="true" />;
  }
  return (
    <div className="flex min-h-screen items-center justify-center bg-background">
      <ErrorState
        layout="block"
        message={t("workshop.sessionUnavailable")}
        retryLabel={t("Retry")}
        onRetry={check.retry}
      />
    </div>
  );
}
