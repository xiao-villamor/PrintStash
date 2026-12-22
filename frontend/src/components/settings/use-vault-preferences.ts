import { useState } from "react";
import { useAccountGuard } from "@/components/settings/use-account-guard";
import { useRetentionDraft } from "@/components/settings/use-retention-draft";
import { useAuth } from "@/lib/auth-context";
import { parseApiError } from "@/lib/errors";
import { useVaultConfig } from "@/lib/queries";
import { useBackupPolicyDraft } from "@/lib/queries/settings-backup-policy";
import {
  useSettingsPreferenceCommand,
  type PreferenceIntent,
} from "@/lib/queries/settings-preferences";
import { getSessionVersion } from "@/lib/session-transport";
import type { SettingsSection } from "@/lib/settings-sections";
import { toast } from "@/lib/toast";
import type { VaultConfigRead } from "@/types";
import type { EditingBase } from "@/types/editing";
import type { PricingRates } from "@/types/production-costing";

export type VaultPreferences = ReturnType<typeof useVaultPreferences>;

export interface PricingDraft {
  rates: { [Rate in keyof PricingRates]: string };
  base: EditingBase;
}

const CONFIGURED: readonly SettingsSection[] = [
  "overview",
  "design",
  "previews",
  "backup",
  "trash",
  "pricing",
];

function parseTrashRetentionDays(value: string): number | null {
  if (!/^(?:-1|\d+)$/.test(value)) return null;
  const days = Number(value);
  return Number.isSafeInteger(days) ? days : null;
}
function parseBackupRetentionDays(value: string): number | null {
  if (!/^\d+$/.test(value)) return null;
  const days = Number(value);
  return days <= 365 ? days : null;
}

/**
 * Edits to the vault configuration, whichever section makes them.
 *
 * The configuration is one versioned document, so the sections share one pending
 * change: while one is being saved or waits for a review, the rest hold back, and
 * the review can be settled from any section with the draft as it stands by then.
 */
export function useVaultPreferences(section: SettingsSection) {
  const { user } = useAuth();
  const accountCurrent = useAccountGuard();
  const read = useVaultConfig({
    enabled: !!user?.is_superuser && CONFIGURED.includes(section),
    retry: false,
  });
  const denied = read.isError && [401, 403, 404].includes(parseApiError(read.error).status);
  const config = denied ? undefined : read.data;
  const command = useSettingsPreferenceCommand();
  const policy = useBackupPolicyDraft(config);
  const backupRetention = useRetentionDraft(
    config,
    config?.backup_retention_days,
    parseBackupRetentionDays,
  );
  const trashRetention = useRetentionDraft(
    config,
    config?.trash_retention_days,
    parseTrashRetentionDays,
  );
  const [pricingDraft, setPricingDraft] = useState<PricingDraft | null>(null);

  function settleDraft(intent: PreferenceIntent, receipt: VaultConfigRead) {
    if (intent.kind === "pricing") setPricingDraft(null);
    if (intent.kind === "backup-retention") backupRetention.settle(intent.draft, receipt);
    if (intent.kind === "trash-retention") trashRetention.settle(intent.draft, receipt);
  }

  function latestIntent(intent: PreferenceIntent): PreferenceIntent | null {
    if (intent.kind !== "backup-retention" && intent.kind !== "trash-retention") return intent;
    const { days, text } = intent.kind === "backup-retention" ? backupRetention : trashRetention;
    return days === null ? null : { kind: intent.kind, value: days, draft: text };
  }

  async function save(intent: PreferenceIntent, base: EditingBase, saved: () => string) {
    const session = getSessionVersion();
    try {
      const receipt = await command.run(intent, base);
      if (!accountCurrent(session)) return;
      settleDraft(intent, receipt);
      toast.success(saved());
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
    }
  }

  async function review() {
    const session = getSessionVersion();
    try {
      await command.review();
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
    }
  }

  async function retry() {
    const intent = command.intent && latestIntent(command.intent);
    if (!intent) return;
    const session = getSessionVersion();
    try {
      const receipt = await command.retry(intent);
      if (accountCurrent(session)) settleDraft(intent, receipt);
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
    }
  }

  function adopt() {
    const intent = command.intent;
    if (intent?.kind === "backup-retention") backupRetention.discard();
    if (intent?.kind === "trash-retention") trashRetention.discard();
    if (intent?.kind === "pricing") setPricingDraft(null);
    command.adopt();
  }

  const unavailable = !config || read.isError;
  return {
    read,
    config,
    denied,
    unavailable,
    blocked: command.blocked,
    locked: !user?.is_superuser || unavailable || command.blocked || policy.isPending,
    intent: command.intent,
    state: command.state,
    saving: (kind: PreferenceIntent["kind"]) =>
      command.state.phase === "saving" && command.state.intent.kind === kind,
    retryable: command.intent !== null && latestIntent(command.intent) !== null,
    save,
    review,
    retry,
    adopt,
    policy,
    backupRetention,
    trashRetention,
    pricingDraft,
    setPricingDraft,
  };
}
