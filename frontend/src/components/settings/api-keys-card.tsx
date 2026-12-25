import { Plus } from "lucide-react";
import { apiKeyAccessLabel } from "@/components/settings/api-key-access";
import { formatAgo, formatDate } from "@/components/settings/settings-format";
import type { ApiKeyIssuing } from "@/components/settings/use-api-key-issuing";
import { SettingsCard, SettingsEmptyRow } from "@/components/settings-card";
import { Button } from "@/components/ui/button";
import { ErrorState } from "@/components/ui/error-state";
import { userMessage } from "@/lib/errors";
import { useI18n } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import { cn } from "@/lib/utils";

/** The keys that act for this account. */
export function ApiKeysCard({
  apiKeys,
  onCreate,
  onRevoke,
}: {
  apiKeys: ApiKeyIssuing;
  onCreate: () => void;
  onRevoke: (id: number) => void;
}) {
  const { t } = useI18n();
  const { query, keys, busy } = apiKeys;
  const unavailable = busy || query.isError || query.isPending;
  return (
    <SettingsCard
      title={uiText("API keys")}
      description={
        apiKeys.receipt?.extension
          ? uiText("Finish or cancel the browser extension setup before creating another key.")
          : uiText("For scripts, slicers and other tools that act as you.")
      }
      action={
        <Button size="sm" onClick={onCreate} disabled={unavailable || apiKeys.receipt !== null}>
          <Plus className="size-4" aria-hidden />
          {uiText("Create key")}
        </Button>
      }
    >
      {query.isError && (
        <ErrorState
          layout="inline"
          className="my-4"
          title={t("settings.accountKeysFailed")}
          message={userMessage(query.error)}
          onRetry={() => void query.refetch()}
          retrying={query.isFetching}
        />
      )}
      {query.isPending ? (
        <p role="status" className="py-4 text-sm text-muted-foreground">
          {t("Loading…")}
        </p>
      ) : keys.length === 0 ? (
        !query.isError && <SettingsEmptyRow>{uiText("No keys yet.")}</SettingsEmptyRow>
      ) : (
        <div
          role="table"
          aria-label={uiText("API keys")}
          className="settings-table"
          data-table="api-keys"
        >
          <div role="row" className="settings-table-head">
            <span role="columnheader">{uiText("Name")}</span>
            <span role="columnheader">{uiText("Can")}</span>
            <span role="columnheader">{uiText("Key")}</span>
            <span role="columnheader">{uiText("Last used")}</span>
            <span role="columnheader">{uiText("Expires")}</span>
            <span role="columnheader">
              <span className="sr-only">{uiText("Actions")}</span>
            </span>
          </div>
          {keys.map((key) => (
            <div key={key.id} role="row" aria-label={key.name} className="settings-table-row">
              <span role="cell" className="font-medium wrap-anywhere">
                {key.name}
              </span>
              <span role="cell" className="text-muted-foreground">
                {apiKeyAccessLabel(key.access)}
              </span>
              <span role="cell" className="truncate font-mono text-field text-muted-foreground">
                {key.prefix}…
              </span>
              <span role="cell" className={cn(!key.last_used_at && "text-muted-foreground")}>
                {key.last_used_at ? formatAgo(key.last_used_at) : uiText("Never")}
              </span>
              <span role="cell" className="text-muted-foreground">
                {key.expires_at ? formatDate(key.expires_at) : uiText("No expiry")}
              </span>
              <span role="cell" className="justify-self-end">
                <Button
                  variant="danger"
                  size="sm"
                  disabled={unavailable}
                  onClick={() => onRevoke(key.id)}
                  aria-label={t("access.revokeKey", { name: key.name })}
                >
                  {uiText("settings.pairedBrowsers.revokeAction")}
                </Button>
              </span>
            </div>
          ))}
        </div>
      )}
    </SettingsCard>
  );
}
