import { useId, useState, type FormEvent } from "react";
import { useInfiniteQuery, useMutation } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Modal } from "@/components/ui/modal";
import {
  requestEnergyProbe,
  type BindingRead,
  type ConnectionRead,
  type ProbeAccepted,
  type ProbeRequest,
} from "@/lib/api/energy";
import { useI18n } from "@/lib/i18n";
import { EnergyError, EnergySelect } from "./feedback";
import { providerLabel } from "./presentation";
import { BindingEvidence, SensorDiscovery } from "./probe-results";
import { energyConnectionsOptions } from "./queries";

const cadences = [5, 15, 30, 60] as const;

export function BindingEditor({
  scope,
  printer,
  initial,
  connectionId,
  close,
}: {
  scope: string;
  printer: number;
  initial: BindingRead | null;
  /** Preselects a connection, as picking it from the outlet list does. */
  connectionId?: number;
  close: () => void;
}) {
  const { t } = useI18n();
  const connections = useInfiniteQuery(energyConnectionsOptions(scope));
  const [selectedId, setSelectedId] = useState(connectionId ?? initial?.connection_id ?? null);
  const items = (connections.data?.pages.flatMap((page) => page.items) ?? []).filter(
    (item) => item.health !== "paused" && item.health !== "retired",
  );
  const connection = items.find((item) => item.id === selectedId);

  return (
    <Modal open onClose={close} title={t(initial ? "energy.replaceBinding" : "energy.assign")}>
      {connections.isError && (
        <EnergyError error={connections.error} retry={() => void connections.refetch()} />
      )}
      {connections.isPending && <p role="status">{t("energy.loading")}</p>}
      {connections.isSuccess && (
        <div className="space-y-4">
          <EnergySelect
            label={t("energy.connection")}
            value={connection?.id ?? ""}
            onChange={(event) => setSelectedId(Number(event.target.value) || null)}
          >
            <option value="">{t("energy.chooseConnection")}</option>
            {items.map((item) => (
              <option key={item.id} value={item.id}>
                {item.name} · {t(providerLabel(item.provider))}
              </option>
            ))}
          </EnergySelect>
          {items.length === 0 && (
            <p className="text-sm text-muted-foreground">{t("energy.noAvailableConnections")}</p>
          )}
          {connections.hasNextPage && (
            <Button
              size="sm"
              variant="outline"
              disabled={connections.isFetching}
              onClick={() => void connections.fetchNextPage()}
            >
              {t("energy.loadMore")}
            </Button>
          )}
          {connection && (
            <ChannelEditor
              key={connection.id}
              connection={connection}
              initial={initial?.connection_id === connection.id ? initial : null}
              scope={scope}
              printer={printer}
              previousId={initial?.id ?? null}
              close={close}
            />
          )}
        </div>
      )}
    </Modal>
  );
}

function ChannelEditor({
  connection,
  initial,
  scope,
  printer,
  previousId,
  close,
}: {
  connection: ConnectionRead;
  initial: BindingRead | null;
  scope: string;
  printer: number;
  previousId: number | null;
  close: () => void;
}) {
  const { t } = useI18n();
  const [energyEntity, setEnergyEntity] = useState(initial?.energy_entity ?? "");
  const [powerEntity, setPowerEntity] = useState(initial?.power_entity ?? "");
  const [confirmedTotal, setConfirmedTotal] = useState(false);
  const [derived, setDerived] = useState(initial?.derived ?? false);
  const [discovery, setDiscovery] = useState<ProbeAccepted | null>(null);
  const [evidence, setEvidence] = useState<{ probe: ProbeAccepted; estimated: boolean } | null>(
    null,
  );
  const [invalid, setInvalid] = useState(false);
  const [samplingOpen, setSamplingOpen] = useState(false);
  const samplingId = useId();
  const ha = connection.provider === "home_assistant";
  const discover = useMutation({
    mutationFn: () => requestEnergyProbe(connection.id, { version: connection.version }),
    onSuccess: setDiscovery,
  });
  const test = useMutation({
    mutationFn: (selection: Parameters<typeof requestEnergyProbe>[1]) =>
      requestEnergyProbe(connection.id, selection),
    onSuccess: (probe, selection) =>
      setEvidence({
        probe,
        estimated: !!selection.derived || (ha && !selection.energy_entity),
      }),
  });
  const locked = test.isPending || evidence !== null;

  function selectEnergy(entity: string) {
    if (entity === energyEntity) return;
    setEnergyEntity(entity);
    setConfirmedTotal(false);
    setDerived(false);
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (locked) return;
    const data = new FormData(event.currentTarget);
    const energy = energyEntity.trim();
    const power = powerEntity.trim();
    if (ha && ((!energy && !power) || (energy && energy === power))) {
      setInvalid(true);
      return;
    }
    setInvalid(false);
    const selection: ProbeRequest = {
      version: connection.version,
      physical_id: String(data.get("physical") ?? "").trim(),
      cadence_s: cadences.find((value) => value === Number(data.get("cadence"))) ?? 30,
      publication_s: Number(data.get("publication")),
      max_power_w: Number(data.get("maxPower")),
    };
    if (ha) {
      if (energy) {
        selection.energy_entity = energy;
        selection.confirmed_total = confirmedTotal;
        selection.derived = derived;
      }
      if (power) selection.power_entity = power;
    } else {
      if (connection.provider === "tasmota")
        selection.topic = String(data.get("topic") ?? "").trim();
      else selection.output = Number(data.get("output"));
    }
    test.mutate(selection);
  }

  return (
    <div className="space-y-4">
      {ha && (
        <div className="space-y-2">
          <Button
            size="sm"
            variant="outline"
            disabled={locked || discover.isPending}
            onClick={() => {
              setDiscovery(null);
              discover.mutate();
            }}
          >
            {t(discover.isPending ? "energy.testing" : "energy.discover")}
          </Button>
          {discover.isError && <EnergyError error={discover.error} />}
          {discovery && !locked && (
            <SensorDiscovery
              key={discovery.probe_id}
              scope={scope}
              connection={connection.id}
              probe={discovery}
              select={(sensor) => {
                if (sensor.quantity === "energy") selectEnergy(sensor.entity_id);
                else setPowerEntity(sensor.entity_id);
              }}
            />
          )}
        </div>
      )}
      <form className="space-y-3" onSubmit={(event) => submit(event)}>
        <fieldset disabled={locked} className="grid gap-3">
          <FormField label={t("energy.physicalId")} hint={t("energy.physicalHint")}>
            <Input
              required
              maxLength={160}
              name="physical"
              defaultValue={initial?.physical_id}
              pattern=".*\S.*"
            />
          </FormField>
          {ha ? (
            <>
              <div className="grid gap-3 sm:grid-cols-2">
                <FormField label={t("energy.energySensor")}>
                  <Input
                    value={energyEntity}
                    onChange={(event) => selectEnergy(event.target.value)}
                    maxLength={255}
                    pattern="sensor\.[a-z0-9_]+"
                  />
                </FormField>
                <FormField label={t("energy.powerSensor")}>
                  <Input
                    value={powerEntity}
                    onChange={(event) => setPowerEntity(event.target.value)}
                    maxLength={255}
                    pattern="sensor\.[a-z0-9_]+"
                  />
                </FormField>
              </div>
              <p className="text-xs text-muted-foreground">{t("energy.sensorHint")}</p>
              {energyEntity.trim() && (
                <>
                  <label className="flex items-start gap-2 text-sm">
                    <Checkbox
                      checked={confirmedTotal}
                      onChange={setConfirmedTotal}
                      ariaLabel={t("energy.totalConfirmation")}
                    />
                    {t("energy.totalConfirmation")}
                  </label>
                  <label className="flex items-start gap-2 text-sm">
                    <Checkbox
                      checked={derived}
                      onChange={setDerived}
                      ariaLabel={t("energy.derived")}
                    />
                    {t("energy.derived")}
                  </label>
                </>
              )}
            </>
          ) : connection.provider === "tasmota" ? (
            <FormField label={t("energy.mqttTopic")} hint={t("energy.mqttExample")}>
              <Input
                name="topic"
                required
                maxLength={76}
                pattern="tele/[a-zA-Z0-9_\-]{1,64}/SENSOR"
              />
            </FormField>
          ) : (
            <FormField label={t("energy.output")}>
              <Input name="output" type="number" min={0} max={31} step={1} required />
            </FormField>
          )}
          <div>
            <Button
              type="button"
              variant="ghost"
              size="sm"
              aria-controls={samplingId}
              aria-expanded={samplingOpen}
              onClick={() => setSamplingOpen((open) => !open)}
            >
              {t("energy.sampling")}
            </Button>
            <div id={samplingId} hidden={!samplingOpen}>
              <div className="mt-2 grid gap-3 sm:grid-cols-3">
                <EnergySelect
                  name="cadence"
                  label={t("energy.cadence")}
                  defaultValue={initial?.cadence_s ?? 30}
                >
                  {cadences.map((value) => (
                    <option key={value} value={value}>
                      {value}
                    </option>
                  ))}
                </EnergySelect>
                <FormField label={t("energy.publication")}>
                  <Input
                    name="publication"
                    onInvalid={() => setSamplingOpen(true)}
                    type="number"
                    min={1}
                    max={3600}
                    required
                    defaultValue={initial?.publication_s ?? 30}
                  />
                </FormField>
                <FormField label={t("energy.maxPower")}>
                  <Input
                    name="maxPower"
                    onInvalid={() => setSamplingOpen(true)}
                    type="number"
                    min={1}
                    max={100000}
                    required
                    defaultValue={initial?.max_power_w ?? 3600}
                  />
                </FormField>
              </div>
            </div>
          </div>
          {invalid && (
            <p role="alert" className="text-sm text-destructive">
              {t("energy.chooseSensors")}
            </p>
          )}
          {test.isError && <EnergyError error={test.error} />}
          <div className="flex justify-end">
            <Button type="submit">
              {t(test.isPending ? "energy.testing" : "energy.testReading")}
            </Button>
          </div>
        </fieldset>
      </form>
      {evidence && (
        <BindingEvidence
          key={evidence.probe.probe_id}
          scope={scope}
          printer={printer}
          connection={connection.id}
          previousId={previousId}
          probe={evidence.probe}
          estimated={evidence.estimated}
          edit={() => setEvidence(null)}
          close={close}
        />
      )}
    </div>
  );
}
