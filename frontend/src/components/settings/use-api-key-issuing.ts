import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { useAccountGuard } from "@/components/settings/use-account-guard";
import { useAuth } from "@/lib/auth-context";
import { onAuthChange } from "@/lib/auth-store";
import {
  discardBrowserExtensionSetup,
  prepareBrowserExtensionSetup,
  type BrowserExtensionSetup,
} from "@/lib/browser-extension-setup";
import { copyText } from "@/lib/clipboard";
import { parseApiError } from "@/lib/errors";
import { useI18n } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import {
  apiKeysOptions,
  useApiKeyCommand,
  type ApiKeyReceipt,
} from "@/lib/queries/settings-account";
import { getSessionVersion } from "@/lib/session-transport";
import { toast } from "@/lib/toast";
import type { ApiKeyOptions } from "@/types";

export type ApiKeyIssuing = ReturnType<typeof useApiKeyIssuing>;

type ApiKeyRequest =
  | { extension: true }
  | { extension: false; name: string; options: ApiKeyOptions };

/**
 * The account's API keys and the one secret shown after issuing a key.
 *
 * Users & Access and Imports both issue keys. The secret is shown once, so it has
 * a single owner that outlives both: another key waits until it is dismissed.
 */
export function useApiKeyIssuing(shown: boolean) {
  const { user } = useAuth();
  const { t } = useI18n();
  const accountCurrent = useAccountGuard();
  const query = useQuery({
    ...apiKeysOptions(user?.id ?? null),
    enabled: user !== null && shown,
  });
  const keyCommand = useApiKeyCommand();
  const denied = query.isError && [401, 403, 404].includes(parseApiError(query.error).status);
  const [ownedReceipt, setOwnedReceipt] = useState<
    (ApiKeyReceipt & { handoff: BrowserExtensionSetup | null; extension: boolean }) | null
  >(null);
  useEffect(() => onAuthChange(() => setOwnedReceipt(null)), []);
  const receipt =
    user &&
    !denied &&
    ownedReceipt?.userId === user.id &&
    ownedReceipt.session === getSessionVersion()
      ? ownedReceipt
      : null;
  const secret = receipt?.secret ?? null;
  const busy = keyCommand.isPending;

  function dismissReceipt() {
    if (receipt?.handoff) discardBrowserExtensionSetup(receipt.handoff);
    setOwnedReceipt(null);
  }

  async function issue(request: ApiKeyRequest) {
    if (!user || busy || receipt || query.isError || query.isPending) return;
    const session = getSessionVersion();
    const username = user.username;
    const { extension } = request;
    let handoffPrepared = false;
    try {
      await keyCommand.mutateAsync({
        kind: "create",
        userId: user.id,
        session,
        name: request.extension
          ? "Browser extension"
          : request.name.trim() || "Programmatic access",
        options: request.extension ? {} : request.options,
        receiveReceipt: (result) => {
          if (!accountCurrent(session)) return;
          setOwnedReceipt({ ...result, handoff: null, extension });
          if (extension) {
            try {
              const handoff = prepareBrowserExtensionSetup(
                window.location.origin,
                username,
                result.secret,
              );
              handoffPrepared = true;
              setOwnedReceipt({ ...result, handoff, extension });
            } catch {
              toast.error(t("settings.accountHandoffFailed"));
            }
          }
        },
      });
      if (!accountCurrent(session)) return;
      toast.success(
        handoffPrepared
          ? uiText("Extension setup prepared. Open the browser extension on this tab.")
          : uiText("API key created. Copy it now; it will not be shown again."),
      );
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
    }
  }

  async function revoke(id: number) {
    if (!user || busy || query.isError || query.isPending) return;
    const session = getSessionVersion();
    try {
      await keyCommand.mutateAsync({ kind: "revoke", id, userId: user.id, session });
      if (!accountCurrent(session)) return;
      if (receipt?.keyId === id) dismissReceipt();
      toast.success(uiText("API key revoked."));
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
    }
  }

  async function copy(text: string, copied: () => string) {
    const session = getSessionVersion();
    try {
      await copyText(text);
      if (accountCurrent(session)) toast.success(copied());
    } catch {
      if (accountCurrent(session))
        toast.error(uiText("Copy failed. Select the text and copy it manually."));
    }
  }

  async function copySecret() {
    if (secret) await copy(secret, () => uiText("API key copied."));
  }

  return {
    query,
    keys: user && !denied ? (query.data ?? []) : [],
    busy,
    receipt,
    issue,
    revoke,
    copy,
    copySecret,
    dismissReceipt,
  };
}
