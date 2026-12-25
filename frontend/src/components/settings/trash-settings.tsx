import { createPortal } from "react-dom";
import { ClipboardCheck, RefreshCw } from "lucide-react";
import { TrashCleanupPlan } from "@/components/settings/trash-cleanup-plan";
import { TrashDialogs } from "@/components/settings/trash-dialogs";
import { TrashItemsCard } from "@/components/settings/trash-items-card";
import { TrashRetentionForm } from "@/components/settings/trash-retention-form";
import { useTrashCleanup } from "@/components/settings/use-trash-cleanup";
import { useTrashItems } from "@/components/settings/use-trash-items";
import { useTrashOperation } from "@/components/settings/use-trash-operation";
import type { VaultPreferences } from "@/components/settings/use-vault-preferences";
import { Button } from "@/components/ui/button";
import { ErrorState } from "@/components/ui/error-state";
import { useAuth } from "@/lib/auth-context";
import { useI18n } from "@/lib/i18n";
import { uiText } from "@/lib/locale";

/**
 * Deleted entries, how long they are kept, and the reviewed cleanup of expired ones.
 *
 * It stays mounted while a Settings section is open, so a selection, a purge in
 * progress and an open confirmation outlast the visit. Its actions belong in the
 * page header, which the panel offers as `actionHost`.
 */
export function TrashSettings({
  active,
  preferences,
  actionHost,
}: {
  active: boolean;
  preferences: VaultPreferences;
  actionHost: HTMLElement | null;
}) {
  const { user } = useAuth();
  const { t } = useI18n();
  const { config, trashRetention } = preferences;
  const operation = useTrashOperation();
  const trash = useTrashItems(active, operation, config);
  const cleanup = useTrashCleanup(active, operation);

  async function refresh() {
    if (!user) return;
    await Promise.all([
      trash.read.refetch(),
      ...(user.is_superuser ? [cleanup.read.refetch()] : []),
    ]);
  }

  const actions = (
    <>
      <Button size="sm" variant="outline" onClick={refresh} disabled={trash.read.isFetching}>
        <RefreshCw className="h-4 w-4" aria-hidden />
        {t("Refresh")}
      </Button>
      {user?.is_superuser && (
        <Button
          type="button"
          variant="outline"
          size="sm"
          onClick={() => cleanup.setConfirming(true)}
          disabled={
            cleanup.held ||
            cleanup.open ||
            preferences.saving("trash-retention") ||
            trashRetention.days === null ||
            trashRetention.days < 0
          }
        >
          <ClipboardCheck className="h-4 w-4" aria-hidden />
          {cleanup.running ? uiText("Preparing") : uiText("Review expired")}
        </Button>
      )}
    </>
  );

  return (
    <>
      <TrashDialogs trash={trash} cleanup={cleanup} config={config} />
      {active && actionHost && createPortal(actions, actionHost)}
      {active && (
        <div className="space-y-6">
          {cleanup.read.isError && user?.is_superuser && (
            <div role="alert" className="flex items-center gap-2 text-sm">
              <p>{uiText("settings.gcLoadFailed")}</p>
              <Button size="sm" variant="outline" onClick={() => void cleanup.read.refetch()}>
                {uiText("Retry cleanup plan")}
              </Button>
            </div>
          )}
          {user?.is_superuser && preferences.read.isError && (
            <ErrorState
              message={t("settings.configLoadFailed")}
              retryLabel={t("Retry")}
              onRetry={() => void preferences.read.refetch()}
            />
          )}
          <TrashRetentionForm preferences={preferences} />
          <TrashCleanupPlan trash={trash} cleanup={cleanup} />
          <TrashItemsCard trash={trash} />
        </div>
      )}
    </>
  );
}
