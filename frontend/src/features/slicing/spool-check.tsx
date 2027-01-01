import { formatGrams, formatNumber, parseApiInstant } from "@/lib/format";
import { FLEET_SPOOL_LEVELS_REFRESH_MS, useFleetSpoolLevels } from "@/lib/queries";
import { useNow } from "@/lib/use-now";
import { cn } from "@/lib/utils";
import type { SliceCatalog, SlicePlan } from "@/types/slicing";
import { materialOptions } from "./materials";
import type { SliceText } from "./text";

interface Props {
  text: SliceText;
  plan: SlicePlan;
  catalog: SliceCatalog | null;
  grams: number;
  index?: number;
}

function slotKey(id: string) {
  return /^(?:manual|bambu_ams):(.+)$/.exec(id)?.[1];
}

function trackedSlot(plan: SlicePlan, catalog: SliceCatalog | null, index: number) {
  const { configuration, profile, target } = plan;
  const slot = configuration.filaments?.[index];
  const supply = slot?.supply;
  const assignment =
    index === 0
      ? configuration
      : supply && "feed_id" in supply
        ? { ...supply, printer_id: configuration.printer_id, filament_profile_id: null }
        : null;
  const saved = (index === 0 ? target : plan.additional_materials?.[index - 1])?.feed;
  const material =
    index === 0
      ? profile
      : catalog?.profiles.find(
          (item) => item.id === slot?.profile_id && item.sha256 === slot.profile_sha256,
        );
  if (
    !catalog ||
    !material ||
    !assignment ||
    !saved?.spool_id ||
    saved.stale ||
    saved.id !== assignment.feed_id ||
    saved.spool_id !== assignment.spool_id
  )
    return null;
  const { printer, stale } = materialOptions(catalog, material, assignment, saved.spool_id);
  const key = slotKey(saved.id);
  if (
    !printer ||
    stale ||
    !key ||
    printer.feeds.filter(({ id }) => slotKey(id) === key).length !== 1
  )
    return null;
  return { printer: printer.id, key, spool: saved.spool_id };
}

function Reading({
  text,
  grams,
  remaining,
  readAt,
}: Pick<Props, "text" | "grams"> & { remaining: number; readAt: number }) {
  const age = useNow(1000).getTime() - readAt;
  if (age < 0 || age >= FLEET_SPOOL_LEVELS_REFRESH_MS) return null;
  const short = remaining < grams;
  const precise = short && formatGrams(remaining) === formatGrams(grams);
  const weight = (value: number) =>
    precise
      ? text("grams", { value: formatNumber(value, { maximumFractionDigits: 4 }) })
      : formatGrams(value);
  return (
    <p
      role="status"
      className={cn(
        "text-sm tabular-nums",
        short ? "font-medium text-warning" : "text-muted-foreground",
      )}
    >
      {text(short ? "spoolShortfall" : "spoolAvailable", {
        available: weight(remaining),
        required: weight(grams),
      })}
    </p>
  );
}

export function SpoolCheck({ text, catalog, plan, grams, index = 0 }: Props) {
  const slot = trackedSlot(plan, catalog, index);
  const enabled = slot !== null && Number.isFinite(grams) && grams > 0;
  const inventory = useFleetSpoolLevels({ enabled });
  if (
    !enabled ||
    !inventory.isSuccess ||
    inventory.fetchStatus === "paused" ||
    inventory.data.status !== "available"
  )
    return null;
  const at = parseApiInstant(inventory.data.read_at);
  const matches = inventory.data.levels.filter(
    (row) => row.printer_id === slot.printer && row.slot_key === slot.key,
  );
  if (!at || matches.length !== 1 || matches[0].spool_id !== slot.spool) return null;
  const remaining = matches[0].remaining_weight;
  if (remaining === null || !Number.isFinite(remaining) || remaining < 0) return null;
  return <Reading text={text} grams={grams} remaining={remaining} readAt={at.getTime()} />;
}
