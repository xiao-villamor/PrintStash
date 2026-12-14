import { useEffect, useId, useState } from "react";
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FormField } from "@/components/ui/form-field";
import { inputClasses } from "@/components/ui/input";
import {
  deleteEnergyBinding,
  readEnergyProbe,
  requestEnergyProbe,
  writeEnergyBinding,
  type ConnectionRead,
  type ProbeAccepted,
  type ProbeRead,
} from "@/lib/api/energy";
import { useAuth } from "@/lib/auth-context";
import { ApiError } from "@/lib/errors";
import { useI18n } from "@/lib/i18n";
import { queryKeys } from "@/lib/query-client";
import { getSessionVersion } from "@/lib/session-transport";
import { BindingEditor } from "./binding-editor";
import { EnergyDiagnostic, EnergyError } from "./feedback";
import { energyError, providerLabel, readingValue } from "./presentation";
import {
  energyBindingOptions,
  energyConnectionsOptions,
  energyKeys,
  energyProbeOptions,
  probeExpired,
} from "./queries";

/** Applies the chosen outlet; the printer's Save changes runs it. */
export type OutletCommit = () => Promise<void>;

type Draft =
  | { kind: "remove" }
  | { kind: "assign"; connection: ConnectionRead; probe: ProbeAccepted };

const PROBE_POLLS = 20;

/**
 * The printer's outlet as a section of its quick connection editor.
 *
 * The outlet is a plain list. Picking a Shelly outlet tests it at once and
 * shows its live reading; the editor's Save changes then assigns it through
 * `onChange`'s commit, after the printer itself is saved. A Home Assistant or
 * Tasmota connection still needs a sensor or topic, so picking one opens the
 * full assignment dialog. Assignments are superuser-only on the server, so
 * other users see nothing.
 */
export function PrinterOutletSettings({
  printerId,
  onChange,
}: {
  printerId: number;
  onChange: (commit: OutletCommit | null) => void;
}) {
  const { t } = useI18n();
  const { user } = useAuth();
  const headingId = useId();
  if (!user?.is_superuser) return null;
  const scope = `${user.id}:${getSessionVersion()}`;
  return (
    <section aria-labelledby={headingId} className="mt-4 space-y-3 border-t border-border pt-4">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h2 id={headingId} className="text-sm font-semibold">
          {t("energy.powerSection")}
        </h2>
        <span className="text-xs text-muted-foreground">{t("energy.powerSectionHint")}</span>
      </div>
      <OutletSelect key={scope} scope={scope} printer={printerId} onChange={onChange} />
    </section>
  );
}

function OutletSelect({
  scope,
  printer,
  onChange,
}: {
  scope: string;
  printer: number;
  onChange: (commit: OutletCommit | null) => void;
}) {
  const { t } = useI18n();
  const client = useQueryClient();
  const fieldId = useId();
  const binding = useQuery(energyBindingOptions(scope, printer));
  const connections = useInfiniteQuery(energyConnectionsOptions(scope));
  const [selected, setSelected] = useState<string | null>(null);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [dialog, setDialog] = useState<ConnectionRead | null>(null);
  const current = binding.isSuccess ? binding.data : null;
  const items = (connections.data?.pages.flatMap((page) => page.items) ?? []).filter(
    (item) =>
      item.id === current?.connection_id || (item.health !== "paused" && item.health !== "retired"),
  );
  const test = useMutation({
    mutationFn: (connection: ConnectionRead) =>
      requestEnergyProbe(connection.id, shellyProbe(connection)),
    onSuccess: (probe, connection) => setDraft({ kind: "assign", connection, probe }),
  });

  useEffect(() => {
    if (draft === null) {
      onChange(null);
      return;
    }
    // Closing the editor drops an unsaved choice.
    const release = () => onChange(null);
    const previous = current?.id ?? null;
    onChange(async () => {
      try {
        if (draft.kind === "remove") {
          if (previous !== null) await deleteEnergyBinding(printer, previous);
        } else {
          const probe = probeExpired(draft.probe)
            ? await requestEnergyProbe(draft.connection.id, shellyProbe(draft.connection))
            : draft.probe;
          const outcome = await settledProbe(draft.connection.id, probe);
          if (!usable(outcome)) throw new Error(t("energy.noBindableSample"));
          await writeEnergyBinding(printer, {
            probe_id: probe.probe_id,
            previous_id: previous,
            immediate: false,
          });
        }
      } catch (error) {
        throw error instanceof ApiError ? new Error(t(energyError(error))) : error;
      }
      setSelected(null);
      setDraft(null);
      await Promise.all([
        client.invalidateQueries({ queryKey: energyKeys.binding(scope, printer) }),
        client.invalidateQueries({ queryKey: energyKeys.meter(scope, printer) }),
        client.invalidateQueries({ queryKey: queryKeys.fleetSummary }),
      ]);
    });
    return release;
  }, [client, current?.id, draft, onChange, printer, scope, t]);

  function choose(value: string) {
    test.reset();
    setDraft(null);
    const connection = items.find((item) => String(item.id) === value);
    if (value === String(current?.connection_id ?? "")) {
      setSelected(null);
    } else if (value === "") {
      setSelected("");
      setDraft({ kind: "remove" });
    } else if (connection?.provider === "shelly") {
      setSelected(value);
      test.mutate(connection);
    } else if (connection) {
      // Sensors and topics need choosing, which the dialog owns.
      setSelected(null);
      setDialog(connection);
    }
  }

  const value = selected ?? String(current?.connection_id ?? "");
  const unlisted = current && !items.some((item) => item.id === current.connection_id);
  return (
    <div className="min-w-0 space-y-2">
      <FormField label={t("energy.outletSection")} htmlFor={fieldId}>
        <select
          id={fieldId}
          className={inputClasses}
          value={value}
          disabled={!binding.isSuccess || connections.isPending}
          aria-describedby={`${fieldId}-hint`}
          onChange={(event) => choose(event.target.value)}
        >
          <option value="">{t("energy.noOutletOption")}</option>
          {unlisted && <option value={current.connection_id}>{current.physical_id}</option>}
          {items.map((item) => (
            <option key={item.id} value={item.id}>
              {item.name} · {t(providerLabel(item.provider))}
              {item.provider === "shelly" ? "" : "…"}
            </option>
          ))}
        </select>
      </FormField>
      <div id={`${fieldId}-hint`} className="max-w-prose text-xs text-muted-foreground">
        {binding.isError ? (
          <EnergyError error={binding.error} retry={() => void binding.refetch()} />
        ) : test.isPending ? (
          <p role="status">{t("energy.testing")}</p>
        ) : test.isError ? (
          <EnergyError error={test.error} />
        ) : draft?.kind === "assign" ? (
          <ProbeHint scope={scope} connection={draft.connection.id} probe={draft.probe} />
        ) : draft?.kind === "remove" ? (
          <p>{t("energy.removeOnSave")}</p>
        ) : (
          <p>
            {current
              ? t(
                  current.derived || !current.energy_entity
                    ? "energy.estimatedSource"
                    : "energy.measuredSource",
                )
              : t("energy.outletHintNone")}
          </p>
        )}
      </div>
      {dialog && (
        <BindingEditor
          scope={scope}
          printer={printer}
          initial={current}
          connectionId={dialog.id}
          close={() => setDialog(null)}
        />
      )}
    </div>
  );
}

/** The live reading of the outlet just picked, before it is saved. */
function ProbeHint({
  scope,
  connection,
  probe,
}: {
  scope: string;
  connection: number;
  probe: ProbeAccepted;
}) {
  const { t } = useI18n();
  const result = useQuery(energyProbeOptions(scope, connection, probe));
  if (result.isError) return <EnergyError error={result.error} />;
  const outcome = result.data;
  if (!outcome || outcome.health === "checking") return <p role="status">{t("energy.testing")}</p>;
  if (!usable(outcome)) {
    return (
      <div className="space-y-1">
        <EnergyDiagnostic code={outcome.error_code} />
        <p>{t("energy.noBindableSample")}</p>
      </div>
    );
  }
  const sensor = outcome.sensors.find((item) => item.quantity === "power") ?? outcome.sensors[0]!;
  return (
    <p role="status">
      {t("energy.readsNow", {
        reading: t(`energy.value.${sensor.quantity}`, {
          value: readingValue(sensor.quantity, sensor.value),
        }),
      })}
    </p>
  );
}

function shellyProbe(connection: ConnectionRead) {
  // One Shelly connection is one device; its first switch is the outlet.
  return {
    version: connection.version,
    physical_id: `shelly-${connection.id}-0`,
    output: 0,
    cadence_s: 30 as const,
    publication_s: 30,
    max_power_w: 3600,
  };
}

function usable(outcome: ProbeRead): boolean {
  return outcome.bindable && outcome.health === "connected" && outcome.sensors.length > 0;
}

async function settledProbe(connection: number, probe: ProbeAccepted): Promise<ProbeRead> {
  for (let attempt = 0; attempt < PROBE_POLLS; attempt += 1) {
    const outcome = await readEnergyProbe(connection, probe.probe_id);
    if (outcome.health !== "checking") return outcome;
    await new Promise((resolve) => window.setTimeout(resolve, 1000));
  }
  return readEnergyProbe(connection, probe.probe_id);
}
