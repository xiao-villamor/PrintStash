import { useAuth } from "@/lib/auth-context";
import { useI18n, type MessageKey } from "@/lib/i18n";
import type { StorageWriteState } from "@/types";
import { useWorkshopStorageWrites, useWorkshopUploadAccess } from "./reads";

const STORAGE_SETTINGS = "/settings?section=storage";

const NOTICES = {
  roots_unconfirmed: { title: "storageWrites.blockedTitle", help: "storageWrites.confirm" },
  restart_pending: { title: "storageWrites.restartTitle", help: "storageWrites.restart" },
  blocked: { title: "settings.storageWarningTitle", help: "storageWrites.check" },
} as const satisfies Record<
  Exclude<StorageWriteState, "ready">,
  { title: MessageKey; help: MessageKey }
>;

interface StorageNoticeContent {
  title: string;
  help: string;
  href: string | null;
}

/**
 * Why new files are refused and the one thing that ends it, said before the
 * first upload fails: an upgrade can leave the storage folders waiting for an
 * administrator. Only accounts that can add files hear about it, and a member
 * learns who can fix it. `blocked` does not claim that every upload fails:
 * losing one of the two folders leaves writes to the other working.
 */
export function useStorageNotice() {
  const { t } = useI18n();
  const { user } = useAuth();
  const access = useWorkshopUploadAccess();
  const read = useWorkshopStorageWrites(access.allowed);
  const state = read.isError ? undefined : read.data;
  let notice: StorageNoticeContent | null = null;
  if (access.allowed && state && state !== "ready") {
    notice = user?.is_superuser
      ? {
          title: t(NOTICES[state].title),
          help: t(NOTICES[state].help, { action: t("settings.storageEnrollAction") }),
          href: STORAGE_SETTINGS,
        }
      : {
          title: t(state === "blocked" ? NOTICES.blocked.title : "storageWrites.blockedTitle"),
          help: t("storageWrites.member"),
          href: null,
        };
  }
  return {
    notice,
    failed: access.allowed && read.isError,
    settled: access.settled && (!access.allowed || read.isError || read.isFetchedAfterMount),
    retry: () => void read.refetch(),
  };
}
