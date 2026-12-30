import { useId, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { SettingsCard } from "@/components/settings-card";
import { SETTINGS_FIELD } from "@/components/settings-controls";
import { Button } from "@/components/ui/button";
import { ConfirmModal } from "@/components/ui/confirm-modal";
import {
  getTelemetryRetention,
  saveTelemetryRetention,
  type TelemetryRetention,
  type TelemetryRetentionSelection,
  type TelemetryRetentionSettings,
} from "@/lib/api/analytics";
import { parseApiError } from "@/lib/errors";
import { uiText } from "@/lib/locale";
import { cn } from "@/lib/utils";

const retentionKey = ["analytics", "telemetry-retention"] as const;

function formatRetention(retention: TelemetryRetention) {
  return retention.mode === "forever"
    ? uiText("telemetryRetention.forever")
    : uiText("telemetryRetention.days", { count: retention.days });
}

function isReduction(current: TelemetryRetention, selected: TelemetryRetention) {
  return selected.mode === "days" && (current.mode === "forever" || selected.days < current.days);
}

export function TelemetryRetentionSettingsCard() {
  const client = useQueryClient();
  const modeId = useId();
  const daysId = useId();
  const [modeDraft, setModeDraft] = useState<TelemetryRetentionSelection["mode"] | null>(null);
  const [daysDraft, setDaysDraft] = useState<string | null>(null);
  const [confirmation, setConfirmation] = useState<{
    selection: TelemetryRetentionSelection;
    expected: TelemetryRetentionSettings;
  } | null>(null);

  const policy = useQuery({
    queryKey: retentionKey,
    queryFn: ({ signal }) => getTelemetryRetention(signal),
    retry: false,
  });
  const save = useMutation({
    mutationFn: ({
      selection,
      expected,
      confirmed,
    }: {
      selection: TelemetryRetentionSelection;
      expected: TelemetryRetentionSettings;
      confirmed: boolean;
    }) => saveTelemetryRetention(selection, expected, confirmed),
    onSuccess: (updated) => {
      client.setQueryData(retentionKey, updated);
      setModeDraft(null);
      setDaysDraft(null);
      setConfirmation(null);
    },
    onError: (error) => {
      setConfirmation(null);
      if (parseApiError(error).status === 409) void policy.refetch();
    },
  });
  const current = policy.data;
  const mode = modeDraft ?? current?.selection.mode ?? "inherit";
  const initialDays = current?.effective.mode === "days" ? String(current.effective.days) : "90";
  const days = daysDraft ?? initialDays;
  const numericDays = Number(days);
  const valid =
    mode !== "days" || (Number.isInteger(numericDays) && numericDays >= 1 && numericDays <= 3650);
  const selection: TelemetryRetentionSelection =
    mode === "days" ? { mode, days: numericDays } : { mode };
  const changed =
    current &&
    (selection.mode !== current.selection.mode ||
      (selection.mode === "days" &&
        current.selection.mode === "days" &&
        selection.days !== current.selection.days));

  function submit() {
    if (!current || !valid || !changed) return;
    const expected = current;
    const next = selection.mode === "inherit" ? expected.inherited : selection;
    if (isReduction(expected.effective, next)) {
      setConfirmation({ selection, expected });
      return;
    }
    save.mutate({ selection, expected, confirmed: false });
  }

  return (
    <SettingsCard
      id="telemetry-retention"
      title={uiText("telemetryRetention.title")}
      description={uiText("telemetryRetention.description")}
    >
      {policy.isPending && (
        <p className="settings-preference-row">{uiText("telemetryRetention.loading")}</p>
      )}
      {policy.isError && (
        <div className="settings-preference-row" role="alert">
          <span>{uiText("telemetryRetention.loadFailed")}</span>
          <Button size="sm" variant="outline" onClick={() => void policy.refetch()}>
            {uiText("Retry")}
          </Button>
        </div>
      )}
      {current && (
        <form
          onSubmit={(event) => {
            event.preventDefault();
            submit();
          }}
        >
          <div className="settings-preference-row">
            <label htmlFor={modeId}>
              {uiText("telemetryRetention.keep")}
              <span className="settings-row-hint" role="status">
                {uiText("telemetryRetention.effective", {
                  duration: formatRetention(current.effective),
                  source:
                    current.source === "settings"
                      ? uiText("telemetryRetention.sourceSettings")
                      : current.source === "environment"
                        ? uiText("telemetryRetention.sourceEnvironment")
                        : uiText("telemetryRetention.sourceDefault"),
                })}
              </span>
            </label>
            <div className="flex flex-wrap items-center gap-2 justify-self-end">
              <select
                id={modeId}
                className={cn(SETTINGS_FIELD, "w-auto max-w-full")}
                disabled={save.isPending}
                value={mode}
                onChange={(event) => {
                  const value = event.currentTarget.value;
                  if (value === "inherit" || value === "days" || value === "forever")
                    setModeDraft(value);
                }}
              >
                <option value="inherit">{uiText("Use the server's default")}</option>
                <option value="days">{uiText("telemetryRetention.fixedDays")}</option>
                <option value="forever">{uiText("telemetryRetention.forever")}</option>
              </select>
              {mode === "days" && (
                <div className="flex items-center gap-2">
                  <input
                    id={daysId}
                    type="number"
                    className={cn(SETTINGS_FIELD, "w-24")}
                    aria-invalid={!valid}
                    min={1}
                    max={3650}
                    step={1}
                    disabled={save.isPending}
                    value={days}
                    onChange={(event) => setDaysDraft(event.currentTarget.value)}
                  />
                  <label htmlFor={daysId}>{uiText("days")}</label>
                </div>
              )}
            </div>
          </div>
          <div className="settings-card-foot">
            <Button size="sm" type="submit" disabled={!valid || !changed || save.isPending}>
              {uiText("Save")}
            </Button>
          </div>
          {save.isError && (
            <p className="settings-preference-row" role="alert">
              {parseApiError(save.error).status === 409
                ? uiText("telemetryRetention.changed")
                : uiText("telemetryRetention.saveFailed")}
            </p>
          )}
        </form>
      )}
      <ConfirmModal
        open={confirmation !== null}
        onClose={() => setConfirmation(null)}
        onConfirm={() => {
          if (confirmation) save.mutate({ ...confirmation, confirmed: true });
        }}
        busy={save.isPending}
        title={uiText("telemetryRetention.confirmTitle")}
        description={uiText("telemetryRetention.confirmDescription")}
        confirmLabel={uiText("telemetryRetention.confirm")}
      />
    </SettingsCard>
  );
}
