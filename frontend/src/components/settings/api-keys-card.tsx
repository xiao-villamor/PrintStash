import { Copy } from "lucide-react";
import { formatDateTime, selectedOption } from "@/components/settings/settings-format";
import { useAccountGuard } from "@/components/settings/use-account-guard";
import type { ApiKeyIssuing } from "@/components/settings/use-api-key-issuing";
import { SettingsCard } from "@/components/settings-card";
import {
  SETTINGS_BUTTON as BTN_SECONDARY,
  SETTINGS_BUTTON_DANGER as BTN_DANGER,
  SETTINGS_FIELD as INPUT,
} from "@/components/settings-controls";
import { Button, buttonVariants } from "@/components/ui/button";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { useAuth } from "@/lib/auth-context";
import { copyText } from "@/lib/clipboard";
import { useI18n, useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import { getSessionVersion } from "@/lib/session-transport";
import { toast } from "@/lib/toast";
import { cn } from "@/lib/utils";
import type { ApiKeyAccess, ApiKeyOptions } from "@/types";

const API_KEY_ACCESS = [
  "account",
  "library_read",
  "library_upload",
  "library_edit",
  "library_write",
] as const satisfies readonly ApiKeyAccess[];

function apiKeyAccessLabel(access: ApiKeyAccess): string {
  switch (access) {
    case "account":
      return uiText("Full account");
    case "library_read":
      return uiText("Read library");
    case "library_upload":
      return uiText("Read and upload");
    case "library_edit":
      return uiText("Read and edit");
    case "library_write":
      return uiText("Read, upload and edit");
  }
}

function shellQuote(value: string): string {
  return `'${value.replace(/'/g, "'\\''")}'`;
}

/** A key being prepared; the expiry is the local time the field holds. */
export interface KeyDraft {
  name: string;
  access: ApiKeyAccess;
  expiry: string;
}

function KeyForm({
  apiKeys,
  draft,
  onEdit,
}: {
  apiKeys: ApiKeyIssuing;
  draft: KeyDraft;
  onEdit: (draft: KeyDraft) => void;
}) {
  useUiLocale();
  const { query } = apiKeys;

  function generate() {
    const options: ApiKeyOptions = {};
    if (draft.access !== "account") options.access = draft.access;
    if (draft.expiry) options.expires_at = new Date(draft.expiry).toISOString();
    return apiKeys.issue({ extension: false, name: draft.name, options });
  }

  return (
    <div className="grid gap-2 @min-[40rem]:grid-cols-[repeat(3,minmax(0,1fr))_auto] @min-[40rem]:items-end">
      <FormField htmlFor="api-key-name" label={uiText("Key name")}>
        <Input
          id="api-key-name"
          value={draft.name}
          onChange={(event) => onEdit({ ...draft, name: event.target.value })}
          className="max-w-none"
          maxLength={128}
        />
      </FormField>
      <FormField htmlFor="api-key-access" label={uiText("Permissions")}>
        <select
          id="api-key-access"
          className={cn(INPUT, "max-w-none")}
          value={draft.access}
          onChange={(event) =>
            onEdit({ ...draft, access: selectedOption(API_KEY_ACCESS, event.target.value) })
          }
        >
          {API_KEY_ACCESS.map((access) => (
            <option key={access} value={access}>
              {apiKeyAccessLabel(access)}
            </option>
          ))}
        </select>
      </FormField>
      <FormField htmlFor="api-key-expiry" label={uiText("Expires at (optional)")}>
        <Input
          id="api-key-expiry"
          type="datetime-local"
          value={draft.expiry}
          onChange={(event) => onEdit({ ...draft, expiry: event.target.value })}
          className="max-w-none"
        />
      </FormField>
      <Button
        type="button"
        onClick={generate}
        disabled={apiKeys.busy || apiKeys.receipt !== null || query.isError || query.isPending}
      >
        {uiText("Generate")}
      </Button>
    </div>
  );
}

function IssuedKey({ apiKeys }: { apiKeys: ApiKeyIssuing }) {
  const { user } = useAuth();
  const { t } = useI18n();
  const accountCurrent = useAccountGuard();
  const { keys, receipt } = apiKeys;

  async function copyOrcaCommand() {
    if (!receipt || !user) return;
    const baseUrl = window.location.origin;
    const command = [
      "/usr/bin/python3",
      "/path/to/printstash_orca_push.py",
      "--url",
      shellQuote(baseUrl),
      "--username",
      shellQuote(user.username),
      "--api-key",
      shellQuote(receipt.secret),
    ].join(" ");
    const session = getSessionVersion();
    try {
      await copyText(command);
      if (accountCurrent(session)) toast.success(uiText("OrcaSlicer command copied."));
    } catch {
      if (accountCurrent(session))
        toast.error(uiText("Copy failed. Select the text and copy it manually."));
    }
  }

  if (!receipt || receipt.extension) return null;
  return (
    <div className="border border-primary/40 bg-primary/10 rounded p-3 space-y-2">
      <p className="text-xs text-muted-foreground">
        {uiText("Copy this key now. It will only be shown once.")}
      </p>
      <Button size="sm" variant="ghost" onClick={apiKeys.dismissReceipt}>
        {t("settings.accountDismissSecret")}
      </Button>
      <div className="flex items-center gap-2">
        <code className="flex-1 min-w-0 overflow-x-auto whitespace-nowrap rounded bg-muted px-3 py-2 text-xs text-foreground">
          {receipt.secret}
        </code>
        <button
          type="button"
          onClick={apiKeys.copySecret}
          className={buttonVariants({ variant: "outline", size: "icon-sm" })}
          title={uiText("Copy API key")}
        >
          <Copy className="h-4 w-4" />
        </button>
        {keys.find((key) => key.id === receipt.keyId)?.access === "account" && (
          <button
            type="button"
            onClick={copyOrcaCommand}
            className={BTN_SECONDARY}
            title={uiText("Copy OrcaSlicer post-processing command")}
          >
            <Copy className="h-3.5 w-3.5" />
            {uiText("Orca command")}
          </button>
        )}
      </div>
    </div>
  );
}

function KeyList({
  apiKeys,
  onRevoke,
}: {
  apiKeys: ApiKeyIssuing;
  onRevoke: (id: number) => void;
}) {
  const { t } = useI18n();
  const { query, keys, busy } = apiKeys;
  return (
    <div>
      {query.isError && (
        <div role="alert" className="flex items-center gap-2 text-sm">
          <p>{t("settings.accountKeysFailed")}</p>
          <Button size="sm" variant="outline" onClick={() => void query.refetch()}>
            {t("Retry")}
          </Button>
        </div>
      )}
      {keys.length > 0 && (
        <div
          aria-hidden
          className="grid grid-cols-[minmax(0,1fr)_11rem_7rem_6rem] gap-3 pb-2 text-sm text-muted-foreground"
        >
          <span>{uiText("Name")}</span>
          <span>{uiText("Token")}</span>
          <span>{uiText("Last used")}</span>
          <span />
        </div>
      )}
      {query.isPending ? (
        <p role="status">{t("Loading…")}</p>
      ) : query.isError && keys.length === 0 ? null : keys.length === 0 ? (
        <p className="text-sm text-muted-foreground">{uiText("No active API keys.")}</p>
      ) : (
        keys.map((key) => (
          <div
            key={key.id}
            role="group"
            aria-label={`${uiText("API key")}: ${key.name}`}
            className="grid grid-cols-[minmax(0,1fr)_11rem_7rem_6rem] items-center gap-3 border-t border-border py-2.5"
          >
            <div className="min-w-0">
              <p className="truncate text-sm font-medium text-foreground">{key.name}</p>
              <p className="text-sm text-muted-foreground">
                {apiKeyAccessLabel(key.access)}
                {key.expires_at &&
                  ` · ${uiText("Expires {value1}", { value1: formatDateTime(key.expires_at) })}`}
              </p>
            </div>
            <p className="font-mono text-sm text-muted-foreground">{key.prefix}…</p>
            <p className="text-sm text-muted-foreground">
              {key.last_used_at ? uiText("Used") : uiText("Never used")}
            </p>
            <button
              type="button"
              onClick={() => onRevoke(key.id)}
              disabled={busy || query.isError || query.isPending}
              className={cn(BTN_DANGER, "justify-self-end")}
              aria-label={uiText("Revoke API key")}
            >
              {uiText("settings.pairedBrowsers.revokeAction")}
            </button>
          </div>
        ))
      )}
    </div>
  );
}

export function ApiKeysCard({
  apiKeys,
  draft,
  onEdit,
  onRevoke,
}: {
  apiKeys: ApiKeyIssuing;
  draft: KeyDraft;
  onEdit: (draft: KeyDraft) => void;
  onRevoke: (id: number) => void;
}) {
  useUiLocale();
  const { user } = useAuth();
  return (
    <SettingsCard
      title={uiText("API keys")}
      description={uiText("Create and revoke credentials for scripts and integrations.")}
    >
      <div className="space-y-4 py-4">
        {!user ? (
          <p className="text-sm text-muted-foreground">{uiText("Sign in to create API keys.")}</p>
        ) : (
          <>
            <KeyForm apiKeys={apiKeys} draft={draft} onEdit={onEdit} />
            <IssuedKey apiKeys={apiKeys} />
            <KeyList apiKeys={apiKeys} onRevoke={onRevoke} />
            <div className="border-t border-border pt-3">
              <p className="text-sm text-muted-foreground leading-relaxed">
                {uiText("Use your username with this API key on")}{" "}
                <code className="font-mono">/api/v1/auth/login</code>
                {uiText(
                  ". The hook exchanges it for a JWT Bearer token, then uploads with the normal",
                )}{" "}
                <code className="font-mono">{uiText("Authorization")}</code>
                {uiText(" header.")}
              </p>
            </div>
          </>
        )}
      </div>
    </SettingsCard>
  );
}
