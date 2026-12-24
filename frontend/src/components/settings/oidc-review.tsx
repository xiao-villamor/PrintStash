import type { OidcEditor } from "@/components/settings/use-oidc-editor";
import { Button } from "@/components/ui/button";
import { uiText } from "@/lib/locale";
import type { VaultConfigRead } from "@/types";

function reviewedFields(snapshot: VaultConfigRead): [string, string][] {
  const state = (enabled: boolean) => (enabled ? uiText("On") : uiText("Off"));
  return [
    [uiText("Let people sign in with your provider"), state(snapshot.oidc_enabled)],
    [uiText("Issuer URL"), snapshot.oidc_issuer_url],
    [uiText("Client ID"), snapshot.oidc_client_id],
    [
      uiText("Client secret"),
      snapshot.has_oidc_client_secret ? uiText("Saved") : uiText("Not set"),
    ],
    [uiText("Button name"), snapshot.oidc_display_name],
    [uiText("Administrator groups"), snapshot.oidc_admin_groups],
    [uiText("Scopes"), snapshot.oidc_scopes],
    [uiText("Username claim"), snapshot.oidc_username_claim],
    [uiText("Groups claim"), snapshot.oidc_groups_claim],
    [uiText("Redirect URL override"), snapshot.oidc_redirect_uri],
    [uiText("Allow HTTP issuer"), state(snapshot.oidc_allow_insecure_http)],
  ];
}

/** What to do when the saved settings moved on, or a save has no known result. */
export function OidcReview({ editor }: { editor: OidcEditor }) {
  const { review, disabled } = editor;
  if (review.phase === "idle") return null;
  return (
    <div role="alert" className="space-y-3 rounded-lg border border-border bg-card text-sm">
      <p>
        {uiText(review.problem === "conflict" ? "library.editConflict" : "library.saveUnconfirmed")}
      </p>
      {review.phase === "ready" ? (
        <section aria-label={uiText("library.latestVersion")} className="space-y-3">
          <h3 className="font-semibold">{uiText("library.latestVersion")}</h3>
          <dl className="grid gap-2 sm:grid-cols-2">
            {reviewedFields(review.snapshot).map(([label, value]) => (
              <div key={label}>
                <dt className="text-muted-foreground">{label}</dt>
                <dd className="break-words">{value || uiText("Not set")}</dd>
              </div>
            ))}
          </dl>
          <div className="flex flex-wrap gap-2">
            <Button
              size="sm"
              variant="outline"
              disabled={disabled}
              onClick={() => editor.adoptLatest(review.snapshot)}
            >
              {uiText("library.useLatest")}
            </Button>
            <Button
              size="sm"
              disabled={disabled}
              onClick={() => void editor.saveOver(review.snapshot)}
            >
              {uiText("library.retryDraft")}
            </Button>
          </div>
        </section>
      ) : (
        <Button
          size="sm"
          variant="outline"
          disabled={editor.saving || review.phase === "loading"}
          onClick={() => void editor.reviewLatest()}
        >
          {uiText("library.reviewLatest")}
        </Button>
      )}
    </div>
  );
}
