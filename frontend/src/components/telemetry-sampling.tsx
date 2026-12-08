import { useId, useState } from "react";
import { useQuery } from "@tanstack/react-query";

import { SettingsCard, SettingsNotice } from "@/components/settings-card";
import { Button } from "@/components/ui/button";
import { RadioOption } from "@/components/ui/radio-option";
import { Switch } from "@/components/ui/switch";
import {
  TELEMETRY_INTERVALS,
  type TelemetryInterval,
  type TelemetrySampling,
  type TelemetrySamplingChoice,
} from "@/lib/api/analytics";
import { uiText } from "@/lib/locale";
import {
  telemetrySamplingOptions,
  useSaveTelemetrySampling,
} from "@/lib/queries/settings-telemetry-sampling";

const INTERVAL_COPY = {
  "5s": { label: "telemetrySampling.every5", hint: "telemetrySampling.hint5" },
  "15s": { label: "telemetrySampling.every15", hint: "telemetrySampling.hint15" },
  "30s": { label: "telemetrySampling.every30", hint: "telemetrySampling.hint30" },
  "60s": { label: "telemetrySampling.every60", hint: "telemetrySampling.hint60" },
} as const satisfies Record<TelemetryInterval, { label: string; hint: string }>;

/** The on/off switch and interval choice shared by first-run setup and Settings. */
export function TelemetrySamplingFields({
  value,
  onChange,
  disabled = false,
}: {
  value: TelemetrySamplingChoice;
  onChange: (value: TelemetrySamplingChoice) => void;
  disabled?: boolean;
}) {
  const group = useId();
  const descriptionId = useId();
  const label = uiText("telemetrySampling.record");
  return (
    <div className="space-y-3">
      <div className="flex items-start justify-between gap-4">
        <div className="min-w-0 text-sm">
          <p className="font-medium text-foreground">{label}</p>
          <p id={descriptionId} className="mt-0.5 text-muted-foreground">
            {uiText("telemetrySampling.recordHelp")}
          </p>
        </div>
        <Switch
          checked={value.enabled}
          onChange={(enabled) => onChange({ ...value, enabled })}
          label={label}
          descriptionId={descriptionId}
          disabled={disabled}
          stateLabels={{ on: uiText("On"), off: uiText("Off") }}
        />
      </div>
      <fieldset disabled={disabled || !value.enabled} className="min-w-0">
        <legend className="mb-1.5 text-sm font-medium">{uiText("telemetrySampling.every")}</legend>
        <div className="grid gap-1 sm:grid-cols-2">
          {TELEMETRY_INTERVALS.map((interval) => (
            <RadioOption
              key={interval}
              name={group}
              value={interval}
              checked={value.interval === interval}
              onChange={() => onChange({ ...value, interval })}
            >
              <span className="block font-medium">{uiText(INTERVAL_COPY[interval].label)}</span>
              <span className="block text-xs text-muted-foreground">
                {uiText(INTERVAL_COPY[interval].hint)}
              </span>
            </RadioOption>
          ))}
        </div>
      </fieldset>
    </div>
  );
}

/** Explains a saved choice that cannot take effect on this deployment yet. */
export function TelemetryUnavailableNotice({ sampling }: { sampling: TelemetrySampling }) {
  if (sampling.available) return null;
  return <SettingsNotice tone="info">{uiText("telemetrySampling.unavailable")}</SettingsNotice>;
}

function sourceLabel(source: TelemetrySampling["source"]) {
  if (source === "settings") return uiText("telemetryRetention.sourceSettings");
  if (source === "environment") return uiText("telemetryRetention.sourceEnvironment");
  return uiText("telemetryRetention.sourceDefault");
}

export function TelemetrySamplingSettingsCard() {
  const sampling = useQuery(telemetrySamplingOptions());
  const save = useSaveTelemetrySampling();
  const [draft, setDraft] = useState<TelemetrySamplingChoice | null>(null);
  const current = sampling.data;
  const value = draft ?? current;
  const changed =
    current && draft && (draft.enabled !== current.enabled || draft.interval !== current.interval);

  return (
    <SettingsCard
      id="telemetry-sampling"
      title={uiText("telemetrySampling.title")}
      description={uiText("telemetrySampling.description")}
    >
      {sampling.isPending && (
        <p className="settings-preference-row">{uiText("telemetrySampling.loading")}</p>
      )}
      {sampling.isError && (
        <div className="settings-preference-row" role="alert">
          <span>{uiText("telemetrySampling.loadFailed")}</span>
          <Button size="sm" variant="outline" onClick={() => void sampling.refetch()}>
            {uiText("Retry")}
          </Button>
        </div>
      )}
      {current && value && (
        <form
          className="space-y-3 py-3"
          onSubmit={(event) => {
            event.preventDefault();
            if (!draft || !changed) return;
            save.mutate(draft, { onSuccess: () => setDraft(null) });
          }}
        >
          <TelemetryUnavailableNotice sampling={current} />
          <TelemetrySamplingFields
            value={{ enabled: value.enabled, interval: value.interval }}
            onChange={setDraft}
            disabled={save.isPending}
          />
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="text-xs text-muted-foreground" role="status">
              {uiText("telemetrySampling.source", { source: sourceLabel(current.source) })}
            </span>
            <Button size="sm" type="submit" disabled={!changed} loading={save.isPending}>
              {uiText("Save")}
            </Button>
          </div>
          {save.isError && (
            <p className="text-sm text-destructive" role="alert">
              {uiText("telemetrySampling.saveFailed")}
            </p>
          )}
        </form>
      )}
    </SettingsCard>
  );
}
