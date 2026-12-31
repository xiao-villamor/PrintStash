import { SettingsNotice } from "@/components/settings-card";
import { buttonVariants } from "@/components/ui/button";
import { ErrorState } from "@/components/ui/error-state";
import { useI18n } from "@/lib/i18n";
import { Link } from "@/lib/link";
import { useStorageNotice } from "./use-storage-notice";

/** Blocked uploads above the widgets, for a Home arranged without the attention list. */
export function StorageNotice() {
  const { t } = useI18n();
  const { notice, failed, retry } = useStorageNotice();
  if (failed)
    return (
      <ErrorState
        message={t("storageWrites.unavailable")}
        retryLabel={t("Retry")}
        onRetry={retry}
      />
    );
  if (!notice) return null;
  return (
    <SettingsNotice
      tone="warning"
      role="status"
      title={notice.title}
      action={
        notice.href && (
          <Link href={notice.href} className={buttonVariants({ variant: "outline", size: "sm" })}>
            {t("storageWrites.open")}
          </Link>
        )
      }
    >
      <p>{notice.help}</p>
    </SettingsNotice>
  );
}
