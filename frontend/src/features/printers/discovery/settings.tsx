import { useId, useState } from "react";

import {
  SettingsCard,
  SettingsEmptyRow,
  SettingsNotice,
  SettingsSegmented,
  SettingsStatus,
  SettingsSwitch,
} from "@/components/settings-card";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Spinner } from "@/components/ui/spinner";
import type {
  DiscoveryCadence,
  DiscoveryDetector,
  DiscoveryMethod,
  DiscoverySettings,
  PrinterDiscovery,
  ProbeMode,
} from "@/lib/api/printer-discovery";
import { userMessage } from "@/lib/errors";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import { toast } from "@/lib/toast";

import { NetworkGuide } from "./network-guide";
import { useSaveDiscoverySettings, useStartDiscovery } from "./queries";
import { useLivePrinterDiscovery } from "./use-live-discovery";
import { RANGE_EXAMPLE, discoveryText as t } from "./text";

const MAX_RANGES = 4;
const CADENCES = ["hourly", "six_hours", "daily"] as const satisfies readonly DiscoveryCadence[];
const PROBE_MODES = ["off", "on_demand", "background"] as const satisfies readonly ProbeMode[];
const METHODS = [
  "bambu_announcements",
  "mdns",
  "elegoo_broadcast",
  "network_probe",
] as const satisfies readonly DiscoveryMethod[];

function DetectorStatus({ detector }: { detector: DiscoveryDetector | undefined }) {
  if (!detector) return <SettingsStatus>{t("detector.notYet")}</SettingsStatus>;
  if (detector.outcome === "ran")
    return <SettingsStatus tone="success">{t("detector.ran")}</SettingsStatus>;
  return (
    <SettingsStatus tone={detector.outcome === "failed" ? "danger" : undefined}>
      {t(`reason.${detector.reason}`)}
    </SettingsStatus>
  );
}

function DetectorsCard({ discovery }: { discovery: PrinterDiscovery }) {
  const start = useStartDiscovery();
  const searching = start.isPending || discovery.active_job_id !== null;
  const { ranges, probe_mode } = discovery.settings;
  const nothingToAsk =
    discovery.network_mode === "bridge" && (probe_mode === "off" || ranges.length === 0);
  return (
    <SettingsCard
      id="discovery-detectors"
      title={t("detectors")}
      description={
        discovery.network_mode === "bridge" ? (
          <>
            {t("networkBridge")} <NetworkGuide />
          </>
        ) : (
          t("networkLocal")
        )
      }
      action={
        <Button
          size="sm"
          variant="outline"
          type="button"
          loading={searching}
          disabled={nothingToAsk}
          onClick={() => start.mutate({})}
        >
          {t("searchNow")}
        </Button>
      }
    >
      {METHODS.map((method) => (
        <div key={method} className="settings-preference-row">
          <span className="text-sm">{t(`method.${method}`)}</span>
          <span className="justify-self-end">
            <DetectorStatus detector={discovery.detectors.find((item) => item.method === method)} />
          </span>
        </div>
      ))}
      {start.error && (
        <p role="alert" className="py-3 text-sm text-destructive">
          {userMessage(start.error)}
        </p>
      )}
    </SettingsCard>
  );
}

function RangesCard({
  discovery,
  pending,
  save,
}: {
  discovery: PrinterDiscovery;
  pending: boolean;
  save: (ranges: string[], done: () => void) => void;
}) {
  const { ranges } = discovery.settings;
  const [typed, setTyped] = useState("");
  return (
    <SettingsCard
      id="discovery-ranges"
      title={t("ranges")}
      description={
        discovery.own_range === null
          ? t("rangesHint")
          : t("rangesOwn", { range: discovery.own_range })
      }
    >
      {ranges.length === 0 && <SettingsEmptyRow>{t("rangesEmpty")}</SettingsEmptyRow>}
      {ranges.map((range) => (
        <div key={range} className="settings-preference-row">
          <span className="text-sm">{range}</span>
          <Button
            type="button"
            size="sm"
            variant="outline"
            className="justify-self-end"
            aria-label={t("removeRange", { range })}
            disabled={pending}
            onClick={() =>
              save(
                ranges.filter((item) => item !== range),
                () => {},
              )
            }
          >
            {uiText("Remove")}
          </Button>
        </div>
      ))}
      {ranges.length < MAX_RANGES && (
        <form
          className="flex max-w-md items-center gap-2 py-3"
          onSubmit={(event) => {
            event.preventDefault();
            save([...ranges, typed.trim()], () => setTyped(""));
          }}
        >
          <Input
            aria-label={t("range")}
            value={typed}
            onChange={(event) => setTyped(event.target.value)}
            placeholder={discovery.suggested_range ?? RANGE_EXAMPLE}
            maxLength={18}
            className="min-w-0 flex-1"
          />
          <Button type="submit" variant="outline" disabled={pending || typed.trim() === ""}>
            {uiText("Add")}
          </Button>
        </form>
      )}
    </SettingsCard>
  );
}

function Choices({ discovery }: { discovery: PrinterDiscovery }) {
  const backgroundHint = useId();
  const command = useSaveDiscoverySettings();
  const { settings } = discovery;
  const save = (change: Partial<DiscoverySettings>, done?: () => void) =>
    command.mutate(
      { ...settings, ...change },
      {
        onSuccess: () => {
          toast.success(uiText("Saved."));
          done?.();
        },
      },
    );
  return (
    <>
      {command.error && (
        <SettingsNotice tone="danger" role="alert">
          {userMessage(command.error)}
        </SettingsNotice>
      )}
      <SettingsCard id="discovery-schedule" title={t("schedule")}>
        <div className="settings-preference-row">
          <div>
            <p className="text-sm font-medium">{t("background")}</p>
            <p id={backgroundHint} className="text-sm text-muted-foreground">
              {t("backgroundHint")}
            </p>
          </div>
          <SettingsSwitch
            checked={settings.background_enabled}
            onChange={(background_enabled) => save({ background_enabled })}
            label={t("background")}
            descriptionId={backgroundHint}
            disabled={command.isPending}
          />
        </div>
        <div className="settings-preference-row">
          <p className="text-sm font-medium">{t("cadence")}</p>
          <SettingsSegmented
            label={t("cadence")}
            value={settings.cadence}
            options={CADENCES.map((value) => ({ value, label: t(`cadence.${value}`) }))}
            onChange={(cadence) => save({ cadence })}
            disabled={command.isPending || !settings.background_enabled}
          />
        </div>
        <div className="settings-preference-row">
          <div>
            <p className="text-sm font-medium">{t("probe")}</p>
            <p className="text-sm text-muted-foreground">{t("probeHint")}</p>
          </div>
          <SettingsSegmented
            label={t("probe")}
            value={settings.probe_mode}
            options={PROBE_MODES.map((value) => ({ value, label: t(`probe.${value}`) }))}
            onChange={(probe_mode) => save({ probe_mode })}
            disabled={command.isPending}
          />
        </div>
      </SettingsCard>
      <RangesCard
        discovery={discovery}
        pending={command.isPending}
        save={(ranges, done) => save({ ranges }, done)}
      />
    </>
  );
}

/** Settings → Printer discovery: when to look, where, and which ways work here. */
export function PrinterDiscoverySettings() {
  useUiLocale();
  const discovery = useLivePrinterDiscovery();
  if (discovery.isPending) return <Spinner label={t("loading")} />;
  if (!discovery.data)
    return (
      <SettingsNotice
        tone="danger"
        role="alert"
        action={
          <Button
            size="sm"
            variant="outline"
            loading={discovery.isFetching}
            onClick={() => void discovery.refetch()}
          >
            {uiText("Retry")}
          </Button>
        }
      >
        {t("loadFailed")}
      </SettingsNotice>
    );
  if (discovery.data.network_mode === "off")
    return (
      <SettingsNotice tone="info">
        {t("turnedOff", { setting: "VAULT_PRINTER_DISCOVERY_NETWORK" })}
      </SettingsNotice>
    );
  return (
    <div className="settings-grouped">
      <DetectorsCard discovery={discovery.data} />
      <Choices discovery={discovery.data} />
    </div>
  );
}
