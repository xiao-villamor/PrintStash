import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { writeEnergyBinding, type ProbeAccepted, type SensorRead } from "@/lib/api/energy";
import { ApiError } from "@/lib/errors";
import { parseApiInstant } from "@/lib/format";
import { useI18n } from "@/lib/i18n";
import { queryKeys } from "@/lib/query-client";
import { EnergyDiagnostic, EnergyError, EnergyStatus } from "./feedback";
import { energyDate, readingValue } from "./presentation";
import { energyKeys, energyProbeOptions, probeExpired } from "./queries";

function useProbeResult(scope: string, connection: number, probe: ProbeAccepted) {
  const [elapsed, setElapsed] = useState(() => probeExpired(probe));
  const result = useQuery({ ...energyProbeOptions(scope, connection, probe), enabled: !elapsed });
  const expiry = result.data?.expires_at ?? probe.expires_at;
  useEffect(() => {
    const acceptedAt = parseApiInstant(probe.expires_at)?.getTime() ?? 0;
    const expiresAt = Math.min(acceptedAt, parseApiInstant(expiry)?.getTime() ?? 0);
    const timer = window.setTimeout(() => setElapsed(true), Math.max(0, expiresAt - Date.now()));
    return () => window.clearTimeout(timer);
  }, [expiry, probe.expires_at]);
  return { result, elapsed, expiry };
}

export function SensorDiscovery({
  scope,
  connection,
  probe,
  select,
}: {
  scope: string;
  connection: number;
  probe: ProbeAccepted;
  select: (sensor: SensorRead) => void;
}) {
  const { t } = useI18n();
  const [filter, setFilter] = useState("");
  const { result, elapsed } = useProbeResult(scope, connection, probe);
  const candidates = result.data?.sensors ?? [];
  const needle = filter.trim().toLowerCase();
  const matches = candidates.filter(
    (sensor) =>
      sensor.entity_id.toLowerCase().includes(needle) ||
      sensor.name?.toLowerCase().includes(needle),
  );
  if (elapsed)
    return (
      <p role="status" className="text-sm">
        {t("energy.expired")}
      </p>
    );
  if (result.isError)
    return <EnergyError error={result.error} retry={() => void result.refetch()} />;
  if (result.isPending || result.data.health === "checking")
    return (
      <p role="status" className="text-sm">
        {t("energy.testing")}
      </p>
    );
  return (
    <div className="space-y-2 rounded-lg border border-border p-3">
      <EnergyDiagnostic code={result.data.error_code} />
      {candidates.length > 0 && (
        <FormField label={t("energy.filterSensors")}>
          <Input type="search" value={filter} onChange={(event) => setFilter(event.target.value)} />
        </FormField>
      )}
      {matches.length === 0 && (
        <p className="text-sm text-muted-foreground">{t("energy.noSensors")}</p>
      )}
      <ul className="max-h-40 divide-y divide-border overflow-auto">
        {matches.map((sensor) => (
          <li key={sensor.entity_id}>
            <Button
              variant="ghost"
              type="button"
              className="h-auto w-full justify-start whitespace-normal text-left break-all"
              onClick={() => select(sensor)}
            >
              {sensor.name ? `${sensor.name} · ` : ""}
              {sensor.entity_id} · {sensor.unit}
            </Button>
          </li>
        ))}
      </ul>
    </div>
  );
}

export function BindingEvidence({
  scope,
  connection,
  printer,
  previousId,
  probe,
  estimated,
  edit,
  close,
}: {
  scope: string;
  connection: number;
  printer: number;
  previousId: number | null;
  probe: ProbeAccepted;
  estimated: boolean;
  edit: () => void;
  close: () => void;
}) {
  const { t, locale } = useI18n();
  const client = useQueryClient();
  const { result, elapsed, expiry } = useProbeResult(scope, connection, probe);
  const [confirmed, setConfirmed] = useState(false);
  const command = useMutation({
    mutationFn: (immediate: boolean) =>
      writeEnergyBinding(printer, { probe_id: probe.probe_id, previous_id: previousId, immediate }),
    onSettled: () => {
      void Promise.all([
        client.invalidateQueries({ queryKey: energyKeys.binding(scope, printer) }),
        client.invalidateQueries({ queryKey: energyKeys.meter(scope, printer) }),
        client.invalidateQueries({ queryKey: queryKeys.fleetSummary }),
      ]);
    },
  });
  const outcome = result.isSuccess ? result.data : null;
  const expired = elapsed || probeExpired(probe) || probeExpired({ expires_at: expiry });
  const eligible =
    !expired && outcome?.bindable && outcome.health === "connected" && outcome.sensors.length > 0;
  const activePrint =
    command.error instanceof ApiError && command.error.code === "energy_print_in_progress";
  const save = (immediate: boolean) => {
    if (eligible && confirmed && !probeExpired(probe) && !probeExpired({ expires_at: expiry }))
      command.mutate(immediate, { onSuccess: close });
  };

  return (
    <div className="space-y-3 rounded-lg border border-border p-3">
      {expired ? (
        <p role="status" className="text-sm">
          {t("energy.expired")}
        </p>
      ) : (
        <>
          {result.isError && (
            <EnergyError error={result.error} retry={() => void result.refetch()} />
          )}
          {(result.isPending || outcome?.health === "checking") && (
            <p role="status" className="text-sm">
              {t("energy.testing")}
            </p>
          )}
          {outcome && outcome.health !== "checking" && (
            <>
              <EnergyStatus health={outcome.health} />
              <EnergyDiagnostic code={outcome.error_code} />
              {outcome.sensors.length === 0 && <p className="text-sm">{t("energy.noSample")}</p>}
              {outcome.sensors.map((sensor) => (
                <div key={sensor.entity_id} className="text-sm">
                  <p className="break-all font-medium">
                    {sensor.name ? `${sensor.name} · ` : ""}
                    {sensor.entity_id}
                  </p>
                  <p>
                    {t(`energy.value.${sensor.quantity}`, {
                      value: readingValue(sensor.quantity, sensor.value),
                    })}
                    {" · "}
                    {t("energy.sourceUnit", { unit: sensor.unit })}
                  </p>
                  <p className="text-xs text-muted-foreground">
                    {energyDate(sensor.observed_at, locale)}
                    {!sensor.verified_time && ` · ${t("energy.unverifiedTime")}`}
                  </p>
                </div>
              ))}
              {!eligible && outcome.sensors.length > 0 && (
                <p className="text-sm">{t("energy.noBindableSample")}</p>
              )}
              {eligible && (
                <>
                  <p className="text-xs text-muted-foreground">
                    {t(
                      estimated || !outcome.sensors.some((sensor) => sensor.quantity === "energy")
                        ? "energy.estimatedSource"
                        : "energy.measuredSource",
                    )}
                    {" · "}
                    {t("energy.expires", { date: energyDate(expiry, locale) ?? "" })}
                  </p>
                  <label className="flex items-start gap-2 text-sm">
                    <Checkbox
                      checked={confirmed}
                      onChange={setConfirmed}
                      ariaLabel={t("energy.confirmSample")}
                      disabled={command.isPending}
                    />
                    {t("energy.confirmSample")}
                  </label>
                </>
              )}
            </>
          )}
        </>
      )}
      {command.isError && <EnergyError error={command.error} />}
      <div className="flex flex-wrap justify-end gap-2">
        <Button type="button" variant="outline" disabled={command.isPending} onClick={edit}>
          {t("energy.editSelection")}
        </Button>
        {eligible && !command.isError && (
          <Button
            type="button"
            disabled={!confirmed || command.isPending}
            onClick={() => save(false)}
          >
            {t(command.isPending ? "energy.saving" : "energy.saveBinding")}
          </Button>
        )}
        {eligible && activePrint && (
          <Button
            type="button"
            disabled={!confirmed || command.isPending}
            onClick={() => save(true)}
          >
            {t("energy.replaceNow")}
          </Button>
        )}
      </div>
    </div>
  );
}
