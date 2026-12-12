import { Disclosure } from "../../disclosure";
import { useState, useSyncExternalStore } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { useAuth } from "@/lib/auth-context";
import { onAuthChange } from "@/lib/auth-store";
import { readEnergyAlerts, saveEnergyAlert, type AlertRule } from "@/lib/api/energy-alerts";
import { parseApiError } from "@/lib/errors";
import { parseApiInstant } from "@/lib/format";
import { useUiLocale } from "@/lib/i18n";
import { getSessionVersion } from "@/lib/session-transport";
import { AlertEditor } from "./editor";
import { alertText as t } from "./text";

function isDenied(error: Error) {
  return [401, 403, 404, 410].includes(parseApiError(error).status);
}

export function EnergyAlerts({ printerId }: { printerId: number }) {
  const { user, loading } = useAuth();
  const sessionVersion = useSyncExternalStore(onAuthChange, getSessionVersion, getSessionVersion);
  if (loading || !user?.is_superuser) return null;
  const scope = `${user.id}:${sessionVersion}:${printerId}`;
  return <ScopedAlerts key={scope} scope={scope} printerId={printerId} />;
}

function ScopedAlerts({ printerId, scope }: { printerId: number; scope: string }) {
  const locale = useUiLocale();
  const [open, setOpen] = useState(false);
  const [edit, setEdit] = useState<AlertRule | null>(null);
  const [saved, setSaved] = useState(false);
  const client = useQueryClient();
  const queryKey = ["energy-alerts", scope] as const;
  const query = useQuery({
    queryKey,
    queryFn: ({ signal }) => readEnergyAlerts(printerId, signal),
    enabled: open,
    retry: false,
    gcTime: 0,
    refetchInterval: ({ state }) => (state.error && isDenied(state.error) ? false : 60_000),
  });
  const mutation = useMutation({
    mutationFn: (rule: AlertRule) => saveEnergyAlert(printerId, rule),
    onSuccess: async () => {
      setEdit(null);
      setSaved(true);
      await client.invalidateQueries({ queryKey, exact: true });
    },
  });
  const writeStatus = mutation.error ? parseApiError(mutation.error).status : null;
  const denied = Boolean(
    (query.error && isDenied(query.error)) || (mutation.error && isDenied(mutation.error)),
  );
  const conflict = writeStatus === 409;
  const requiresReload = writeStatus !== null && writeStatus !== 422;
  const writeError = mutation.error
    ? t(conflict ? "conflict" : writeStatus === 422 ? "invalid" : "writeFailed")
    : null;

  async function reload() {
    const refreshed = await query.refetch();
    if (refreshed.isSuccess) {
      if (requiresReload || denied) setEdit(null);
      mutation.reset();
    }
  }

  const dates = new Intl.DateTimeFormat(locale, { dateStyle: "medium", timeStyle: "short" });

  return (
    <Disclosure
      className="rounded-lg border border-border px-3 py-2"
      onOpenChange={setOpen}
      triggerClassName="cursor-action text-sm font-medium"
      label={t("title")}
    >
      <div className="mt-2 space-y-3">
        {(denied || query.isError) && (
          <div className="flex flex-wrap items-center gap-2">
            <p role="alert" className="text-sm">
              {t(denied ? "denied" : "readFailed")}
            </p>
            <Button
              size="sm"
              type="button"
              variant="outline"
              disabled={query.isFetching}
              onClick={() => void reload()}
            >
              {t("reload")}
            </Button>
          </div>
        )}
        {query.isPending && !denied && (
          <p role="status" className="text-sm">
            {t("loading")}
          </p>
        )}
        {query.isSuccess && !denied && (
          <>
            {saved && (
              <p role="status" className="text-sm">
                {t("saved")}
              </p>
            )}
            <ul className="divide-y divide-border">
              {query.data.rules.map((rule) => (
                <li key={rule.settings.kind}>
                  <div className="flex flex-wrap items-center justify-between gap-2 py-1">
                    <span className="text-sm">{t(rule.settings.kind)}</span>
                    <div className="flex items-center gap-2">
                      <span className="text-xs text-muted-foreground">
                        {t(rule.settings.enabled ? "on" : "off")}
                      </span>
                      <Button
                        size="sm"
                        variant="ghost"
                        type="button"
                        disabled={mutation.isPending || edit !== null}
                        aria-label={t("edit", { rule: t(rule.settings.kind) })}
                        onClick={() => {
                          setSaved(false);
                          mutation.reset();
                          setEdit(rule);
                        }}
                      >
                        {t("editLabel")}
                      </Button>
                    </div>
                  </div>
                  {edit?.settings.kind === rule.settings.kind && (
                    <AlertEditor
                      rule={edit}
                      pending={mutation.isPending || (requiresReload && query.isFetching)}
                      requiresReload={requiresReload}
                      error={writeError}
                      save={mutation.mutate}
                      cancel={() => {
                        mutation.reset();
                        setEdit(null);
                      }}
                      reload={() => void reload()}
                    />
                  )}
                </li>
              ))}
            </ul>
            {query.data.episodes.length > 0 ? (
              <ul className="space-y-1 border-t border-border pt-2">
                {query.data.episodes.map((episode) => {
                  const value = episode.recovered_at ?? episode.opened_at;
                  const date = parseApiInstant(value);
                  return (
                    <li
                      key={`${episode.kind}:${episode.opened_at}`}
                      className="flex flex-wrap gap-x-2 text-sm"
                    >
                      <span>{t(episode.kind)}</span>
                      {date && (
                        <time className="text-muted-foreground" dateTime={value}>
                          {t(episode.recovered_at ? "recovered" : "active", {
                            date: dates.format(date),
                          })}
                        </time>
                      )}
                    </li>
                  );
                })}
              </ul>
            ) : (
              <p className="text-sm text-muted-foreground">{t("empty")}</p>
            )}
          </>
        )}
      </div>
    </Disclosure>
  );
}
