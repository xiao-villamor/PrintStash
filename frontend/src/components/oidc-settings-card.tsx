"use client";

import { LogIn } from "lucide-react";
import { useId } from "react";
import { OidcProviderCard } from "@/components/settings/oidc-provider-card";
import { OidcReview } from "@/components/settings/oidc-review";
import { PreferenceInput } from "@/components/settings/preference-input";
import { SettingsSaveBar } from "@/components/settings/settings-save-bar";
import { useOidcEditor, type OidcEditor } from "@/components/settings/use-oidc-editor";
import { SettingsCard, SettingsSwitch } from "@/components/settings-card";
import { Button } from "@/components/ui/button";
import { Localized } from "@/components/ui/localized";
import { useAuth } from "@/lib/auth-context";
import { parseApiError } from "@/lib/errors";
import { useI18n } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import { useVaultConfig } from "@/lib/queries";
import type { VaultConfigRead } from "@/types";

function SignInSwitchCard({ editor }: { editor: OidcEditor }) {
  const hint = useId();
  const { draft, ready } = editor;
  return (
    <SettingsCard hideHeader title={uiText("Single sign-on")}>
      <div className="settings-preference-row">
        <span>
          {uiText("Let people sign in with your provider")}
          <span id={hint} className="settings-row-hint">
            {ready || draft.oidc_enabled
              ? uiText("Signing in with a username and password keeps working.")
              : uiText("Add the issuer URL and client ID first.")}
          </span>
        </span>
        <SettingsSwitch
          checked={draft.oidc_enabled}
          onChange={(value) => editor.change({ oidc_enabled: value })}
          label={uiText("Let people sign in with your provider")}
          descriptionId={hint}
          disabled={editor.disabled || (!ready && !draft.oidc_enabled)}
        />
      </div>
    </SettingsCard>
  );
}

function SignInAccessCard({ editor }: { editor: OidcEditor }) {
  const { t } = useI18n();
  const { draft, disabled } = editor;
  return (
    <SettingsCard title={uiText("Sign-in and access")}>
      <PreferenceInput
        wide
        label={uiText("Button name")}
        hint={uiText("How it looks on the sign-in page.")}
        value={draft.oidc_display_name}
        onChange={(event) => editor.change({ oidc_display_name: event.target.value })}
        placeholder="Authentik"
        disabled={disabled}
      >
        <span
          data-testid="sso-button-preview"
          className="flex h-9 min-w-0 flex-1 items-center justify-center gap-2 rounded-md border border-border bg-background px-3 text-field"
        >
          <LogIn className="size-3.5 shrink-0" aria-hidden />
          <span className="truncate">
            {t("auth.signInWith", { provider: draft.oidc_display_name })}
          </span>
        </span>
      </PreferenceInput>
      <PreferenceInput
        label={uiText("Administrator groups")}
        hint={uiText("People in these groups become administrators. Separate them with commas.")}
        value={draft.oidc_admin_groups}
        onChange={(event) => editor.change({ oidc_admin_groups: event.target.value })}
        disabled={disabled}
      />
    </SettingsCard>
  );
}

function AdvancedCard({ editor }: { editor: OidcEditor }) {
  const { draft, disabled } = editor;
  return (
    <SettingsCard
      title={uiText("Advanced")}
      description={uiText("The defaults work with most providers.")}
    >
      <PreferenceInput
        label={uiText("Scopes")}
        className="font-mono"
        value={draft.oidc_scopes}
        onChange={(event) => editor.change({ oidc_scopes: event.target.value })}
        disabled={disabled}
      />
      <PreferenceInput
        label={uiText("Username claim")}
        className="font-mono"
        value={draft.oidc_username_claim}
        onChange={(event) => editor.change({ oidc_username_claim: event.target.value })}
        disabled={disabled}
      />
      <PreferenceInput
        label={uiText("Groups claim")}
        className="font-mono"
        value={draft.oidc_groups_claim}
        onChange={(event) => editor.change({ oidc_groups_claim: event.target.value })}
        disabled={disabled}
      />
      <PreferenceInput
        label={uiText("Redirect URL override")}
        hint={uiText("Only if the address above is wrong behind your reverse proxy.")}
        value={draft.oidc_redirect_uri}
        onChange={(event) => editor.change({ oidc_redirect_uri: event.target.value })}
        placeholder={uiText("Detected automatically")}
        disabled={disabled}
      />
      <div className="settings-preference-row">
        <span>
          {uiText("Allow HTTP issuer")}
          <span className="settings-row-hint">{uiText("Only on a network you trust.")}</span>
        </span>
        <SettingsSwitch
          checked={draft.oidc_allow_insecure_http}
          onChange={(value) => editor.change({ oidc_allow_insecure_http: value })}
          label={uiText("Allow HTTP issuer")}
          disabled={disabled}
        />
      </div>
    </SettingsCard>
  );
}

function OidcSettings(source: {
  config: VaultConfigRead;
  unavailable: boolean;
  reload: () => Promise<VaultConfigRead>;
}) {
  const editor = useOidcEditor(source);
  if (editor.retired) return null;
  return (
    <div className="settings-grouped">
      <OidcReview editor={editor} />
      <SignInSwitchCard editor={editor} />
      <OidcProviderCard editor={editor} />
      <SignInAccessCard editor={editor} />
      <AdvancedCard editor={editor} />
      {editor.changed && editor.review.phase === "idle" && (
        <SettingsSaveBar
          saving={editor.saving}
          disabled={editor.disabled}
          onDiscard={editor.discard}
          onSave={() => void editor.save()}
        >
          {uiText("Unsaved changes in Single sign-on")}
        </SettingsSaveBar>
      )}
    </div>
  );
}

/** Lets people use the account they already have at an OpenID Connect provider. */
export function OidcSettingsCard() {
  const { t } = useI18n();
  const { user } = useAuth();
  const query = useVaultConfig({ enabled: !!user?.is_superuser, retry: false });
  const denied = query.isError && [401, 403, 404].includes(parseApiError(query.error).status);
  return (
    <Localized>
      <>
        {query.isError && (
          <div role="alert" className="flex items-center gap-2 text-sm">
            <p>{t("settings.configLoadFailed")}</p>
            <Button variant="outline" size="sm" onClick={() => void query.refetch()}>
              {uiText("Retry")}
            </Button>
          </div>
        )}
        {query.isPending && <p role="status">{uiText("Loading…")}</p>}
        {query.data && !denied && user?.is_superuser && (
          <OidcSettings
            config={query.data}
            unavailable={query.isError}
            reload={async () => {
              const result = await query.refetch({ throwOnError: true });
              if (!result.data) throw new Error("Configuration review has no data");
              return result.data;
            }}
          />
        )}
      </>
    </Localized>
  );
}
