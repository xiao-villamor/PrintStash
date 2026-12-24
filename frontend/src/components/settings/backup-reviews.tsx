import type { BackupDestinations } from "@/components/settings/use-backup-destinations";
import type { VaultPreferences } from "@/components/settings/use-vault-preferences";
import { StorageConnectionReview } from "@/components/storage-connection-review";
import { Button } from "@/components/ui/button";
import { useI18n } from "@/lib/i18n";
import { uiText } from "@/lib/locale";

/** What a save of the backup schedule left to decide, for the schedule and its destinations. */
export function BackupReviews({
  destinations,
  configRead,
}: {
  destinations: BackupDestinations;
  configRead: VaultPreferences["read"];
}) {
  const { t } = useI18n();
  const { policy: backupPolicy, connectionReview } = destinations;
  return (
    <>
      <StorageConnectionReview
        review={connectionReview.state}
        busy={connectionReview.busy}
        onReview={connectionReview.review}
        onAdopt={connectionReview.adopt}
        onSave={connectionReview.save}
      />
      {backupPolicy.review.phase !== "idle" && (
        <div role="alert" className="space-y-3 rounded border border-border p-4">
          <p>
            {uiText(
              backupPolicy.review.problem === "conflict"
                ? "library.editConflict"
                : "library.saveUnconfirmed",
            )}
          </p>
          <Button
            size="sm"
            variant="outline"
            disabled={backupPolicy.review.phase === "loading" || destinations.saving}
            onClick={destinations.reviewPolicy}
          >
            {uiText("library.reviewLatest")}
          </Button>
          {backupPolicy.review.phase === "ready" && !configRead.isError && (
            <section aria-label={uiText("library.latestVersion")} className="space-y-3">
              <dl className="grid grid-cols-2 gap-2 text-sm">
                <dt>{t("settings.backupAutomaticEnable")}</dt>
                <dd>
                  {uiText(
                    backupPolicy.review.snapshot.automatic_backups_enabled ? "Enabled" : "Disabled",
                  )}
                </dd>
                <dt>{t("settings.backupAutomaticTime")}</dt>
                <dd>
                  {uiText("{value1} UTC", {
                    value1: backupPolicy.review.snapshot.automatic_backup_time_utc,
                  })}
                </dd>
                <dt>{uiText("Keep local backups for")}</dt>
                <dd>
                  {t("access.days", { count: backupPolicy.review.snapshot.backup_retention_days })}
                </dd>
                <dt>{t("settings.backupLocalManual")}</dt>
                <dd>
                  {uiText(
                    backupPolicy.review.snapshot.manual_local_backup_enabled
                      ? "Enabled"
                      : "Disabled",
                  )}
                </dd>
                <dt>{t("settings.backupLocalAutomatic")}</dt>
                <dd>
                  {uiText(
                    backupPolicy.review.snapshot.automatic_local_backup_enabled
                      ? "Enabled"
                      : "Disabled",
                  )}
                </dd>
              </dl>
              <Button
                size="sm"
                variant="outline"
                disabled={destinations.saving}
                onClick={backupPolicy.adopt}
              >
                {uiText("library.useLatest")}
              </Button>
              <Button
                size="sm"
                variant="outline"
                disabled={destinations.retryDisabled}
                onClick={() => void destinations.save(true)}
              >
                {uiText("library.retryDraft")}
              </Button>
            </section>
          )}
        </div>
      )}
    </>
  );
}
