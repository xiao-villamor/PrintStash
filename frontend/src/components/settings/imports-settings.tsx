import { Copy } from "lucide-react";
import { MakerWorldConnectCard } from "@/components/makerworld-connect-card";
import { ProviderConnectionsPanel } from "@/components/provider-connections-panel";
import { SettingsCard } from "@/components/settings-card";
import type { ApiKeyIssuing } from "@/components/settings/use-api-key-issuing";
import { Button, buttonVariants } from "@/components/ui/button";
import { useAuth } from "@/lib/auth-context";
import { useI18n } from "@/lib/i18n";
import { uiText } from "@/lib/locale";

/** Where models are captured from, and the browser extension that captures them. */
export function ImportsSettings({ apiKeys }: { apiKeys: ApiKeyIssuing }) {
  const { user } = useAuth();
  const { t } = useI18n();
  const { query, receipt } = apiKeys;
  const setupReady = receipt?.handoff !== null && receipt?.handoff !== undefined;
  return (
    <div className="settings-imports">
      <MakerWorldConnectCard />
      <ProviderConnectionsPanel />
      {user && (
        <SettingsCard
          title={uiText("Browser extension")}
          description={uiText(
            "Install the extension, prepare a connection here, then open the extension in this tab to finish.",
          )}
          action={
            !setupReady && (
              <Button
                variant="outline"
                size="sm"
                onClick={() => apiKeys.issue({ extension: true })}
                loading={apiKeys.busy}
                disabled={receipt !== null || query.isError || query.isPending}
              >
                {uiText("Set up extension")}
              </Button>
            )
          }
        >
          <div className="space-y-3 py-3" hidden={!query.isError && !receipt?.extension}>
            {query.isError && (
              <div role="alert" className="flex items-center gap-2 text-sm">
                <p>{t("settings.accountKeysFailed")}</p>
                <Button size="sm" variant="outline" onClick={() => void query.refetch()}>
                  {t("Retry")}
                </Button>
              </div>
            )}
            {setupReady ? (
              <div role="status" className="space-y-1">
                <span className="settings-status">{uiText("Setup prepared")}</span>
                <p className="text-sm text-muted-foreground">
                  {uiText(
                    "Open the PrintStash extension on this tab to finish the verified connection.",
                  )}
                </p>
              </div>
            ) : receipt?.extension ? (
              <div className="space-y-2">
                <p className="text-xs text-muted-foreground">
                  {uiText("Copy this key now. It will only be shown once.")}
                </p>
                <div className="flex items-center gap-2">
                  <code className="min-w-0 flex-1 overflow-x-auto whitespace-nowrap rounded bg-muted p-2 text-xs">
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
                </div>
              </div>
            ) : null}
            {receipt?.extension && (
              <Button size="sm" variant="ghost" onClick={apiKeys.dismissReceipt}>
                {t("settings.accountDismissSecret")}
              </Button>
            )}
          </div>
        </SettingsCard>
      )}
    </div>
  );
}
