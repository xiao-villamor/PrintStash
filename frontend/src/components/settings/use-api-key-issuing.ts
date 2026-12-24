import { useEffect, useEffectEvent, useState } from "react";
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
import type { ApiKeyOptions, ApiKeyRead } from "@/types";

export type ApiKeyIssuing = ReturnType<typeof useApiKeyIssuing>;

const EXTENSION_KEY_NAME = "Browser extension";
const HANDOFF_POLL_MS = 3000;

type ApiKeyRequest =
  | { extension: true }
  | { extension: false; name: string; options: ApiKeyOptions };

function useExtensionHandoff({
  handoff,
  keyId,
  refetch,
  onConnected,
  onExpired,
}: {
  handoff: BrowserExtensionSetup | null;
  keyId: number | null;
  refetch: () => Promise<{ data?: ApiKeyRead[] }>;
  onConnected: () => void;
  onExpired: () => void;
}) {
  const connected = useEffectEvent(onConnected);
  const expired = useEffectEvent(onExpired);
  useEffect(() => {
    if (keyId === null) return;
    let waiting = true;
    const timer = window.setInterval(async () => {
      const { data } = await refetch();
      if (waiting && data?.some((key) => key.id === keyId && key.last_used_at)) connected();
    }, HANDOFF_POLL_MS);
    return () => {
      waiting = false;
      window.clearInterval(timer);
    };
  }, [keyId, refetch]);
  useEffect(() => {
    if (!handoff) return;
    const timer = window.setTimeout(expired, handoff.expiresAt - Date.now());
    return () => window.clearTimeout(timer);
  }, [handoff]);
}

/**
 * The account's API keys and the one secret shown after issuing a key.
 *
 * API & assistants and Browser extension both issue keys. The secret is shown once, so it has
 * a single owner that outlives both: another key waits until it is dismissed.
 */
export function useApiKeyIssuing(shown: boolean) {
  const { user } = useAuth();
  const { t } = useI18n();
  const accountCurrent = useAccountGuard();
  const [ownedReceipt, setOwnedReceipt] = useState<
    (ApiKeyReceipt & { handoff: BrowserExtensionSetup | null; extension: boolean }) | null
  >(null);
  const query = useQuery({
    ...apiKeysOptions(user?.id ?? null),
    enabled: user !== null && shown,
  });
  const { refetch } = query;
  const keyCommand = useApiKeyCommand();
  const denied = query.isError && [401, 403, 404].includes(parseApiError(query.error).status);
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
  const keys = user && !denied ? (query.data ?? []) : [];
  const handoff = receipt?.handoff ?? null;
  const handoffKeyId = handoff && receipt ? receipt.keyId : null;

  function dismissReceipt() {
    if (receipt?.handoff) discardBrowserExtensionSetup(receipt.handoff);
    setOwnedReceipt(null);
  }

  async function cancelExtension() {
    if (!user || !receipt?.extension) return;
    const id = receipt.keyId;
    const session = getSessionVersion();
    dismissReceipt();
    try {
      await keyCommand.mutateAsync({ kind: "revoke", id, userId: user.id, session });
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
    }
  }

  useExtensionHandoff({
    handoff,
    keyId: handoffKeyId,
    refetch,
    onConnected: () => {
      dismissReceipt();
      toast.success(uiText("This browser is connected. Open a Model page and save it."));
    },
    onExpired: () => {
      void cancelExtension();
      toast.info(uiText("The connection expired. Connect this browser again when you are ready."));
    },
  });

  async function issue(request: ApiKeyRequest): Promise<boolean> {
    if (!user || busy || receipt || query.isError || query.isPending) return false;
    const session = getSessionVersion();
    const username = user.username;
    const { extension } = request;
    let handoffPrepared = false;
    try {
      await keyCommand.mutateAsync({
        kind: "create",
        userId: user.id,
        session,
        name: request.extension ? EXTENSION_KEY_NAME : request.name.trim() || "Programmatic access",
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
      if (!accountCurrent(session)) return false;
      if (!handoffPrepared)
        toast.success(uiText("API key created. Copy it now; it will not be shown again."));
      return true;
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
      return false;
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
    keys,
    extensionKeys: keys.filter((key) => key.name === EXTENSION_KEY_NAME && key.last_used_at),
    busy,
    receipt,
    issue,
    revoke,
    copy,
    copySecret,
    dismissReceipt,
    cancelExtension,
  };
}
