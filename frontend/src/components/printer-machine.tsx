import { useState, type ReactNode } from "react";

import { MoonrakerSpoolReference } from "@/components/printer-material-observation";
import { stationSpoolReference } from "@/features/printers/spool-display";
import { Button } from "@/components/ui/button";
import type { useMachineSetup } from "@/features/printers/materials";
import { AmsCondition } from "@/features/printers/observed";
import {
  externalSpoolLabel,
  groupSlots,
  loadedSlotName,
  reportedSlots,
} from "@/features/printers/slot-banks";
import { formatNumber } from "@/lib/format";
import { knownUiText, uiText } from "@/lib/locale";
import { printerArtwork } from "@/lib/orca-printer-images";
import { usePrinterArtworkPreference } from "@/lib/printer-card-display";
import { providerLabel } from "@/lib/printer-providers";
import type { MaterialSlotRead, PrinterRead, PrinterSnapshot } from "@/types";

export function MachinePortrait({ printer }: { printer: PrinterRead }) {
  const choice = usePrinterArtworkPreference();
  if (choice === "off") return null;
  const fallback = printerArtwork(null).imageUrl;
  const model = printer.model_name || printer.detected_model;
  const url = printerArtwork(choice === "model" ? model : null).imageUrl;
  return <PortraitImage key={url} url={url} fallback={fallback} />;
}

function PortraitImage({ url, fallback }: { url: string; fallback: string }) {
  const [failed, setFailed] = useState(false);
  return (
    <div className="printer-machine-portrait" aria-hidden="true">
      <img
        src={failed ? fallback : url}
        alt=""
        referrerPolicy="no-referrer"
        onError={() => setFailed(true)}
      />
    </div>
  );
}

export function MachineIdentity({
  printer,
  status,
  nozzle,
  address,
  summary,
  children,
}: {
  printer: PrinterRead;
  status: ReactNode;
  nozzle: number | null | undefined;
  address?: ReactNode;
  summary?: { live: boolean; chamber?: number; cardPresent?: boolean; openSettings?: () => void };
  children?: ReactNode;
}) {
  const model = printer.model_name || printer.detected_model;
  return (
    <section
      className="printer-desk-section content-start"
      data-panel="machine"
      aria-label={uiText("Machine")}
    >
      <div className="printer-desk-heading">
        <h2>{uiText("Machine")}</h2>
        {summary && (
          <span className="inline-flex items-center gap-1.5">
            <span
              aria-hidden="true"
              className={`size-1.5 rounded-full ${summary.live ? "bg-success" : "bg-muted-foreground"}`}
            />
            {status}
          </span>
        )}
      </div>
      <div className="printer-machine-identity">
        <MachinePortrait printer={printer} />
        <div className="min-w-0 flex-1 basis-28">
          <div className="break-words text-sm font-semibold">
            {model ?? uiText("Model unknown")}
          </div>
          <div className="mt-1 text-xs text-muted-foreground">
            {providerLabel(printer) !== model && providerLabel(printer)}
            {summary && nozzle != null && (
              <>
                {providerLabel(printer) !== model && " · "}
                <span className="sr-only">{uiText("Nozzle")}</span>
                <span>{uiText("{value1} mm", { value1: formatNumber(nozzle) })}</span>
              </>
            )}
            {address}
          </div>
        </div>
        {summary?.openSettings && (
          <Button size="xs" variant="ghost" onClick={summary.openSettings}>
            {uiText("Printer settings")}
          </Button>
        )}
      </div>
      {summary?.live && (summary.chamber != null || summary.cardPresent != null) && (
        <dl className="printer-machine-facts">
          {summary.chamber != null && (
            <MachineFact
              label={uiText("Chamber")}
              value={uiText("{value1} °C", { value1: formatNumber(summary.chamber) })}
            />
          )}
          {summary.cardPresent != null && (
            <MachineFact
              label={uiText("SD card")}
              value={summary.cardPresent ? uiText("Inserted") : uiText("Not inserted")}
            />
          )}
        </dl>
      )}
      {!summary && (
        <dl className="printer-machine-facts">
          <MachineFact label={uiText("Connection")} value={status} />
          {printer.group && <MachineFact label={uiText("Group")} value={printer.group} />}
          <MachineFact label={uiText("Access")} value={knownUiText(printer.access.role)} />
          {nozzle != null && (
            <MachineFact
              label={uiText("Nozzle")}
              value={uiText("{value1} mm", { value1: formatNumber(nozzle) })}
            />
          )}
        </dl>
      )}
      {children}
    </section>
  );
}

function MachineFact({ label, value }: { label: string; value: ReactNode }) {
  return (
    <div>
      <dt>{label}</dt>
      <dd>{value}</dd>
    </div>
  );
}

export function MachineMaterials({
  setup,
  openMaterials,
  reportsMaterials,
  heading,
  snapshot,
  slotInUse,
}: {
  setup: ReturnType<typeof useMachineSetup>;
  openMaterials?: () => void;
  reportsMaterials: boolean;
  heading?: string;
  snapshot?: PrinterSnapshot;
  slotInUse?: string | null;
}) {
  const slots = reportedSlots(setup.slots);
  const { banks, external, other } = groupSlots(slots);

  return (
    <section className="printer-desk-section" aria-label={uiText("Material setup")}>
      <div className="printer-desk-heading">
        <h2>{heading ?? uiText("Materials & tools")}</h2>
        {openMaterials && (
          <Button size="xs" variant="outline" onClick={openMaterials}>
            {uiText("Open materials")}
          </Button>
        )}
      </div>
      {slots.length > 0 ? (
        <div className="space-y-3">
          {banks.map(({ bank, unit, name, slots: positions }) => (
            <section key={bank} aria-label={name} className="space-y-2">
              <div className="flex flex-wrap items-baseline justify-between gap-x-3">
                <h3 className="text-xs font-medium text-muted-foreground">{name}</h3>
                {snapshot && <AmsCondition snapshot={snapshot} unit={unit} />}
              </div>
              <ul className="grid grid-cols-2 gap-1.5 sm:grid-cols-4">
                {positions.map(({ label, slot }) => (
                  <li
                    key={slot.slot_key}
                    className="min-w-0 rounded-md border border-border bg-muted/30 p-2"
                  >
                    <MaterialSlot slot={slot} label={label} inUse={slot.slot_key === slotInUse} />
                  </li>
                ))}
              </ul>
            </section>
          ))}
          {external.length > 0 && (
            <div className={banks.length > 0 ? "border-t border-border pt-2" : undefined}>
              {external.map((slot) => (
                <MaterialSlot
                  key={slot.slot_key}
                  slot={slot}
                  label={externalSpoolLabel(slot, external.length)}
                />
              ))}
            </div>
          )}
          {other.length > 0 && (
            <ul className="divide-y divide-border">
              {other.map((slot) => (
                <li key={`${slot.source}:${slot.slot_key}`} className="py-2 first:pt-0 last:pb-0">
                  <MaterialSlot slot={slot} label={slot.label} />
                </li>
              ))}
            </ul>
          )}
        </div>
      ) : (
        reportsMaterials && (
          <p className="text-xs text-muted-foreground">
            {setup.isPending
              ? uiText("Loading material setup…")
              : setup.isError
                ? uiText("Material setup unavailable.")
                : uiText("printers.noFilamentReported")}
          </p>
        )
      )}
    </section>
  );
}

export function PrinterFeedRows({ setup }: { setup: ReturnType<typeof useMachineSetup> }) {
  const feeds = reportedSlots(setup.slots).filter(
    (slot) => slot.state !== "empty" || slot.source === "manual",
  );

  if (feeds.length === 0) {
    return (
      <p className="text-xs text-muted-foreground">
        {setup.isPending
          ? uiText("Loading material setup…")
          : setup.isError
            ? uiText("Material setup unavailable.")
            : uiText("printers.noFilamentReported")}
      </p>
    );
  }

  return (
    <ul className="flex flex-wrap items-center gap-x-5 gap-y-2">
      {feeds.map((feed) => (
        <li key={`${feed.source}:${feed.slot_key}`} className="min-w-0">
          <MaterialSlot slot={feed} label={loadedSlotName(feed).full} feed />
        </li>
      ))}
    </ul>
  );
}

function MaterialSlot({
  slot,
  label,
  feed = false,
  inUse = false,
}: {
  slot: MaterialSlotRead;
  label: string;
  feed?: boolean;
  inUse?: boolean;
}) {
  if (slot.source === "moonraker_spoolman") return <MoonrakerSpoolReference slot={slot} />;

  const color =
    slot.state === "loaded" && slot.color_hex && /^#[0-9a-f]{6}$/i.test(slot.color_hex)
      ? slot.color_hex
      : undefined;
  const loadedMaterial = slot.material_type ?? slot.spool_name;
  const stale = slot.stale && ` · ${uiText("Stale")}`;
  const loaded = slot.state === "loaded";
  const details = [
    loaded && slot.source !== "manual" ? slot.material_brand : null,
    stationSpoolReference(slot),
    loaded && slot.source !== "manual" && slot.presence_basis === "declared"
      ? uiText("materials.noSensorReading")
      : null,
  ].filter(Boolean);
  return (
    <div className="flex min-w-0 items-center gap-2 text-xs">
      <span
        aria-label={color}
        aria-hidden={!color}
        className="printer-spool-winding shrink-0"
        data-state={slot.state}
        style={{ backgroundColor: color }}
        title={color}
      />
      <span className="min-w-0 break-words">
        {feed && slot.state === "loaded" && loadedMaterial ? (
          <>
            <span className="block font-medium">{loadedMaterial}</span>
            <span className="block text-muted-foreground">
              {label} · {uiText("Loaded")}
              {stale}
            </span>
          </>
        ) : (
          <>
            <span className="block text-muted-foreground">
              {label}
              {inUse && !slot.stale && (
                <span className="font-medium text-foreground">
                  {` · ${uiText("materials.slotInUse")}`}
                </span>
              )}
            </span>
            <span className="inline-block font-medium first-letter:uppercase">
              {loaded
                ? (loadedMaterial ?? uiText("Loaded"))
                : [knownUiText(slot.state), slot.state === "unknown" ? loadedMaterial : null]
                    .filter(Boolean)
                    .join(" · ")}
              {stale}
            </span>
            {details.map((detail) => (
              <span key={detail} className="block text-muted-foreground">
                {detail}
              </span>
            ))}
          </>
        )}
      </span>
    </div>
  );
}
