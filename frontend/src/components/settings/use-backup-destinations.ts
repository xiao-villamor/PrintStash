import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { useAccountGuard } from "@/components/settings/use-account-guard";
import type { VaultPreferences } from "@/components/settings/use-vault-preferences";
import { captureEditingBase } from "@/lib/api/editing";
import { useAuth } from "@/lib/auth-context";
import { onAuthChange } from "@/lib/auth-store";
import { useI18n } from "@/lib/i18n";
import {
  storageConnectionsOptions,
  useStorageConnectionCommand,
} from "@/lib/queries/settings-storage";
import { getSessionVersion } from "@/lib/session-transport";
import { toast } from "@/lib/toast";
import type { StorageConnection } from "@/types";
import type { EditingBase } from "@/types/editing";

export type BackupDestinations = ReturnType<typeof useBackupDestinations>;

function useConnectionDrafts(shown: boolean) {
  const { user } = useAuth();
  const backupConnectionRead = useQuery({
    ...storageConnectionsOptions(),
    enabled: !!user?.is_superuser && shown,
  });
  const [backupConnectionDrafts, setBackupConnectionDrafts] = useState<
    Record<
      number,
      {
        base: EditingBase;
        changes: Partial<
          Pick<StorageConnection, "manual_backup_enabled" | "automatic_backup_enabled">
        >;
      }
    >
  >({});
  const backupConnections = !backupConnectionRead.isError
    ? (backupConnectionRead.data ?? [])
        .filter((connection) => connection.purpose === "backup" || connection.purpose === "both")
        .map((connection) => ({ ...connection, ...backupConnectionDrafts[connection.id]?.changes }))
    : [];
  useEffect(() => onAuthChange(() => setBackupConnectionDrafts({})), []);

  const changed = (backupConnectionRead.data ?? []).some((connection) => {
    const changes = backupConnectionDrafts[connection.id]?.changes;
    return (
      changes !== undefined &&
      ((changes.manual_backup_enabled ?? connection.manual_backup_enabled) !==
        connection.manual_backup_enabled ||
        (changes.automatic_backup_enabled ?? connection.automatic_backup_enabled) !==
          connection.automatic_backup_enabled)
    );
  });

  function dropDraft(id: number, sent?: (typeof backupConnectionDrafts)[number]) {
    setBackupConnectionDrafts((current) => {
      if (sent && current[id] !== sent) return current;
      const next = { ...current };
      delete next[id];
      return next;
    });
  }
  return {
    backupConnectionRead,
    backupConnections,
    backupConnectionDrafts,
    changed,
    editDrafts: setBackupConnectionDrafts,
    dropDraft,
  };
}

function missingDestination(
  policy: ReturnType<VaultPreferences["policy"]["candidate"]>,
  connections: StorageConnection[],
) {
  const receives = (field: "manual_backup_enabled" | "automatic_backup_enabled") =>
    connections.some((connection) => connection.enabled && connection[field]);
  if (!policy.manual_local_backup_enabled && !receives("manual_backup_enabled"))
    return "settings.backupManualDestinationRequired";
  if (
    policy.automatic_backups_enabled &&
    !policy.automatic_local_backup_enabled &&
    !receives("automatic_backup_enabled")
  )
    return "settings.backupAutomaticDestinationRequired";
  return null;
}

type SettledStep = (step: (stillCurrent: () => boolean) => Promise<void>) => void;

function useSettledStep(): SettledStep {
  const accountCurrent = useAccountGuard();
  return (step) => {
    const session = getSessionVersion();
    void step(() => accountCurrent(session)).catch((error) => {
      if (accountCurrent(session)) toast.error(error);
    });
  };
}

function connectionReview(
  command: ReturnType<typeof useStorageConnectionCommand>,
  dropDraft: (id: number) => void,
  settle: SettledStep,
) {
  return {
    state: command.review,
    busy: command.isPending,
    review: () =>
      settle(async () => {
        await command.reviewLatest();
      }),
    adopt: () =>
      settle(async (stillCurrent) => {
        const row = await command.adopt();
        if (stillCurrent()) dropDraft(row.id);
      }),
    save: () =>
      settle(async (stillCurrent) => {
        const receipt = await command.saveRevised();
        if (stillCurrent() && receipt.kind === "saved") dropDraft(receipt.connection.id);
      }),
  };
}

/**
 * Where manual and automatic backups go. The schedule lives in the vault
 * configuration and each remote destination in its storage connection, so one save
 * writes both. They are separate transactions: a later failure cannot undo a part the
 * server acknowledged, so each part is published before the next one is sent, and the
 * drafts of whatever was not acknowledged are kept.
 */
export function useBackupDestinations(
  shown: boolean,
  { config, unavailable, policy: backupPolicy }: VaultPreferences,
  sourcesLoading: boolean,
) {
  const { user } = useAuth();
  const { t } = useI18n();
  const accountCurrent = useAccountGuard();
  const backupConnectionCommand = useStorageConnectionCommand();
  const {
    backupConnectionRead,
    backupConnections,
    backupConnectionDrafts,
    changed,
    editDrafts,
    dropDraft,
  } = useConnectionDrafts(shown);
  const settle = useSettledStep();
  const [backupPolicyBusy, setBackupPolicyBusy] = useState(false);

  function setBackupConnectionSelection(
    connectionId: number,
    field: "manual_backup_enabled" | "automatic_backup_enabled",
    value: boolean,
  ) {
    if (backupConnectionCommand.blocked) return;
    const connection = backupConnectionRead.data?.find((row) => row.id === connectionId);
    if (!connection) return;
    backupPolicy.begin();
    editDrafts((current) => ({
      ...current,
      [connectionId]: {
        base: current[connectionId]?.base ?? captureEditingBase(connection),
        changes: { ...current[connectionId]?.changes, [field]: value },
      },
    }));
  }

  async function saveBackupPolicy(revised = false) {
    if (
      !user?.is_superuser ||
      unavailable ||
      backupConnectionRead.isError ||
      !backupConnectionRead.data ||
      backupPolicy.isPending ||
      backupConnectionCommand.isPending ||
      backupConnectionCommand.blocked ||
      (!revised && backupPolicy.blocked) ||
      backupPolicyBusy
    )
      return;
    const policy = backupPolicy.candidate(revised);
    const missing = missingDestination(policy, backupConnections);
    if (missing) {
      toast.error(t(missing));
      return;
    }
    const session = getSessionVersion();
    const sent = backupConnectionDrafts;
    setBackupPolicyBusy(true);
    try {
      await backupPolicy.save(revised);
      if (!accountCurrent(session)) return;
      for (const connection of backupConnections) {
        const changes = sent[connection.id];
        if (!changes) continue;
        await backupConnectionCommand.mutateAsync({
          kind: "update",
          session,
          id: connection.id,
          base: changes.base,
          payload: changes.changes,
        });
        if (!accountCurrent(session)) return;
        dropDraft(connection.id, changes);
      }
      toast.success(t("settings.backupPolicySaved"));
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
    } finally {
      if (accountCurrent(session)) setBackupPolicyBusy(false);
    }
  }

  function discard() {
    backupPolicy.discard();
    editDrafts({});
  }

  const disabled =
    !user?.is_superuser ||
    backupPolicyBusy ||
    backupConnectionCommand.blocked ||
    sourcesLoading ||
    unavailable ||
    backupConnectionRead.isError ||
    !backupConnectionRead.data;
  return {
    config,
    unavailable,
    unsaved: {
      schedule: backupPolicy.changed.schedule,
      destinations: backupPolicy.changed.destinations || changed,
    },
    reviewing: backupPolicy.blocked || backupConnectionCommand.review.phase !== "idle",
    saveDisabled:
      disabled ||
      backupPolicy.blocked ||
      backupPolicy.retention.invalid ||
      !backupPolicy.values?.automatic_backup_time_utc,
    discard,
    policy: backupPolicy,
    failed: backupConnectionRead.isError,
    connections: backupConnections,
    select: setBackupConnectionSelection,
    save: saveBackupPolicy,
    saving: backupPolicyBusy,
    connectionReview: connectionReview(backupConnectionCommand, dropDraft, settle),
    reviewPolicy: () =>
      settle(async () => {
        await backupPolicy.reviewLatest();
      }),
    retryDisabled:
      backupPolicyBusy ||
      backupConnectionCommand.blocked ||
      backupConnectionRead.isError ||
      !backupConnectionRead.data,
    timeDisabled:
      !user?.is_superuser ||
      backupPolicyBusy ||
      backupConnectionCommand.blocked ||
      unavailable ||
      sourcesLoading,
    disabled,
    refetch: backupConnectionRead.refetch,
  };
}
