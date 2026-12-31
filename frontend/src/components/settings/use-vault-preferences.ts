import { useAccountGuard } from "@/components/settings/use-account-guard";
import { useAuth } from "@/lib/auth-context";
import { parseApiError } from "@/lib/errors";
import { useVaultConfig } from "@/lib/queries";
import { useBackupPolicyDraft } from "@/lib/queries/settings-backup-policy";
import {
  useSettingsPreferenceCommand,
  type PreferenceIntent,
} from "@/lib/queries/settings-preferences";
import { getSessionVersion } from "@/lib/session-transport";
import { toast } from "@/lib/toast";
import type { EditingBase } from "@/types/editing";

export type VaultPreferences = ReturnType<typeof useVaultPreferences>;

/**
 * Edits to the vault configuration, whichever page makes them.
 *
 * The configuration is one versioned document, so the sections share one pending
 * change: while one is being saved or waits for a review, the rest hold back, and
 * the review can be settled from any section.
 */
export function useVaultPreferences(shown: boolean) {
  const { user } = useAuth();
  const accountCurrent = useAccountGuard();
  const read = useVaultConfig({
    enabled: !!user?.is_superuser && shown,
    retry: false,
  });
  const denied = read.isError && [401, 403, 404].includes(parseApiError(read.error).status);
  const config = denied ? undefined : read.data;
  const command = useSettingsPreferenceCommand();
  const policy = useBackupPolicyDraft(config);

  async function save(intent: PreferenceIntent, base: EditingBase, saved: () => string) {
    const session = getSessionVersion();
    try {
      await command.run(intent, base);
      if (!accountCurrent(session)) return;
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
    if (!command.intent) return;
    const session = getSessionVersion();
    try {
      await command.retry(command.intent);
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
    }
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
    save,
    review,
    retry,
    adopt: command.adopt,
    policy,
  };
}
