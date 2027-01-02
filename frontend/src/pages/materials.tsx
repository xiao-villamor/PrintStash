import { FilamentSpool } from "@/components/ui/filament-spool";
import { RefreshCw } from "lucide-react";
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { Button, buttonVariants } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Segmented } from "@/components/ui/segmented";
import { EmptyState } from "@/components/ui/empty-state";
import { ErrorState } from "@/components/ui/error-state";
import { PageContainer } from "@/components/ui/page-container";
import { PageHeader } from "@/components/ui/page-header";
import {
  LocalInventory,
  MigrationPreview,
  SpoolCatalog,
  useInventory,
  type CatalogSpool,
} from "@/features/inventory";
import { isLowSpool, spoolFillPercent } from "@/features/printers/spool-display";
import { useAuth } from "@/lib/auth-context";
import { formatMoney } from "@/lib/currency";
import { parseApiError } from "@/lib/errors";
import { formatCost, formatNumber, timeAgo } from "@/lib/format";
import { useI18n } from "@/lib/i18n";
import { Link } from "@/lib/link";
import { useRouter, useSearchParams } from "@/lib/navigation";
import {
  SPOOL_STOCK_MAX_AGE_MS,
  useConfirmedSpools,
  useMaterialsSpoolmanStatus,
  useVaultConfig,
} from "@/lib/queries";
import { useSpoolmanAdministrator } from "@/lib/queries/settings-spoolman";
import { getSessionVersion } from "@/lib/session-transport";
import { spoolmanErrorMessage } from "@/lib/spoolman-failures";
import type { SpoolRead } from "@/types";

function catalogSpool(spool: SpoolRead): CatalogSpool {
  return {
    id: spool.id,
    name: spool.name,
    filament_name: spool.filament_name,
    material: spool.material,
    vendor_name: spool.vendor_name,
    color_hex: spool.color_hex,
    location: spool.location,
    remaining: spool.remaining_weight,
    fill: spoolFillPercent(spool),
  };
}

function CostPerKg({ cost, currency }: { cost: number | null; currency: string | null }) {
  const { t } = useI18n();
  if (cost === null)
    return (
      <span className="text-muted-foreground">
        <span aria-hidden>—</span>
        <span className="sr-only">{t("Unknown")}</span>
      </span>
    );
  return currency === null ? formatCost(cost) : formatMoney(cost, currency);
}

function runsLow(spool: SpoolRead): boolean {
  const fill = spoolFillPercent(spool);
  return fill !== null && isLowSpool(fill);
}

function StockFilter({ lowOnly, all, low }: { lowOnly: boolean; all: number; low: number }) {
  const { t } = useI18n();
  const router = useRouter();
  return (
    <Segmented
      label={t("materials.stockLevel")}
      value={lowOnly ? "low" : "all"}
      options={[
        { value: "all", label: `${t("All")} ${formatNumber(all)}` },
        { value: "low", label: `${t("materials.runningLow")} ${formatNumber(low)}` },
      ]}
      onChange={(next) => router.replace(next === "low" ? "/materials?stock=low" : "/materials")}
    />
  );
}

type StockSnapshot = { rows: SpoolRead[]; readAt: number };

function SpoolmanCatalog({
  snapshot,
  scope,
  loading,
  problem,
  children,
}: {
  snapshot: StockSnapshot | null;
  scope: string | null;
  loading: boolean;
  problem: string | null;
  children: ReactNode;
}) {
  const { t } = useI18n();
  const rows = snapshot?.rows;
  const lowOnly = useSearchParams().get("stock") === "low";
  const config = useVaultConfig({ retry: false });
  const currency = config.isError ? null : (config.data?.currency ?? null);
  const sorted = useMemo(() => rows?.toSorted((a, b) => a.id - b.id) ?? [], [rows]);
  const low = useMemo(() => sorted.filter(runsLow), [sorted]);

  return (
    <SpoolCatalog
      spools={snapshot && (lowOnly ? low : sorted)}
      total={sorted.length}
      describe={catalogSpool}
      scope={scope}
      view={lowOnly ? "low" : "all"}
      loading={loading}
      observation={snapshot && <Observation readAt={snapshot.readAt} failed={problem !== null} />}
      filter={
        snapshot &&
        sorted.length > 0 && <StockFilter lowOnly={lowOnly} all={sorted.length} low={low.length} />
      }
      empty={
        sorted.length > 0
          ? { title: t("materials.noneLow") }
          : { title: t("materials.empty"), description: t("materials.emptyHelp") }
      }
      last={{
        label: t("Cost per kg"),
        headClass: "",
        cellClass: "@min-[56rem]/page:text-end tabular-nums",
        render: (spool) => (
          <>
            <span
              aria-hidden
              className="block text-xs text-muted-foreground @min-[56rem]/page:hidden"
            >
              {t("Cost per kg")}
            </span>
            <CostPerKg cost={spool.cost_per_kg} currency={currency} />
          </>
        ),
      }}
    >
      {children}
    </SpoolCatalog>
  );
}

function Observation({ readAt, failed }: { readAt: number; failed: boolean }) {
  const { t, locale } = useI18n();
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 30_000);
    return () => window.clearInterval(timer);
  }, []);
  const read = new Date(readAt);
  const stamp = read.toISOString();
  const age = timeAgo(stamp);
  // An old empty response is just as stale as an old populated response.
  const stale = failed || now - readAt >= SPOOL_STOCK_MAX_AGE_MS;
  return (
    <p className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground">
      <span>{t("materials.source")}</span>
      <time
        dateTime={stamp}
        title={new Intl.DateTimeFormat(locale, { dateStyle: "medium", timeStyle: "short" }).format(
          read,
        )}
      >
        {t("materials.lastRead", { age })}
      </time>
      {stale && <span className="font-medium text-warning">{t("materials.stale")}</span>}
    </p>
  );
}

function SpoolmanInventory({ session }: { session: number }) {
  const { t } = useI18n();
  const status = useMaterialsSpoolmanStatus(session);
  const [confirmed, setConfirmed] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const refreshInFlight = useRef(false);
  const attached = useRef(true);
  useEffect(() => {
    attached.current = true;
    return () => {
      attached.current = false;
    };
  }, []);
  const settingsError = parseApiError(status.error).status;
  const denied = settingsError === 401 || settingsError === 403;
  const changed = settingsError === 412;
  if (status.isSuccess && status.isFetchedAfterMount && !confirmed) setConfirmed(true);
  if ((denied || changed) && confirmed) setConfirmed(false);
  const configured = confirmed && !denied && !changed ? status.data : undefined;
  const base = configured?.enabled && configured.base_url ? configured : null;
  const inventory = useConfirmedSpools(session, base);
  const result = inventory.data;
  let snapshot: StockSnapshot | null = null;
  let refused: 401 | 403 | 412 | null = null;
  if (result) {
    if (result.kind === "available") snapshot = result;
    else refused = result.status;
  }
  const pending = refreshing || status.isFetching || inventory.isFetching;

  async function refresh() {
    if (pending || refreshInFlight.current) return;
    refreshInFlight.current = true;
    setRefreshing(true);
    try {
      const current = await status.refetch({ cancelRefetch: false });
      if (
        attached.current &&
        getSessionVersion() === session &&
        current.isSuccess &&
        current.data?.enabled &&
        base &&
        current.data.edit_epoch === base.edit_epoch &&
        current.data.edit_version === base.edit_version
      )
        await inventory.refetch({ cancelRefetch: false });
      // When settings changed, the next render loads the new conditional query.
    } finally {
      refreshInFlight.current = false;
      if (attached.current) setRefreshing(false);
    }
  }

  const settings = (
    <Link
      href="/settings?section=spoolman"
      className={buttonVariants({ variant: "outline", size: "sm" })}
    >
      {t("materials.connectionSettings")}
    </Link>
  );
  const error = status.error ?? inventory.error;
  const problem =
    denied || refused === 401 || refused === 403
      ? t("materials.accessUnavailable")
      : changed || refused === 412
        ? t("materials.settingsChanged")
        : error
          ? spoolmanErrorMessage(error)
          : null;

  const unconnected = configured !== undefined && base === null && !problem;

  return (
    <PageContainer className="space-y-4">
      <PageHeader
        title={t("nav.materials")}
        actions={
          <>
            {configured && !refused && <MigrationPreview key={configured.edit_epoch} />}
            {!unconnected && settings}
            <Button
              type="button"
              variant="outline"
              size="sm"
              aria-disabled={pending}
              aria-busy={pending}
              className="aria-disabled:opacity-50"
              onClick={() => void refresh()}
            >
              <RefreshCw className="size-4" aria-hidden />
              {t("Refresh")}
            </Button>
          </>
        }
      />
      {unconnected ? (
        <Card>
          <EmptyState
            icon={FilamentSpool}
            title={t("materials.empty")}
            description={t("materials.connectHelp")}
            action={
              <Link href="/settings?section=spoolman" className={buttonVariants({})}>
                {t("materials.connect")}
              </Link>
            }
          />
        </Card>
      ) : (
        <SpoolmanCatalog
          snapshot={snapshot}
          scope={snapshot && base ? JSON.stringify([base.edit_epoch, base.edit_version]) : null}
          problem={problem}
          loading={!snapshot && !problem && (!configured || base !== null)}
        >
          {problem && <ErrorState message={problem} title={t("materials.unavailable")} />}
        </SpoolmanCatalog>
      )}
    </PageContainer>
  );
}

function Inventory({ session }: { session: number }) {
  const inventory = useInventory();
  return inventory.data?.source === "spoolman" ? (
    <SpoolmanInventory session={session} />
  ) : (
    <LocalInventory read={inventory} />
  );
}

export default function MaterialsPage() {
  const { t } = useI18n();
  const { verified, refresh } = useAuth();
  const session = useSpoolmanAdministrator();
  if (session !== null && verified === true) return <Inventory key={session} session={session} />;
  return (
    <PageContainer>
      <PageHeader title={t("nav.materials")} />
      <ErrorState
        message={t(
          session === null ? "materials.accessUnavailable" : "workshop.sessionUnavailable",
        )}
        retryLabel={t("Retry")}
        onRetry={session === null ? undefined : () => void refresh().catch(() => undefined)}
      />
    </PageContainer>
  );
}
