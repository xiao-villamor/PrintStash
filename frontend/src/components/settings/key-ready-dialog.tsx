import { Copy } from "lucide-react";
import { apiKeyAccessLabel } from "@/components/settings/api-key-access";
import { formatDate } from "@/components/settings/settings-format";
import type { ApiKeyIssuing } from "@/components/settings/use-api-key-issuing";
import { Button } from "@/components/ui/button";
import { Modal } from "@/components/ui/modal";
import { useAuth } from "@/lib/auth-context";
import { useI18n } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import { shellQuote } from "@/lib/shell-quote";

function loginExample(username: string, secret: string): string {
  const body = JSON.stringify({ username, api_key: secret });
  return `curl ${window.location.origin}/api/v1/auth/login \\\n  --json ${shellQuote(body)}`;
}

function orcaCommand(username: string, secret: string): string {
  return [
    "/usr/bin/python3",
    "/path/to/printstash_orca_push.py",
    "--url",
    shellQuote(window.location.origin),
    "--username",
    shellQuote(username),
    "--api-key",
    shellQuote(secret),
  ].join(" ");
}

/** The only time a key is shown, with the ways to use it. */
export function KeyReadyDialog({ apiKeys }: { apiKeys: ApiKeyIssuing }) {
  const { t } = useI18n();
  const { user } = useAuth();
  const { keys, receipt } = apiKeys;
  if (!receipt || receipt.extension || !user) return null;
  const { secret, keyId } = receipt;
  const key = keys.find((row) => row.id === keyId);
  return (
    <Modal
      open
      onClose={apiKeys.dismissReceipt}
      title={key ? t("access.keyReady", { name: key.name }) : uiText("Your key is ready")}
      description={
        key &&
        (key.expires_at
          ? t("access.keyUntil", {
              access: apiKeyAccessLabel(key.access),
              date: formatDate(key.expires_at),
            })
          : t("access.keyForever", { access: apiKeyAccessLabel(key.access) }))
      }
      className="settings-dialog sm:max-w-155"
      footer={<Button onClick={apiKeys.dismissReceipt}>{uiText("Done")}</Button>}
    >
      <div className="grid gap-5">
        <div className="grid gap-1.5">
          <p className="text-field font-medium">{uiText("Your key")}</p>
          <div className="flex items-center gap-2">
            <code
              tabIndex={0}
              className="min-w-0 flex-1 overflow-x-auto whitespace-nowrap rounded-md border border-border bg-background px-3 py-2 text-field"
            >
              {secret}
            </code>
            <Button
              variant="outline"
              size="sm"
              aria-label={uiText("Copy API key")}
              onClick={() => void apiKeys.copySecret()}
            >
              <Copy className="size-3.5" aria-hidden />
              {uiText("Copy")}
            </Button>
          </div>
          <p className="text-xs text-muted-foreground">
            {uiText("Copy it now. PrintStash does not show it again.")}
          </p>
        </div>
        <div className="grid gap-1.5">
          <p className="text-field font-medium">{uiText("Use it in a script")}</p>
          <div className="flex items-start gap-2 rounded-md border border-border bg-background p-2 ps-3">
            <pre className="min-w-0 flex-1 overflow-x-auto py-1 text-field">
              {loginExample(user.username, `${secret.slice(0, 12)}…`)}
            </pre>
            <Button
              variant="outline"
              size="sm"
              aria-label={uiText("Copy script example")}
              onClick={() =>
                void apiKeys.copy(loginExample(user.username, secret), () =>
                  uiText("Script example copied."),
                )
              }
            >
              <Copy className="size-3.5" aria-hidden />
              {uiText("Copy")}
            </Button>
          </div>
          <p className="text-xs text-muted-foreground">
            {uiText("The answer holds the token to send in the Authorization header.")}
          </p>
        </div>
        {key?.access === "account" && (
          <div className="flex items-center justify-between gap-4">
            <div>
              <p className="text-field font-medium">{uiText("Use it in OrcaSlicer")}</p>
              <p className="text-xs text-muted-foreground">
                {uiText("Paste the command in the post-processing scripts of a process profile.")}
              </p>
            </div>
            <Button
              variant="outline"
              size="sm"
              onClick={() =>
                void apiKeys.copy(orcaCommand(user.username, secret), () =>
                  uiText("OrcaSlicer command copied."),
                )
              }
            >
              <Copy className="size-3.5" aria-hidden />
              {uiText("Orca command")}
            </Button>
          </div>
        )}
      </div>
    </Modal>
  );
}
