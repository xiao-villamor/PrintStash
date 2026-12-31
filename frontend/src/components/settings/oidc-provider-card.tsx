import { CopyField } from "@/components/settings/copy-field";
import { PreferenceInput } from "@/components/settings/preference-input";
import type { OidcEditor } from "@/components/settings/use-oidc-editor";
import { SettingsCard, SettingsStatus } from "@/components/settings-card";
import { Button } from "@/components/ui/button";
import { oidcCallbackUrl } from "@/lib/api/config";
import { userMessage } from "@/lib/errors";
import { uiText } from "@/lib/locale";
import { useOidcProviderCheck } from "@/lib/queries/settings-config";
import type { OidcCheckOutcome } from "@/types/config";

const EXAMPLE_ISSUER_URL = "https://auth.example.com";
const EXAMPLE_CLIENT_ID = "printstash";

function ClientSecret({ editor }: { editor: OidcEditor }) {
  const { secret, disabled } = editor;
  if (editor.hasSecret && secret.kind !== "enter")
    return (
      <div className="settings-list-row">
        <div>
          <p className="text-sm font-medium">{uiText("Client secret")}</p>
        </div>
        <div>
          {secret.kind === "remove" ? (
            <>
              <SettingsStatus tone="warning">{uiText("Removed when you save")}</SettingsStatus>
              <Button
                variant="outline"
                size="sm"
                disabled={disabled}
                onClick={() => editor.changeSecret({ kind: "keep" })}
              >
                {uiText("Keep it")}
              </Button>
            </>
          ) : (
            <>
              <SettingsStatus tone="success">{uiText("Saved")}</SettingsStatus>
              <Button
                variant="outline"
                size="sm"
                aria-label={uiText("Replace client secret")}
                disabled={disabled}
                onClick={() => editor.changeSecret({ kind: "enter", value: "" })}
              >
                {uiText("Replace")}
              </Button>
              <Button
                variant="outline"
                size="sm"
                className="text-destructive"
                aria-label={uiText("Remove client secret")}
                disabled={disabled}
                onClick={() => editor.changeSecret({ kind: "remove" })}
              >
                {uiText("Remove")}
              </Button>
            </>
          )}
        </div>
      </div>
    );
  return (
    <PreferenceInput
      label={uiText("Client secret")}
      type="password"
      autoComplete="off"
      autoFocus={editor.hasSecret}
      value={secret.kind === "enter" ? secret.value : ""}
      onChange={(event) => editor.changeSecret({ kind: "enter", value: event.target.value })}
      placeholder={
        editor.hasSecret
          ? uiText("Enter the new secret")
          : uiText("Leave empty for a public client")
      }
      disabled={disabled}
    >
      {editor.hasSecret && (
        <Button
          variant="outline"
          size="sm"
          disabled={disabled}
          onClick={() => editor.changeSecret({ kind: "keep" })}
        >
          {uiText("Cancel")}
        </Button>
      )}
    </PreferenceInput>
  );
}

function checkProblem(outcome: Exclude<OidcCheckOutcome, "ready">): string {
  switch (outcome) {
    case "invalid_issuer":
      return uiText("The issuer URL is not valid. It must start with https://.");
    case "unreachable":
      return uiText("PrintStash could not reach the provider at this address.");
    case "issuer_mismatch":
      return uiText("The provider answers with a different issuer URL. Copy it exactly.");
    case "invalid_configuration":
      return uiText("This address does not publish an OpenID Connect configuration.");
  }
}

function ProviderCheck({ editor }: { editor: OidcEditor }) {
  const check = useOidcProviderCheck();
  const { draft } = editor;
  const request = {
    issuer_url: draft.oidc_issuer_url.trim(),
    allow_insecure_http: draft.oidc_allow_insecure_http,
  };
  const current =
    check.variables?.issuer_url === request.issuer_url &&
    check.variables.allow_insecure_http === request.allow_insecure_http;
  const outcome = current ? check.data?.outcome : undefined;
  const problem =
    current && check.isError
      ? userMessage(check.error)
      : outcome && outcome !== "ready"
        ? checkProblem(outcome)
        : null;
  return (
    <div className="settings-list-row">
      <div>
        <p className="text-sm font-medium">{uiText("Provider check")}</p>
        <p className="text-field text-muted-foreground">
          {uiText("PrintStash reads the provider's public configuration. Nobody is signed in.")}
        </p>
        {problem && (
          <p role="alert" className="text-field text-destructive">
            {problem}
          </p>
        )}
      </div>
      <div>
        <span role="status">
          {outcome === "ready" ? (
            <SettingsStatus tone="success">{uiText("Provider found")}</SettingsStatus>
          ) : problem ? (
            <SettingsStatus tone="danger">{uiText("Not working")}</SettingsStatus>
          ) : (
            <span className="text-muted-foreground">{uiText("Not checked")}</span>
          )}
        </span>
        <Button
          variant="outline"
          size="sm"
          aria-label={uiText("Check provider")}
          loading={check.isPending}
          disabled={editor.disabled || !request.issuer_url}
          onClick={() => check.mutate(request)}
        >
          {uiText("Check")}
        </Button>
      </div>
    </div>
  );
}

/** What the provider needs from PrintStash, and what PrintStash needs from the provider. */
export function OidcProviderCard({ editor }: { editor: OidcEditor }) {
  const { draft, disabled } = editor;
  return (
    <SettingsCard
      title={uiText("Your provider")}
      description={uiText(
        "Authentik, Authelia, Keycloak or any other that supports OpenID Connect.",
      )}
    >
      <CopyField
        label={uiText("Redirect URL")}
        detail={uiText("Add this address to the application in your provider.")}
        value={draft.oidc_redirect_uri.trim() || oidcCallbackUrl()}
        copyLabel={uiText("Copy redirect URL")}
        failed={uiText("Could not copy the redirect URL.")}
      />
      <PreferenceInput
        label={uiText("Issuer URL")}
        value={draft.oidc_issuer_url}
        onChange={(event) => editor.change({ oidc_issuer_url: event.target.value })}
        placeholder={EXAMPLE_ISSUER_URL}
        disabled={disabled}
      />
      <PreferenceInput
        label={uiText("Client ID")}
        value={draft.oidc_client_id}
        onChange={(event) => editor.change({ oidc_client_id: event.target.value })}
        placeholder={EXAMPLE_CLIENT_ID}
        disabled={disabled}
      />
      <ClientSecret editor={editor} />
      <ProviderCheck editor={editor} />
    </SettingsCard>
  );
}
