import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { useAccountGuard } from "@/components/settings/use-account-guard";
import type { BackupCatalog } from "@/components/settings/use-backup-catalog";
import type {
  BackupMeta,
  LostCredential,
  UnownedBackupCandidate,
  UnownedRemoteBackupCandidate,
  UnownedS3BackupCandidate,
} from "@/lib/api";
import { useAuth } from "@/lib/auth-context";
import { holdSessionExpiry, onAuthChange } from "@/lib/auth-store";
import { formatNumber } from "@/lib/format";
import { useI18n } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import {
  backupSourceKey,
  unownedLocalBackupsOptions,
  unownedRemoteBackupsOptions,
  unownedS3BackupsOptions,
} from "@/lib/queries/settings-backup-catalog";
import { useBackupCommand } from "@/lib/queries/settings-backup-commands";
import { getSessionVersion } from "@/lib/session-transport";
import { toast } from "@/lib/toast";

interface RestoredWithLoss {
  lost: LostCredential[];
  endSession: () => void;
}

export type BackupArchives = ReturnType<typeof useBackupArchives>;

function useUnownedBackups(shown: boolean) {
  const { user } = useAuth();
  const enabled = !!user?.is_superuser && shown;
  const local = useQuery({ ...unownedLocalBackupsOptions(), enabled });
  const s3 = useQuery({ ...unownedS3BackupsOptions(), enabled });
  const remote = useQuery({ ...unownedRemoteBackupsOptions(), enabled });
  return {
    local: user?.is_superuser && !local.isError ? (local.data ?? []) : [],
    s3: user?.is_superuser && !s3.isError ? (s3.data ?? []) : [],
    remote: user?.is_superuser && !remote.isError ? (remote.data ?? []) : [],
    failed: local.isError || s3.isError || remote.isError,
    loading: local.isFetching || s3.isFetching || remote.isFetching,
    refetch: () => [local.refetch(), s3.refetch(), remote.refetch()],
  };
}

function useBackupAdoption(backupCommand: ReturnType<typeof useBackupCommand>) {
  const { t } = useI18n();
  const accountCurrent = useAccountGuard();
  const [adoptTarget, setAdoptTarget] = useState<UnownedBackupCandidate | null>(null);
  const [adoptS3Target, setAdoptS3Target] = useState<UnownedS3BackupCandidate | null>(null);
  const [adoptRemoteTarget, setAdoptRemoteTarget] = useState<UnownedRemoteBackupCandidate | null>(
    null,
  );
  const [adoptingBackup, setAdoptingBackup] = useState(false);
  const [adoptingS3Backup, setAdoptingS3Backup] = useState(false);
  const [adoptingRemoteBackup, setAdoptingRemoteBackup] = useState(false);
  useEffect(
    () =>
      onAuthChange(() => {
        setAdoptTarget(null);
        setAdoptS3Target(null);
        setAdoptRemoteTarget(null);
      }),
    [],
  );

  async function confirmAdoptBackup() {
    if (!adoptTarget) return;
    const target = adoptTarget;
    const session = getSessionVersion();
    setAdoptingBackup(true);
    try {
      await backupCommand.run({ kind: "adopt-local", session, target });
      if (!accountCurrent(session)) return;
      toast.success(t("settings.backupLegacyAdopted", { filename: target.filename }));
      setAdoptTarget(null);
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
    } finally {
      if (accountCurrent(session)) setAdoptingBackup(false);
    }
  }

  async function confirmAdoptS3Backup() {
    if (!adoptS3Target) return;
    const target = adoptS3Target;
    const session = getSessionVersion();
    setAdoptingS3Backup(true);
    try {
      await backupCommand.run({ kind: "adopt-s3", session, target });
      if (!accountCurrent(session)) return;
      toast.success(t("settings.backupLegacyAdopted", { filename: target.key }));
      setAdoptS3Target(null);
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
    } finally {
      if (accountCurrent(session)) setAdoptingS3Backup(false);
    }
  }

  async function confirmAdoptRemoteBackup() {
    if (!adoptRemoteTarget) return;
    const target = adoptRemoteTarget;
    const session = getSessionVersion();
    setAdoptingRemoteBackup(true);
    try {
      await backupCommand.run({ kind: "adopt-remote", session, target });
      if (!accountCurrent(session)) return;
      toast.success(t("settings.backupLegacyAdopted", { filename: target.key }));
      setAdoptRemoteTarget(null);
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
    } finally {
      if (accountCurrent(session)) setAdoptingRemoteBackup(false);
    }
  }

  return {
    local: {
      target: adoptTarget,
      ask: setAdoptTarget,
      busy: adoptingBackup,
      confirm: confirmAdoptBackup,
    },
    s3: {
      target: adoptS3Target,
      ask: setAdoptS3Target,
      busy: adoptingS3Backup,
      confirm: confirmAdoptS3Backup,
    },
    remote: {
      target: adoptRemoteTarget,
      ask: setAdoptRemoteTarget,
      busy: adoptingRemoteBackup,
      confirm: confirmAdoptRemoteBackup,
    },
  };
}

function useBackupRestore(backupCommand: ReturnType<typeof useBackupCommand>) {
  const accountCurrent = useAccountGuard();
  const [restoreTarget, setRestoreTarget] = useState<BackupMeta | null>(null);
  const [restoringBackup, setRestoringBackup] = useState(false);
  const [restoredWithLoss, setRestoredWithLoss] = useState<RestoredWithLoss | null>(null);
  useEffect(() => onAuthChange(() => setRestoreTarget(null)), []);
  useEffect(() => restoredWithLoss?.endSession, [restoredWithLoss]);

  function continueAfterLoss() {
    restoredWithLoss?.endSession();
    setRestoredWithLoss(null);
    window.location.reload();
  }

  async function confirmRestoreBackup() {
    if (!restoreTarget) return;
    const session = getSessionVersion();
    const endSession = holdSessionExpiry();
    setRestoringBackup(true);
    try {
      const receipt = await backupCommand.run({ kind: "restore", session, target: restoreTarget });
      if (!accountCurrent(session)) {
        endSession();
        return;
      }
      if (receipt.kind !== "restored") throw new Error("Expected a restored backup receipt");
      toast.success(
        uiText("settings.backupRestoredFiles", { count: receipt.result.restored_files }),
      );
      setRestoreTarget(null);
      const lost = receipt.result.lost_credentials;
      if (lost.length > 0) {
        setRestoredWithLoss({ lost, endSession });
        return;
      }
      window.setTimeout(() => {
        endSession();
        if (accountCurrent(session)) window.location.reload();
      }, 800);
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
      endSession();
    } finally {
      if (accountCurrent(session)) setRestoringBackup(false);
    }
  }

  return {
    target: restoreTarget,
    ask: setRestoreTarget,
    busy: restoringBackup,
    confirm: confirmRestoreBackup,
    lost: restoredWithLoss?.lost ?? [],
    acknowledge: continueAfterLoss,
  };
}

/** Creating, uploading, downloading, restoring and deleting backups, and which is under way. */
export function useBackupArchives(shown: boolean, catalog: BackupCatalog) {
  const { t } = useI18n();
  const accountCurrent = useAccountGuard();
  const backupCommand = useBackupCommand();
  const unowned = useUnownedBackups(shown);
  const adoption = useBackupAdoption(backupCommand);
  const restore = useBackupRestore(backupCommand);
  const [backingUp, setBackingUp] = useState(false);
  const [deleteBackupTarget, setDeleteBackupTarget] = useState<BackupMeta | null>(null);
  const [uploadingBackup, setUploadingBackup] = useState(false);
  const [deletingBackup, setDeletingBackup] = useState<string | null>(null);

  const [downloadingBackup, setDownloadingBackup] = useState<string | null>(null);
  useEffect(
    () =>
      onAuthChange(() => {
        setDeleteBackupTarget(null);
      }),
    [],
  );

  async function handleBackupNow() {
    const session = getSessionVersion();
    setBackingUp(true);
    try {
      const receipt = await backupCommand.run({ kind: "create", session });
      if (!accountCurrent(session)) return;
      if (receipt.kind !== "saved") throw new Error("Expected a created backup receipt");
      const meta = receipt.backup;
      const mb = formatNumber(meta.size_bytes / 1024 / 1024, {
        maximumFractionDigits: 1,
        minimumFractionDigits: 1,
      });
      if (meta.outcome === "partial") toast.warning(t("settings.backupPartialNotice"));
      else
        toast.success(uiText("settings.backupCreatedFiles", { count: meta.file_count, size: mb }));
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
    } finally {
      if (accountCurrent(session)) setBackingUp(false);
    }
  }

  async function handleBackupUpload(file: File) {
    const session = getSessionVersion();
    setUploadingBackup(true);
    try {
      const receipt = await backupCommand.run({ kind: "upload", session, file });
      if (!accountCurrent(session)) return;
      if (receipt.kind !== "saved") throw new Error("Expected an uploaded backup receipt");
      toast.success(uiText("settings.backupUploadedFiles", { count: receipt.backup.file_count }));
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
    } finally {
      if (accountCurrent(session)) setUploadingBackup(false);
    }
  }

  async function handleDownloadBackup(backup: BackupMeta) {
    const session = getSessionVersion();
    setDownloadingBackup(backupSourceKey(backup));
    try {
      await backupCommand.run({ kind: "download", session, target: backup });
      if (accountCurrent(session)) toast.success(uiText("Backup download started."));
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
    } finally {
      if (accountCurrent(session)) setDownloadingBackup(null);
    }
  }

  async function confirmDeleteBackup() {
    if (!deleteBackupTarget) return;
    const session = getSessionVersion();
    setDeletingBackup(backupSourceKey(deleteBackupTarget));
    try {
      await backupCommand.run({ kind: "delete", session, target: deleteBackupTarget });
      if (!accountCurrent(session)) return;
      setDeleteBackupTarget(null);
      toast.success(t("settings.backupDeleteSuccess"));
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
    } finally {
      if (accountCurrent(session)) setDeletingBackup(null);
    }
  }

  return {
    catalog,
    unowned,
    adoption,
    loading: catalog.read.isFetching || unowned.loading,
    creating: backingUp,
    create: handleBackupNow,
    uploading: uploadingBackup,
    upload: handleBackupUpload,
    downloading: downloadingBackup,
    download: handleDownloadBackup,
    restore,
    deletion: {
      target: deleteBackupTarget,
      ask: setDeleteBackupTarget,
      source: deletingBackup,
      confirm: confirmDeleteBackup,
    },
  };
}
