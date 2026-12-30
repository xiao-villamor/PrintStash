/**
 * The supplies strip on a fleet printer card: one tile per loaded feed with its
 * spool and fill level, and the smart outlet bound to the printer.
 */
import { Plug } from "lucide-react";
import { useState } from "react";
import { DropdownMenu } from "@/components/ui/dropdown-menu";
import {
  loadedFeeds,
  type FleetLoadedSlot,
  type FleetPrinterRow,
} from "@/components/fleet-supplies";
import { MissingReading } from "@/components/ui/missing-reading";
import { loadedSlotName } from "@/features/printers/slot-banks";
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
import { cn } from "@/lib/utils";
import type { FleetPrinterPower, FleetSpoolLevel } from "@/types";

/** Spoolman knows the amount; a printer report (an AMS tray) is the fallback. */
function slotFill(slot: FleetLoadedSlot, level: FleetSpoolLevel | undefined) {
  const spoolman = level ? spoolFillPercent(level) : null;
  return {
    percent: spoolman ?? slot.remain_percent ?? null,
    grams: level?.remaining_weight ?? null,
  };
}

function FeedTile({
  printerId,
  slot,
  level,
  crowded,
}: {
  printerId: number;
  slot: FleetLoadedSlot;
  level: FleetSpoolLevel | undefined;
  crowded: boolean;
}) {
  const [open, setOpen] = useState(false);
  const color = spoolDisplayColor(slot.color_hex);
  const spool = slot.spool_id != null ? spoolIdentityLabel(slot.spool_id, slot.spool_name) : null;
  const { percent, grams } = slotFill(slot, level);
  const low = percent !== null && isLowSpool(percent);
  const place = loadedSlotName(slot);
  const name = spool ?? place.place;
  return (
    <li className="min-w-0">
      <DropdownMenu
        open={open}
        onOpenChange={setOpen}
        portal
        role="dialog"
        aria-label={uiText("Feed {value1}", { value1: place.full })}
        contentClassName="w-64 border border-border bg-popover p-3 text-popover-foreground shadow-lg"
        trigger={
          <button
            type="button"
            aria-haspopup="dialog"
            aria-expanded={open}
            aria-label={[slot.material_type ?? uiText("Unknown"), name, color?.label]
              .filter(Boolean)
              .join(" · ")}
            title={[name, slot.material_type, color?.label].filter(Boolean).join(" · ")}
            onClick={() => setOpen((value) => !value)}
            className="relative z-20 flex h-8 max-w-24 items-center gap-1.5 rounded-md px-1.5 hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
          >
            <span
              aria-hidden
              className={cn(
                "size-3 shrink-0 rounded-full ring-1 ring-border-strong",
                crowded &&
                  low &&
                  "@max-sm/printer-footer:ring-2 @max-sm/printer-footer:ring-warning",
              )}
              style={color ? { backgroundColor: color.hex } : undefined}
            />
            <span
              className={cn("grid min-w-0 gap-0.5", crowded && "@max-sm/printer-footer:hidden")}
            >
              <span className={cn("truncate font-medium", low && "text-warning")}>
                {slot.material_type ?? (spool ? uiText("Unknown") : slot.label)}
              </span>
              {percent !== null && <SpoolFillMeter percent={percent} className="h-1 w-full" />}
            </span>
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
            <p className="min-w-0 truncate font-semibold">{spool ?? place.full}</p>
          </div>
          <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-xs">
            <dt className="text-muted-foreground">{uiText("Slot")}</dt>
            <dd className="truncate text-end">{place.full}</dd>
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

const SHOWN_FEEDS = 4;

function FleetFeeds({
  printerId,
  slots,
  levels,
}: {
  printerId: number;
  slots: FleetLoadedSlot[];
  levels: ReadonlyMap<string, FleetSpoolLevel>;
}) {
  if (slots.length === 0)
    return (
      <p className="min-w-0 flex-1 truncate text-muted-foreground">
        {uiText("printers.noFilamentReported")}
      </p>
    );
  const hidden = slots.length - SHOWN_FEEDS;
  return (
    <section aria-label={uiText("Filaments")} className="-ms-1.5 min-w-0 flex-1">
      <ul className="flex min-w-0 items-center">
        {slots.slice(0, SHOWN_FEEDS).map((slot) => (
          <FeedTile
            key={slot.slot_key}
            printerId={printerId}
            slot={slot}
            level={levels.get(slot.slot_key)}
            crowded={slots.length > 2}
          />
        ))}
        {hidden > 0 && (
          <li>
            <Link
              href={`/printers/${printerId}?tab=materials`}
              aria-label={uiText("fleetCard.moreFilaments", { count: hidden })}
              className="relative z-20 rounded-md px-1.5 py-1 font-medium text-muted-foreground hover:bg-muted hover:text-foreground"
            >
              +{formatNumber(hidden)}
            </Link>
          </li>
        )}
      </ul>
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
    <section
      aria-label={uiText("Power")}
      title={power.connection_name}
      className="relative z-20 flex shrink-0 items-center gap-1.5"
    >
      <Plug
        aria-hidden
        className={cn("size-4", healthy ? "text-muted-foreground" : "text-warning")}
      />
      <span className="sr-only">{power.connection_name}</span>
      {!healthy ? (
        <span className="font-medium text-warning">{uiText(OUTLET_HEALTH[power.health])}</span>
      ) : power.watts !== null ? (
        <span className="font-mono font-semibold tabular-nums">
          {uiText("{value1} W", {
            value1: formatNumber(power.watts, { maximumFractionDigits: 0 }),
          })}
        </span>
      ) : (
        <span className="text-muted-foreground">{uiText("No recent reading")}</span>
      )}
    </section>
  );
}

export function FleetCardSupplies({
  row,
  levels,
}: {
  row: FleetPrinterRow;
  levels: ReadonlyMap<string, FleetSpoolLevel>;
}) {
  return (
    <>
      <FleetFeeds printerId={row.printer_id} slots={loadedFeeds(row)} levels={levels} />
      {row.power && <FleetPower power={row.power} />}
    </>
  );
}
