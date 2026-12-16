/**
 * Administrator widgets that read workshop-wide facts: where the vault's
 * bytes go and how much room the disk has left, and which spools run low.
 */
import { Disc3 } from "lucide-react";
import { useQuery } from "@tanstack/react-query";
import { RankingList, type RankedItem } from "@/components/statistics/ranking-list";
import { spoolDisplayColor, spoolFillPercent, isLowSpool } from "@/features/printers/spool-display";
import { SpoolFillMeter } from "@/features/printers/spool-fill-meter";
import { formatBytes, formatGrams, formatNumber } from "@/lib/format";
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

function StorageFigures({ inventory }: { inventory: StorageInventory }) {
  const { t } = useI18n();
  const free = freeBytes(inventory);
  const total = totalBytes(inventory);
  const state = capacityState(inventory);
  const stored = inventory.unique_owned_bytes;
  const uses: RankedItem[] = storageUses(inventory).map((entry) => ({
    key: entry.use,
    label: t(USE_LABEL[entry.use]),
    value: entry.bytes,
    shown: formatBytes(entry.bytes),
  }));
  const disk = total !== null && free !== null && total > 0 ? { total, free } : null;
  // The disk heads the cell and what PrintStash keeps closes it, so a tall cell
  // opens the space between the two groups rather than under them.
  return (
    <div className="flex h-full flex-col justify-between gap-4 p-4">
      <div className="grid gap-2.5">
        <p className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
          <span className="text-2xl font-semibold tracking-tight tabular-nums">
            {formatBytes(stored)}
          </span>
          {state === "blocked" ? (
            <span className="text-xs text-destructive">{t("New allocations blocked")}</span>
          ) : (
            free !== null && (
              <span className="text-xs text-muted-foreground tabular-nums">
                {total === null
                  ? t("workshop.freeSpace", { free: formatBytes(free) })
                  : t("workshop.freeOf", { free: formatBytes(free), total: formatBytes(total) })}
              </span>
            )
          )}
        </p>
        {disk && <DiskMeter total={disk.total} free={disk.free} stored={stored} />}
      </div>
      {uses.length > 0 ? (
        <RankingList items={uses} label={t("workshop.storageByUse")} links={false} />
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
        className="flex h-2.5 gap-px overflow-hidden rounded-full bg-muted"
      >
        <div className="h-full min-w-1 bg-primary" style={{ width: share(ours) }} />
        <div className="h-full bg-muted-foreground/50" style={{ width: share(used - ours) }} />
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
  const { t, locale } = useI18n();
  const status = useMaterialsSpoolmanStatus(session);
  const base = status.data?.enabled && status.data.base_url ? status.data : null;
  const inventory = useConfirmedSpools(session, base);
  const rows =
    inventory.data?.kind === "available"
      ? inventory.data.rows
          .map((spool) => ({ spool, percent: spoolFillPercent(spool) }))
          .sort((a, b) => (a.percent ?? 101) - (b.percent ?? 101))
          .slice(0, SPOOL_LIMIT)
      : [];
  const low = rows.filter(({ percent }) => percent !== null && isLowSpool(percent)).length;
  return (
    <Panel
      title={t("Spools")}
      status={low > 0 && t("workshop.lowSpools", { value1: formatNumber(low), count: low })}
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
      {inventory.data?.kind === "available" &&
        (rows.length ? (
          <ul className="divide-y divide-border">
            {rows.map(({ spool, percent }) => {
              const color = spoolDisplayColor(spool.color_hex, locale);
              return (
                <li key={spool.id} className="grid gap-1.5 px-4 py-2.5 text-sm">
                  <span className="flex items-center gap-2">
                    <span
                      aria-hidden
                      className="size-3.5 shrink-0 rounded-full ring-1 ring-border-strong"
                      style={color ? { backgroundColor: color.hex } : undefined}
                    />
                    <span className="min-w-0 flex-1 truncate font-medium">
                      {spool.name ?? spool.filament_name}
                    </span>
                    <span className="shrink-0 text-xs text-muted-foreground tabular-nums">
                      {formatGrams(spool.remaining_weight)}
                    </span>
                  </span>
                  {percent !== null && <SpoolFillMeter percent={percent} />}
                </li>
              );
            })}
          </ul>
        ) : (
          <Note icon={Disc3}>{t("workshop.noSpools")}</Note>
        ))}
    </Panel>
  );
}
