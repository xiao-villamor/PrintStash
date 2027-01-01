import { ArrowUpRight } from "lucide-react";
import { useState } from "react";
import {
  SettingsCard,
  SettingsEmptyRow,
  SettingsScope,
  SettingsStatus,
  SettingsSwitch,
} from "@/components/settings-card";
import { SETTINGS_FIELD } from "@/components/settings-controls";
import { Button } from "@/components/ui/button";
import { ErrorState } from "@/components/ui/error-state";
import { userMessage } from "@/lib/errors";
import { uiText } from "@/lib/locale";
import { getSessionVersion } from "@/lib/session-transport";
import { toast } from "@/lib/toast";
import { cn } from "@/lib/utils";
import type { SlicingEngine } from "@/types/slicing";
import { useEnginePolicy } from "./engine-policy";
import {
  engineDisplayLabel,
  readPreferredEngine,
  writePreferredEngine,
  SLICING_GUIDE,
} from "./engine-preference";
import { useSliceText, type SliceText } from "./text";

function DefaultEngine({
  engines,
  text,
  disabled,
}: {
  engines: SlicingEngine[];
  text: SliceText;
  disabled: boolean;
}) {
  const [session] = useState(getSessionVersion);
  const [preferred, setPreferred] = useState(readPreferredEngine);
  const [error, setError] = useState(false);
  const selected = engines.find((entry) => entry.id === preferred);
  const missing = preferred !== null && !selected;
  function choose(id: string | null) {
    if (id !== null && !engines.some((entry) => entry.id === id)) return;
    const confirmed = writePreferredEngine(session, id);
    setError(!confirmed);
    if (!confirmed) return;
    setPreferred(id);
    toast.success(uiText("Saved."));
  }
  if (!engines.length && !preferred) return null;
  return (
    <div className="settings-list-row">
      <div>
        <div className="flex items-center gap-2">
          <label htmlFor="default-slicing-engine" className="text-sm font-medium">
            {text("engineDefault")}
          </label>
          <SettingsScope scope="browser" />
        </div>
        {missing && (
          <p className="text-field text-muted-foreground">{text("engineDefaultMissing")}</p>
        )}
        {error && (
          <p role="alert" className="text-field text-destructive">
            {text("engineLocalFailure")}
          </p>
        )}
      </div>
      <div className="flex min-w-0 items-center gap-2">
        {missing && (
          <Button size="sm" variant="ghost" disabled={disabled} onClick={() => choose(null)}>
            {text("reset")}
          </Button>
        )}
        <select
          id="default-slicing-engine"
          className={cn(SETTINGS_FIELD, "w-auto min-w-60 max-w-xl truncate")}
          value={selected?.id ?? ""}
          disabled={disabled || engines.length === 0}
          onChange={(event) => choose(event.currentTarget.value || null)}
        >
          <option value="">{text("engineAutomatic")}</option>
          {engines.map((engine) => (
            <option key={engine.id} value={engine.id}>
              {engineDisplayLabel(engines, engine)}
              {engine.execution && ` · ${text(engine.execution)}`}
            </option>
          ))}
        </select>
      </div>
    </div>
  );
}

function Controls({ userId, admin, text }: { userId: number; admin: boolean; text: SliceText }) {
  const [session] = useState(getSessionVersion);
  const { policy, discovery, change } = useEnginePolicy(userId, admin);
  const base = admin ? policy.data : undefined;
  if (admin && policy.isError)
    return (
      <ErrorState
        layout="inline"
        className="my-4"
        title={text("engineAdminFailed")}
        message={userMessage(policy.error)}
        onRetry={() => void policy.refetch()}
        retrying={policy.isFetching}
      />
    );
  if (discovery.isPending || (admin && !base))
    return (
      <SettingsEmptyRow>
        <span role="status">{uiText("Loading…")}</span>
      </SettingsEmptyRow>
    );
  const available = discovery.isSuccess ? discovery.data.engines : [];
  const rows = base?.engines ?? [
    ...available.map((engine) => ({
      id: engine.id,
      label: engine.label ?? engine.name,
      execution: engine.execution,
      enabled: true,
    })),
    ...(discovery.data?.unavailable ?? []).map((engine) => ({ ...engine, enabled: true })),
  ];
  const options = available.filter((item) => rows.some((row) => row.enabled && item.id === row.id));
  if (!rows.length && !discovery.isError)
    return <SettingsEmptyRow>{text(admin ? "engineEmpty" : "engineNoAccess")}</SettingsEmptyRow>;
  return (
    <>
      {discovery.isError && (
        <ErrorState
          layout="inline"
          className="my-4"
          title={text("unavailable")}
          message={userMessage(discovery.error)}
          onRetry={() => void discovery.refetch()}
          retrying={discovery.isFetching}
        />
      )}
      {rows.map((entry) => {
        const installed = options.find((engine) => engine.id === entry.id);
        const detail = `slicing-engine-${entry.id}`;
        const label = engineDisplayLabel(rows, entry);
        return (
          <div className="settings-list-row" key={entry.id}>
            <div className="min-w-0">
              <p className="wrap-anywhere text-sm font-medium">{label}</p>
              <p id={detail} className="wrap-anywhere text-field text-muted-foreground">
                {[
                  entry.execution && text(entry.execution),
                  installed && `${installed.name} ${installed.version}`,
                ]
                  .filter(Boolean)
                  .join(" · ")}
              </p>
              {change.isError &&
                change.variables.id === entry.id &&
                change.variables.session === getSessionVersion() && (
                  <p role="alert" className="text-field text-destructive">
                    {text("engineSaveFailed")}
                  </p>
                )}
            </div>
            <div className="flex items-center gap-4">
              {entry.enabled && discovery.isSuccess && (
                <SettingsStatus tone={installed ? "success" : "waiting"}>
                  {installed ? uiText("Available") : uiText("Unavailable")}
                </SettingsStatus>
              )}
              {base && (
                <SettingsSwitch
                  label={label}
                  descriptionId={detail}
                  checked={entry.enabled}
                  disabled={change.isPending}
                  onChange={(enabled) =>
                    change.mutate(
                      { id: entry.id, enabled, base, session },
                      {
                        onSuccess: () => {
                          if (session === getSessionVersion()) toast.success(uiText("Saved."));
                        },
                      },
                    )
                  }
                />
              )}
            </div>
          </div>
        );
      })}
      {discovery.isSuccess && (
        <DefaultEngine engines={options} disabled={change.isPending} text={text} />
      )}
    </>
  );
}

export function EngineSettingsCard({ userId, admin }: { userId: number; admin: boolean }) {
  const text = useSliceText();
  if (!text) return null;
  return (
    <SettingsCard
      id="slicing-engines"
      title={text("engineManagement")}
      description={admin ? text("engineScope") : undefined}
      action={
        <Button asChild size="sm" variant="outline">
          <a href={SLICING_GUIDE} target="_blank" rel="noopener noreferrer">
            {text("guide")}
            <ArrowUpRight aria-hidden className="size-4 text-muted-foreground" />
          </a>
        </Button>
      }
    >
      <Controls key={userId} userId={userId} admin={admin} text={text} />
    </SettingsCard>
  );
}
