import { useState, type FormEvent } from "react";
import { useInfiniteQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Modal } from "@/components/ui/modal";
import { SettingsCard, SettingsRowMenu } from "@/components/settings-card";
import {
  createEnergyConnection,
  transitionEnergyConnection,
  updateEnergyConnection,
  type ConnectionAction,
  type ConnectionRead,
} from "@/lib/api/energy";
import { useAuth } from "@/lib/auth-context";
import { parseApiError } from "@/lib/errors";
import { useI18n } from "@/lib/i18n";
import { getSessionVersion } from "@/lib/session-transport";
import { EnergyDiagnostic, EnergyError, EnergySelect, EnergyStatus } from "./feedback";
import { energyDate, providerLabel } from "./presentation";
import { energyConnectionsOptions } from "./queries";

type Editor =
  | { kind: "create" }
  | { kind: "rename" | "rotate" | "destination"; base: ConnectionRead };
type Transition = { action: ConnectionAction; base: ConnectionRead };

export function EnergyConnectionsPanel() {
  const { user } = useAuth();
  const scope = `${user?.id}:${getSessionVersion()}`;
  return user?.is_superuser ? <Connections key={scope} scope={scope} /> : null;
}

function Connections({ scope }: { scope: string }) {
  const { t, locale } = useI18n();
  const client = useQueryClient();
  const query = useInfiniteQuery(energyConnectionsOptions(scope));
  const [editor, setEditor] = useState<Editor | null>(null);
  const [transition, setTransition] = useState<Transition | null>(null);
  const refresh = () => client.invalidateQueries({ queryKey: ["energy", scope] });
  const command = useMutation({
    mutationFn: ({ action, base }: Transition) =>
      transitionEnergyConnection(base.id, action, base.version),
    onSettled: refresh,
  });
  const items = query.data?.pages.flatMap((page) => page.items) ?? [];

  return (
    <SettingsCard
      id="energy"
      title={t("energy.connections")}
      description={t("energy.connectionsHelp")}
      action={
        <Button size="sm" disabled={!query.isSuccess} onClick={() => setEditor({ kind: "create" })}>
          {t("energy.add")}
        </Button>
      }
    >
      {query.isPending && (
        <p role="status" className="py-2 text-sm text-muted-foreground">
          {t("energy.loading")}
        </p>
      )}
      {query.isError && (
        <div className="py-1">
          <EnergyError error={query.error} retry={() => void query.refetch()} />
        </div>
      )}
      {query.isSuccess && items.length === 0 && (
        <p className="py-2 text-sm text-muted-foreground">{t("energy.noConnections")}</p>
      )}
      {query.isSuccess &&
        items.map((item) => {
          const lastSuccess = energyDate(item.last_success, locale);
          return (
            <div
              key={item.id}
              className="flex flex-wrap items-start justify-between gap-3 border-b border-border py-4 last:border-b-0"
            >
              <div className="min-w-0 space-y-1">
                <div className="flex flex-wrap items-center gap-2">
                  <p className="break-all text-sm font-medium">{item.name}</p>
                  <EnergyStatus health={item.health} />
                </div>
                <p className="text-sm text-muted-foreground">
                  {t(providerLabel(item.provider))}
                  {item.allow_http && ` · ${t("energy.httpEnabled")}`}
                </p>
                {lastSuccess && (
                  <p className="text-xs text-muted-foreground">
                    {t("energy.lastReading", { date: lastSuccess })}
                  </p>
                )}
                <EnergyDiagnostic code={item.error_code} />
              </div>
              {item.health !== "retired" && (
                <SettingsRowMenu
                  label={t("energy.connectionActions", { name: item.name })}
                  items={[
                    {
                      label: t("energy.rename"),
                      onSelect: () => setEditor({ kind: "rename", base: item }),
                    },
                    {
                      label: t(
                        item.provider !== "home_assistant"
                          ? "energy.changePassword"
                          : "energy.rotate",
                      ),
                      onSelect: () => setEditor({ kind: "rotate", base: item }),
                    },
                    {
                      label: t("energy.destination"),
                      onSelect: () => setEditor({ kind: "destination", base: item }),
                    },
                    item.health === "paused"
                      ? {
                          label: t("energy.resume"),
                          onSelect: () => {
                            command.reset();
                            setTransition({ action: "resume", base: item });
                          },
                        }
                      : {
                          label: t("energy.pause"),
                          onSelect: () => {
                            command.reset();
                            setTransition({ action: "pause", base: item });
                          },
                        },
                    {
                      label: t("energy.retire"),
                      danger: true,
                      onSelect: () => {
                        command.reset();
                        setTransition({ action: "retire", base: item });
                      },
                    },
                  ]}
                />
              )}
            </div>
          );
        })}
      {query.isSuccess && query.hasNextPage && (
        <div className="p-3">
          <Button
            size="sm"
            variant="outline"
            disabled={query.isFetching}
            onClick={() => void query.fetchNextPage()}
          >
            {t("energy.loadMore")}
          </Button>
        </div>
      )}
      {query.isSuccess && editor && (
        <ConnectionEditor editor={editor} close={() => setEditor(null)} refresh={refresh} />
      )}
      {query.isSuccess && transition && (
        <Modal
          open
          onClose={() => setTransition(null)}
          dismissible={!command.isPending}
          title={t(`energy.${transition.action}`)}
          description={t(`energy.${transition.action}Hint`)}
          footer={
            <Button
              variant={transition.action === "retire" ? "destructive" : "default"}
              disabled={command.isPending || command.isError}
              onClick={() => command.mutate(transition, { onSuccess: () => setTransition(null) })}
            >
              {t(`energy.${transition.action}`)}
            </Button>
          }
        >
          <p className="text-sm font-medium break-all">{transition.base.name}</p>
          {command.isError && <EnergyError error={command.error} />}
        </Modal>
      )}
    </SettingsCard>
  );
}

function ConnectionEditor({
  editor,
  close,
  refresh,
}: {
  editor: Editor;
  close: () => void;
  refresh: () => Promise<void>;
}) {
  const { t } = useI18n();
  const [provider, setProvider] = useState<ConnectionRead["provider"]>("home_assistant");
  const [http, setHttp] = useState(false);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<Error | null>(null);
  const base = editor.kind === "create" ? null : editor.base;
  const target = editor.kind === "create" || editor.kind === "destination";
  const credential = target || editor.kind === "rotate";
  const mqtt = (base?.provider ?? provider) === "tasmota";
  const requiresToken = (base?.provider ?? provider) === "home_assistant";
  const session = getSessionVersion();
  const status = failure ? parseApiError(failure).status : null;
  const review = status !== null && ![400, 422].includes(status);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy || review) return;
    const form = event.currentTarget;
    const data = new FormData(form);
    const name = String(data.get("name") ?? "").trim();
    const endpoint = String(data.get("endpoint") ?? "").trim();
    const token = String(data.get("token") ?? "") || null;
    const username = mqtt ? String(data.get("username") ?? "") : undefined;
    const usernameField = form.elements.namedItem("username");
    if (usernameField instanceof HTMLInputElement) usernameField.value = "";
    // Keep write-only inputs out of React/Query state, including rejected drafts.
    const tokenField = form.elements.namedItem("token");
    if (tokenField instanceof HTMLInputElement) tokenField.value = "";
    setBusy(true);
    setFailure(null);
    try {
      if (!base)
        await createEnergyConnection({
          name,
          provider,
          endpoint,
          token,
          username,
          allow_http: http,
        });
      else if (editor.kind === "destination")
        await updateEnergyConnection(base.id, {
          version: base.version,
          endpoint,
          username,
          token,
          allow_http: http,
        });
      else if (editor.kind === "rotate")
        await updateEnergyConnection(base.id, { version: base.version, token, username });
      else await updateEnergyConnection(base.id, { version: base.version, name });
      if (session === getSessionVersion()) close();
    } catch (error) {
      if (session === getSessionVersion() && error instanceof Error) setFailure(error);
    } finally {
      if (session === getSessionVersion()) {
        setBusy(false);
        void refresh();
      }
    }
  }

  return (
    <Modal
      open
      onClose={close}
      dismissible={!busy}
      title={t(
        editor.kind === "create"
          ? "energy.add"
          : editor.kind === "rotate" && !requiresToken
            ? "energy.changePassword"
            : `energy.${editor.kind}`,
      )}
    >
      <form className="grid gap-4" onSubmit={(event) => void submit(event)} autoComplete="off">
        {(editor.kind === "create" || editor.kind === "rename") && (
          <FormField label={t("energy.name")}>
            <Input name="name" defaultValue={base?.name} required maxLength={100} disabled={busy} />
          </FormField>
        )}
        {editor.kind === "create" && (
          <EnergySelect
            label={t("energy.provider")}
            value={provider}
            disabled={busy}
            onChange={(event) => {
              const value = event.target.value;
              setHttp(false);
              if (value === "home_assistant" || value === "shelly" || value === "tasmota")
                setProvider(value);
            }}
          >
            <option value="home_assistant">{t("energy.homeAssistant")}</option>
            <option value="tasmota">{t("energy.tasmota")}</option>
            <option value="shelly">{t("energy.shelly")}</option>
          </EnergySelect>
        )}
        {target && (
          <>
            <FormField
              label={t("energy.endpoint")}
              hint={t(mqtt ? "energy.mqttHint" : "energy.endpointHint")}
            >
              <Input
                key={provider}
                name="endpoint"
                type="url"
                required
                maxLength={512}
                disabled={busy}
              />
            </FormField>
            {!mqtt && (
              <label className="flex items-start gap-2 text-sm">
                <Checkbox
                  checked={http}
                  onChange={setHttp}
                  ariaLabel={t("energy.allowHttp")}
                  disabled={busy}
                />
                {t("energy.allowHttp")}
              </label>
            )}
            {http && (
              <p role="status" className="text-sm text-warning">
                {t("energy.httpWarning")}
              </p>
            )}
          </>
        )}
        {credential && mqtt && (
          <FormField label={t("energy.mqttUser")}>
            <Input name="username" required maxLength={128} autoComplete="off" disabled={busy} />
          </FormField>
        )}
        {credential && (
          <FormField
            label={t(requiresToken ? "energy.token" : "energy.devicePassword")}
            optional={!requiresToken && !mqtt}
            hint={
              mqtt
                ? undefined
                : t(
                    editor.kind === "destination"
                      ? "energy.destinationHint"
                      : requiresToken
                        ? "energy.tokenHint"
                        : "energy.passwordHint",
                  )
            }
          >
            <Input
              key={provider}
              name="token"
              type="password"
              autoComplete="new-password"
              spellCheck={false}
              required={requiresToken || mqtt}
              maxLength={8192}
              disabled={busy}
            />
          </FormField>
        )}
        {failure && <EnergyError error={failure} />}
        <div className="flex justify-end">
          <Button type="submit" disabled={busy || review}>
            {t(busy ? "energy.saving" : "energy.save")}
          </Button>
        </div>
      </form>
    </Modal>
  );
}
