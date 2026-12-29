/**
 * The supplies strip on a fleet printer card: one tile per loaded feed with its
 * spool and fill level, and the smart outlet bound to the printer.
 */
import { Plug } from "lucide-react";
import { useState } from "react";
import { Chip } from "@/components/ui/chip";
import { DropdownMenu } from "@/components/ui/dropdown-menu";
import { FilamentSpool } from "@/components/ui/filament-spool";
import {
  loadedFeeds,
  type FleetLoadedSlot,
  type FleetPrinterRow,
} from "@/components/fleet-supplies";
import { MissingReading } from "@/components/ui/missing-reading";
import {
  isLowSpool,
  spoolDisplayColor,
  spoolFillPercent,
  spoolIdentityLabel,
  spoolWeight,
} from "@/features/printers/spool-display";
import { SpoolFillMeter } from "@/features/printers/spool-fill-meter";
import { formatNumber, formatPercent } from "@/lib/format";
import { Link } from "@/lib/link";
import { uiText } from "@/lib/locale";
import type { FleetPrinterPower, FleetSpoolLevel } from "@/types";

/** Spoolman knows the amount; a printer report (an AMS tray) is the fallback. */
function slotFill(slot: FleetLoadedSlot, level: FleetSpoolLevel | undefined) {
  const spoolman = level ? spoolFillPercent(level) : null;
  return {
    percent: spoolman ?? slot.remain_percent ?? null,
    grams: level?.remaining_weight ?? null,
  };
}

/** Pick dark or light digits for legibility on an arbitrary filament swatch. */
function badgeInk(hex: string): string {
  const [r, g, b] = [1, 3, 5].map((start) => parseInt(hex.slice(start, start + 2), 16) / 255);
  const luminance = 0.2126 * r + 0.7152 * g + 0.0722 * b;
  return luminance > 0.55 ? "var(--ink-on-light)" : "var(--ink-on-dark)";
}

function FeedTile({
  printerId,
  index,
  slot,
  level,
}: {
  printerId: number;
  index: number;
  slot: FleetLoadedSlot;
  level: FleetSpoolLevel | undefined;
}) {
  const [open, setOpen] = useState(false);
  const color = spoolDisplayColor(slot.color_hex);
  const spool = slot.spool_id != null ? spoolIdentityLabel(slot.spool_id, slot.spool_name) : null;
  const { percent, grams } = slotFill(slot, level);
  const low = percent !== null && isLowSpool(percent);
  const name = spool ?? slot.label;
  return (
    <li className="min-w-0">
      <DropdownMenu
        open={open}
        onOpenChange={setOpen}
        portal
        role="dialog"
        aria-label={uiText("Feed {value1}", { value1: slot.label })}
        className="h-full"
        contentClassName="w-64 border border-border bg-popover p-3 text-popover-foreground shadow-lg"
        trigger={
          <button
            type="button"
            aria-haspopup="dialog"
            aria-expanded={open}
            title={[name, slot.material_type, color?.label].filter(Boolean).join(" · ")}
            onClick={() => setOpen((value) => !value)}
            className="relative z-20 flex h-full w-full min-w-0 flex-col items-center gap-1 rounded-md border border-border bg-muted/40 px-2 pt-1.5 pb-2 text-center hover:border-border-strong focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          >
            <span
              aria-hidden
              className="flex size-4 items-center justify-center rounded-full font-mono text-xs font-semibold leading-none ring-1 ring-border-strong"
              style={color ? { backgroundColor: color.hex, color: badgeInk(color.hex) } : undefined}
            >
              {index + 1}
            </span>
            <span className="max-w-full truncate text-xs font-semibold">
              {slot.material_type ?? uiText("Unknown")}
            </span>
            <span className="max-w-full truncate text-xs text-muted-foreground">{name}</span>
            {percent !== null ? (
              <SpoolFillMeter percent={percent} className="mt-0.5 w-full" />
            ) : (
              <span aria-hidden className="mt-0.5 h-1.5 w-full rounded-full bg-muted" />
            )}
          </button>
        }
      >
        <div className="space-y-3 text-sm">
          <div className="flex min-w-0 items-center gap-2">
            <span
              aria-hidden
              className="size-4 shrink-0 rounded-full border border-input"
              style={color ? { backgroundColor: color.hex } : undefined}
            />
            <p className="min-w-0 truncate font-semibold">{name}</p>
          </div>
          <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-xs">
            <dt className="text-muted-foreground">{uiText("Slot")}</dt>
            <dd className="truncate text-end">{slot.label}</dd>
            <dt className="text-muted-foreground">{uiText("Material")}</dt>
            <dd className="truncate text-end">
              {[slot.material_type, slot.material_brand].filter(Boolean).join(" · ") ||
                uiText("Unknown")}
            </dd>
            <dt className="text-muted-foreground">{uiText("Color")}</dt>
            <dd className="truncate text-end">{color?.label ?? uiText("Unknown")}</dd>
            <dt className="text-muted-foreground">{uiText("Filament left")}</dt>
            <dd
              className={`text-end font-mono tabular-nums ${low ? "font-medium text-warning" : ""}`}
            >
              {[
                grams !== null ? spoolWeight(grams) : null,
                percent !== null ? formatPercent(Math.round(percent)) : null,
              ]
                .filter(Boolean)
                .join(" · ") || <MissingReading>{uiText("Unknown")}</MissingReading>}
            </dd>
          </dl>
          {percent !== null && <SpoolFillMeter percent={percent} />}
          <Link
            href={`/printers/${printerId}?tab=materials`}
            className="block rounded-md border border-border px-3 py-1.5 text-center text-xs font-medium hover:bg-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
            onClick={() => setOpen(false)}
          >
            {uiText(slot.spool_id != null ? "Change spool" : "Assign spool")}
          </Link>
        </div>
      </DropdownMenu>
    </li>
  );
}

function SupplyHeading({ children, detail }: { children: string; detail?: string | null }) {
  return (
    <div className="flex items-baseline justify-between gap-2 text-xs font-medium text-muted-foreground">
      <h3>{children}</h3>
      {detail && <span className="truncate">{detail}</span>}
    </div>
  );
}

function FleetFeeds({
  printerId,
  slots,
  levels,
  detail,
}: {
  printerId: number;
  slots: FleetLoadedSlot[];
  levels: ReadonlyMap<string, FleetSpoolLevel>;
  /** A short fact about the toolhead, such as the nozzle diameter. */
  detail?: string | null;
}) {
  return (
    <section
      aria-label={uiText("Filaments")}
      className={`flex flex-col gap-1.5 ${slots.length === 0 ? "flex-1" : ""}`}
    >
      <SupplyHeading detail={detail}>{uiText("Filaments")}</SupplyHeading>
      {slots.length === 0 && (
        <p className="flex flex-1 items-center justify-center gap-2 rounded-md border border-border bg-muted/40 px-2.5 py-1.5 text-xs text-muted-foreground">
          <FilamentSpool aria-hidden className="size-4 shrink-0" />
          {uiText("No material slots reported.")}
        </p>
      )}
      {slots.length > 0 && (
        <ul className="grid grid-cols-[repeat(auto-fit,minmax(5.5rem,1fr))] gap-1.5">
          {slots.map((slot, index) => (
            <FeedTile
              key={slot.slot_key}
              printerId={printerId}
              index={index}
              slot={slot}
              level={levels.get(slot.slot_key)}
            />
          ))}
        </ul>
      )}
    </section>
  );
}

const HEALTHY_OUTLET = new Set<FleetPrinterPower["health"]>(["connected", "checking"]);

const OUTLET_HEALTH = {
  draft: "energy.health.draft",
  checking: "energy.health.checking",
  connected: "energy.health.connected",
  delayed: "energy.health.delayed",
  no_data: "energy.health.no_data",
  unauthorized: "energy.health.unauthorized",
  review: "energy.health.review",
  paused: "energy.health.paused",
  retired: "energy.health.retired",
} as const satisfies Record<FleetPrinterPower["health"], string>;

function FleetPower({ power }: { power: FleetPrinterPower }) {
  const healthy = HEALTHY_OUTLET.has(power.health);
  return (
    <section aria-label={uiText("Power")} className="space-y-1.5">
      <SupplyHeading>{uiText("Power")}</SupplyHeading>
      <div className="flex min-w-0 items-center gap-2 rounded-md border border-border bg-muted/40 px-2.5 py-1.5">
        <Plug aria-hidden className="size-4 shrink-0 text-muted-foreground" />
        <span className="min-w-0 flex-1 truncate text-xs font-medium" title={power.connection_name}>
          {power.connection_name}
        </span>
        {!healthy ? (
          <Chip tone="warning">{uiText(OUTLET_HEALTH[power.health])}</Chip>
        ) : power.watts !== null ? (
          <span
            className="shrink-0 font-mono text-xs font-semibold tabular-nums"
            title={power.observed_at ?? undefined}
          >
            {uiText("{value1} W", {
              value1: formatNumber(power.watts, { maximumFractionDigits: 0 }),
            })}
          </span>
        ) : (
          <span className="shrink-0 text-xs text-muted-foreground">
            {uiText("No recent reading")}
          </span>
        )}
      </div>
    </section>
  );
}

export function FleetSupplies({
  row,
  levels,
  showEmptyFeeds,
}: {
  row: FleetPrinterRow;
  showEmptyFeeds: boolean;
  levels: ReadonlyMap<string, FleetSpoolLevel>;
}) {
  const slots = loadedFeeds(row);
  const nozzle =
    row.nozzle_diameter_mm != null
      ? uiText("{value1} mm nozzle", { value1: formatNumber(row.nozzle_diameter_mm) })
      : null;
  return (
    <div
      className={`flex flex-col gap-2.5 border-t border-border px-4 py-3 ${showEmptyFeeds ? "flex-1" : ""}`}
    >
      {showEmptyFeeds || slots.length > 0 ? (
        <FleetFeeds printerId={row.printer_id} slots={slots} levels={levels} detail={nozzle} />
      ) : (
        nozzle && <p className="text-xs font-medium text-muted-foreground">{nozzle}</p>
      )}
      {row.power && <FleetPower power={row.power} />}
    </div>
  );
}
