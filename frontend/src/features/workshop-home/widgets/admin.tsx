/**
 * Administrator widgets that read workshop-wide facts: where the vault's
 * bytes go and how much room the disk has left, and which spools run low.
 */
import { useChartEntrance } from "@/lib/use-chart-entrance";
import { Disc3 } from "lucide-react";
import { useQuery } from "@tanstack/react-query";
import { cn } from "@/lib/utils";
import { useInventory } from "@/features/inventory";
import type { SpoolRead } from "@/types";
import { spoolDisplayColor, spoolFillPercent, isLowSpool } from "@/features/printers/spool-display";
import { SpoolFillMeter } from "@/features/printers/spool-fill-meter";
import { SpoolMark } from "@/features/printers/spool-mark";
import { formatBytes, formatGrams, formatNumber, formatPercent } from "@/lib/format";
import { useI18n, type MessageKey } from "@/lib/i18n";
import { useConfirmedSpools, useMaterialsSpoolmanStatus } from "@/lib/queries";
import { useSpoolmanAdministrator } from "@/lib/queries/settings-spoolman";
import { storageInsightsOptions } from "@/lib/queries/storage-insights";
import type { StorageInventory } from "@/lib/api/storage-inventory";
import {
  capacityState,
  freeBytes,
  storageUses,
  totalBytes,
  type StorageUse,
} from "@/lib/storage-usage";
import { Note, Panel, PanelLink, ReadError } from "../panel";
import { WidgetLoading } from "./row-link";

const USE_LABEL = {
  library: "Model and print files",
  generated: "Previews and generated files",
  trash: "Files in trash",
  backups: "Backup copies",
  other: "Other stored files",
} satisfies Record<StorageUse, MessageKey>;

export function StorageWidget() {
  const { t } = useI18n();
  const summary = useQuery(storageInsightsOptions());
  const inventory = summary.data?.report.inventory;
  return (
    <Panel
      title={t("Storage")}
      action={<PanelLink href="/settings?section=storage" label={t("workshop.openStorage")} />}
    >
      {summary.isError && (
        <ReadError
          message={t("workshop.storageUnavailable")}
          retry={() => void summary.refetch()}
        />
      )}
      {summary.isPending && <WidgetLoading />}
      {inventory && <StorageFigures inventory={inventory} />}
    </Panel>
  );
}

/** A colour slot per use, in the order the uses are listed. */
const USE_SWATCH = ["bg-chart-1", "bg-chart-2", "bg-chart-3", "bg-chart-4", "bg-muted-foreground"];

function StorageFigures({ inventory }: { inventory: StorageInventory }) {
  const { t } = useI18n();
  const free = freeBytes(inventory);
  const total = totalBytes(inventory);
  const state = capacityState(inventory);
  const stored = inventory.unique_owned_bytes;
  const uses = storageUses(inventory);
  const disk = total !== null && free !== null && total > 0 ? { total, free } : null;
  return (
    <div className="grid content-start gap-3 p-4">
      <div className="grid gap-2.5">
        <div className="flex flex-wrap items-end justify-between gap-x-3 gap-y-1">
          <p className="flex flex-wrap items-baseline gap-x-2 gap-y-1">
            <span className="text-2xl font-semibold tracking-tight whitespace-nowrap tabular-nums">
              {formatBytes(stored)}
            </span>
            <span className="text-xs text-muted-foreground">{t("workshop.keptByPrintStash")}</span>
          </p>
          {state === "blocked" ? (
            <span className="text-xs text-destructive">{t("No room for new files")}</span>
          ) : (
            free !== null && (
              <span className="text-xs text-muted-foreground tabular-nums">
                {total === null
                  ? t("workshop.freeSpace", { free: formatBytes(free) })
                  : t("workshop.freeOf", { free: formatBytes(free), total: formatBytes(total) })}
              </span>
            )
          )}
        </div>
        {disk && <DiskMeter total={disk.total} free={disk.free} stored={stored} />}
      </div>
      {uses.length > 0 ? (
        <div className="border-t pt-3">
          <ul aria-label={t("workshop.storageByUse")} className="grid gap-1 text-sm">
            {uses.map((entry, index) => (
              <li
                key={entry.use}
                className="grid grid-cols-[auto_minmax(0,1fr)_auto_2.75rem] items-center gap-2"
              >
                <span
                  aria-hidden
                  className={`size-2 rounded-full ${USE_SWATCH[Math.min(index, USE_SWATCH.length - 1)]}`}
                />
                <span className="wrap-anywhere @min-[72rem]/page:truncate">
                  {t(USE_LABEL[entry.use])}
                </span>
                <span className="font-mono text-xs tabular-nums">{formatBytes(entry.bytes)}</span>
                <span className="text-end font-mono text-xs text-muted-foreground tabular-nums">
                  {formatPercent(stored > 0 ? Math.round((entry.bytes / stored) * 100) : 0)}
                </span>
              </li>
            ))}
          </ul>
        </div>
      ) : (
        <p className="text-sm text-muted-foreground">{t("workshop.noStoredFiles")}</p>
      )}
    </div>
  );
}

/**
 * The disk as one bar with its key: what PrintStash keeps, what else sits on
 * the disk, and what is free. The library is often a sliver of a large disk,
 * so its share always keeps a visible mark.
 */
function DiskMeter({ total, free, stored }: { total: number; free: number; stored: number }) {
  const { t } = useI18n();
  const fill = useChartEntrance("chart-grow");
  const used = Math.min(total, Math.max(0, total - free));
  const ours = Math.min(stored, used);
  const share = (value: number) => `${(value / total) * 100}%`;
  const parts = [
    { key: "vault", label: t("workshop.storageLegend.vault"), bytes: ours, swatch: "bg-primary" },
    {
      key: "other",
      label: t("workshop.storageLegend.other"),
      bytes: used - ours,
      swatch: "bg-muted-foreground/50",
    },
    { key: "free", label: t("workshop.storageLegend.free"), bytes: free, swatch: "bg-muted" },
  ];
  return (
    <div className="grid gap-2">
      <div
        role="meter"
        aria-label={t("workshop.diskUse")}
        aria-valuemin={0}
        aria-valuemax={total}
        aria-valuenow={used}
        aria-valuetext={t("workshop.diskUsed", {
          used: formatBytes(used),
          total: formatBytes(total),
        })}
        className="h-2.5 overflow-hidden rounded-full bg-muted"
      >
        <div
          className={cn("flex h-full origin-left gap-px rtl:origin-right", fill.className)}
          onAnimationEnd={fill.onAnimationEnd}
        >
          <div className="h-full min-w-1 bg-primary" style={{ width: share(ours) }} />
          <div className="h-full bg-muted-foreground/50" style={{ width: share(used - ours) }} />
        </div>
      </div>
      <ul className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground">
        {parts.map((part) => (
          <li key={part.key} className="flex items-center gap-1.5">
            <span aria-hidden className={`size-2 rounded-full ${part.swatch}`} />
            {part.label}
            <span className="text-foreground tabular-nums">{formatBytes(part.bytes)}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}

/** Enough rows for the tallest cell; the panel shows only the ones that fit. */
const SPOOL_LIMIT = 24;

export function SpoolsWidget() {
  const session = useSpoolmanAdministrator();
  const { t } = useI18n();
  if (session === null)
    return (
      <Panel title={t("Spools")}>
        <WidgetLoading />
      </Panel>
    );
  return <Spools session={session} />;
}

function Spools({ session }: { session: number }) {
  const { t } = useI18n();
  const stock = useInventory();
  if (stock.isError)
    return (
      <Panel title={t("Spools")}>
        <ReadError message={t("workshop.spoolsUnavailable")} retry={() => void stock.refetch()} />
      </Panel>
    );
  if (stock.isPending)
    return (
      <Panel title={t("Spools")}>
        <WidgetLoading />
      </Panel>
    );
  if (stock.data.source === "spoolman") return <ExternalSpools session={session} />;
  const rolls = stock.data.spools
    .filter((roll) => !roll.archived)
    .map((roll) => ({
      id: roll.id,
      name: roll.name,
      filament_name: null,
      material: roll.material,
      color_hex: roll.color_hex,
      vendor_name: roll.vendor,
      remaining_weight: roll.remaining_g,
      used_weight: roll.initial_g - roll.remaining_g,
    }));
  return <Shelf rolls={rolls} empty={t("materials.empty")} />;
}

type ShelfRoll = Pick<
  SpoolRead,
  | "id"
  | "name"
  | "filament_name"
  | "material"
  | "color_hex"
  | "vendor_name"
  | "remaining_weight"
  | "used_weight"
>;

function ExternalSpools({ session }: { session: number }) {
  const { t } = useI18n();
  const status = useMaterialsSpoolmanStatus(session);
  const base = status.data?.enabled && status.data.base_url ? status.data : null;
  const inventory = useConfirmedSpools(session, base);
  if (inventory.data?.kind === "available" && !status.isError && !inventory.isError)
    return <Shelf rolls={inventory.data.rows} empty={t("workshop.noSpools")} />;
  return (
    <Panel
      title={t("Spools")}
      action={<PanelLink href="/materials" label={t("workshop.openMaterials")} />}
    >
      {(status.isError || inventory.isError) && (
        <ReadError
          message={t("workshop.spoolsUnavailable")}
          retry={() => void (status.isError ? status.refetch() : inventory.refetch())}
        />
      )}
      {status.data && !base && <Note icon={Disc3}>{t("workshop.spoolmanOff")}</Note>}
      {base && inventory.isPending && !inventory.isError && <WidgetLoading />}
      {inventory.data?.kind === "refused" && (
        <Note icon={Disc3}>{t("workshop.spoolsUnavailable")}</Note>
      )}
    </Panel>
  );
}

function Shelf({ rolls, empty }: { rolls: readonly ShelfRoll[]; empty: string }) {
  const { t } = useI18n();
  const rows = rolls
    .map((spool) => ({ spool, percent: spoolFillPercent(spool) }))
    .sort((a, b) => (a.percent ?? 101) - (b.percent ?? 101))
    .slice(0, SPOOL_LIMIT);
  const low = rows.filter(({ percent }) => percent !== null && isLowSpool(percent)).length;
  return (
    <Panel
      title={t("Spools")}
      status={low > 0 && t("workshop.lowSpools", { value1: formatNumber(low), count: low })}
      action={
        <PanelLink
          href={low > 0 ? "/materials?stock=low" : "/materials"}
          label={t("workshop.openMaterials")}
        />
      }
    >
      {rows.length ? (
        // The cards' rows share the cell's height, so a short shelf fills its widget.
        <ul className="grid h-full auto-rows-[minmax(min-content,1fr)] grid-cols-[repeat(auto-fit,minmax(11rem,1fr))] gap-3 p-4">
          {rows.map(({ spool, percent }) => (
            <SpoolCard key={spool.id} spool={spool} percent={percent} />
          ))}
        </ul>
      ) : (
        <Note icon={Disc3}>{empty}</Note>
      )}
    </Panel>
  );
}

/**
 * One spool as it sits on the shelf: the spool in its filament colour, its
 * name and material, then what is left. A spool running low says so in its frame.
 */
function SpoolCard({ spool, percent }: { spool: ShelfRoll; percent: number | null }) {
  const { locale } = useI18n();
  const color = spoolDisplayColor(spool.color_hex, locale);
  const low = percent !== null && isLowSpool(percent);
  const kind = [spool.material, spool.vendor_name].filter(Boolean).join(" · ");
  return (
    <li
      className={cn(
        "flex min-w-0 flex-col items-center justify-center gap-3 rounded-md border bg-muted/20 p-3 text-center",
        low ? "border-warning/60" : "border-border",
      )}
    >
      <SpoolMark color={color?.hex ?? null} percent={percent} className="size-14" />
      <span className="grid w-full min-w-0 gap-1">
        <span className="truncate text-sm font-medium">{spool.name ?? spool.filament_name}</span>
        {kind && <span className="truncate text-xs text-muted-foreground">{kind}</span>}
      </span>
      <span className="grid w-full gap-1.5">
        <span className="flex items-baseline justify-between gap-2 text-xs tabular-nums">
          <span className="font-medium text-foreground">{formatGrams(spool.remaining_weight)}</span>
          {percent !== null && (
            <span className={low ? "font-medium text-warning" : "text-muted-foreground"}>
              {formatPercent(Math.round(percent))}
            </span>
          )}
        </span>
        {percent !== null && <SpoolFillMeter percent={percent} />}
      </span>
    </li>
  );
}
