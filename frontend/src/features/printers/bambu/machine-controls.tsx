import { useId } from "react";

import { CommandReceipt } from "@/components/printer-controls";
import { inputClasses } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import type {
  PrinterCommandPanel,
  PrinterCommandReceipt,
  RunPrinterCommand,
} from "@/features/printers/controls";
import { setPrinterLight, setPrinterSpeedProfile } from "@/lib/api/printer-controls";
import { uiMessage } from "@/lib/locale";
import { cn } from "@/lib/utils";
import type { PrinterRead, PrinterSnapshot } from "@/types";
import type { SpeedProfile } from "@/types/printers";
import { readOnlyReason } from "./read-only";
import { useBambuText } from "./text";

const PROFILES: readonly SpeedProfile[] = ["silent", "standard", "sport", "ludicrous"];

function isSpeedProfile(value: string): value is SpeedProfile {
  return PROFILES.some((profile) => profile === value);
}

/** The lights and the speed of a Bambu Lab printer, as it last reported them. */
export default function MachineControls({
  printer,
  snapshot,
  live,
  busy,
  pending,
  receipts,
  run,
}: {
  printer: PrinterRead;
  snapshot: PrinterSnapshot;
  live: boolean;
  busy: boolean;
  pending: PrinterCommandPanel | null;
  receipts: Partial<Record<PrinterCommandPanel, PrinterCommandReceipt>>;
  run: RunPrinterCommand;
}) {
  const t = useBambuText();
  const speedField = useId();
  const noteId = useId();
  const { controls } = printer.capabilities;
  const lights = (controls.includes("light") && snapshot.device?.lights) || [];
  const speed = controls.includes("speed_profile") ? snapshot.device?.speed_profile : undefined;
  if (!t || (lights.length === 0 && speed === undefined)) return null;
  const state = snapshot.print_stats?.state;
  const printing = state === "printing" || state === "paused";
  const known = live && state !== undefined;
  const locked = !known || busy || !printer.access.can_control;
  const speedLocked = readOnlyReason(snapshot) !== null;
  const speedNote = speedLocked ? t("controls.speed_locked") : printing ? null : t("controls.idle");
  const note = known ? speed !== undefined && speedNote : t("controls.waiting");
  return (
    <section className="printer-desk-section" aria-label={t("controls.title")}>
      <div className="printer-desk-heading">
        <h2>{t("controls.title")}</h2>
      </div>
      {lights.map(({ light, on: lit }) => (
        <div key={light} className="flex min-h-9 items-center justify-between gap-3 text-sm">
          <span>{t(`light.${light}`)}</span>
          <Switch
            checked={lit}
            label={t(`light.${light}`)}
            stateLabels={{ on: t("choice.on"), off: t("choice.off") }}
            descriptionId={known ? undefined : noteId}
            disabled={locked}
            onChange={(on) =>
              void run(
                "light",
                () => setPrinterLight(printer.id, light, on),
                uiMessage("Light switched"),
              )
            }
          />
        </div>
      ))}
      <CommandReceipt receipt={receipts.light} pending={pending === "light"} />
      {speed !== undefined && (
        <div className="flex min-h-9 items-center justify-between gap-3 text-sm">
          <label htmlFor={speedField}>{t("controls.speed")}</label>
          <select
            id={speedField}
            className={cn(inputClasses, "w-40 shrink-0")}
            aria-describedby={note ? noteId : undefined}
            value={speed}
            disabled={locked || speedLocked || !printing}
            onChange={({ target: { value } }) => {
              if (isSpeedProfile(value))
                void run(
                  "speed-profile",
                  () => setPrinterSpeedProfile(printer.id, value),
                  uiMessage("Print speed changed"),
                );
            }}
          >
            {PROFILES.map((profile) => (
              <option key={profile} value={profile}>
                {t(`speed.${profile}`)}
              </option>
            ))}
          </select>
        </div>
      )}
      <CommandReceipt receipt={receipts["speed-profile"]} pending={pending === "speed-profile"} />
      {note && (
        <p id={noteId} className="text-xs text-muted-foreground">
          {note}
        </p>
      )}
    </section>
  );
}
