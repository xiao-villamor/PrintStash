import { FilamentSpool } from "@/components/ui/filament-spool";
import { RefreshCw, Search, SearchX } from "lucide-react";
import { useEffect, useId, useMemo, useRef, useState, type ReactNode } from "react";
import { Button, buttonVariants } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Segmented } from "@/components/ui/segmented";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState } from "@/components/ui/empty-state";
import { ErrorState } from "@/components/ui/error-state";
import { Input } from "@/components/ui/input";
import { PageContainer } from "@/components/ui/page-container";
import { PageHeader } from "@/components/ui/page-header";
import {
  buildSpoolSearchIndex,
  isLowSpool,
  spoolDisplayColor,
  spoolFillPercent,
  spoolMatcher,
  spoolWeight,
} from "@/features/printers/spool-display";
import { SpoolFillMeter } from "@/features/printers/spool-fill-meter";
import { useAuth } from "@/lib/auth-context";
import { formatCurrency } from "@/lib/currency";
import { parseApiError } from "@/lib/errors";
import { formatCost, formatNumber, formatPercent, timeAgo } from "@/lib/format";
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

const PAGE_SIZE = 50;

function NotRecorded() {
  const { t } = useI18n();
  return (
    <span className="text-muted-foreground">
      <span aria-hidden>—</span>
      <span className="sr-only">{t("Unknown")}</span>
    </span>
  );
}

function SpoolRow({ spool, currency }: { spool: SpoolRead; currency: string | null }) {
  const { t, locale } = useI18n();
  const color = spoolDisplayColor(spool.color_hex, locale);
  const name = spool.name?.trim();
  const filament = spool.filament_name?.trim();
  const fill = spoolFillPercent(spool);
  const cell = "min-w-0 align-top wrap-anywhere @min-[56rem]/page:px-3 @min-[56rem]/page:py-2";
  const label = "block text-xs text-muted-foreground @min-[56rem]/page:hidden";
  return (
    <tr className="border-t border-border @max-[56rem]/page:grid @max-[56rem]/page:grid-cols-2 @max-[56rem]/page:gap-3 @max-[56rem]/page:p-4">
      <th
        scope="row"
        className={`${cell} col-span-full text-start font-medium @min-[56rem]/page:font-normal`}
      >
        <span className="block font-mono text-xs text-muted-foreground">#{spool.id}</span>
        {name || filament || t("Spool")}
        {name && filament && name !== filament && (
          <span className="block text-xs text-muted-foreground">{filament}</span>
        )}
      </th>
      <td className={cell}>
        <span aria-hidden className={label}>
          {t("Material")}
        </span>
        {spool.material?.trim() || <NotRecorded />}
      </td>
      <td className={cell}>
        <span aria-hidden className={label}>
          {t("Manufacturer")}
        </span>
        {spool.vendor_name?.trim() || <NotRecorded />}
      </td>
      <td className={cell}>
        <span aria-hidden className={label}>
          {t("Color")}
        </span>
        {color ? (
          <span className="flex items-center gap-2" title={color.hex}>
            <span
              aria-hidden
              className="size-5 shrink-0 rounded-full border border-border-strong"
              style={{ backgroundColor: color.hex }}
            />
            {color.label}
          </span>
        ) : (
          <NotRecorded />
        )}
      </td>
      <td className={cell}>
        <span aria-hidden className={label}>
          {t("materials.storageLocation")}
        </span>
        {spool.location?.trim() || <NotRecorded />}
      </td>
      <td className={`${cell} @min-[56rem]/page:text-end`}>
        <span aria-hidden className={label}>
          {t("materials.remaining")}
        </span>
        <span className="block tabular-nums">{spoolWeight(spool.remaining_weight)}</span>
        {fill !== null && (
          <span className="@min-[56rem]/page:ms-auto mt-1.5 flex max-w-36 items-center gap-2">
            <SpoolFillMeter percent={fill} className="min-w-0 flex-1" />
            <span
              className={`w-9 shrink-0 text-end font-mono text-xs tabular-nums ${
                isLowSpool(fill) ? "font-medium text-warning" : "text-muted-foreground"
              }`}
            >
              {formatPercent(Math.round(fill))}
            </span>
          </span>
        )}
      </td>
      <td className={`${cell} @min-[56rem]/page:text-end tabular-nums`}>
        <span aria-hidden className={label}>
          {t("Cost per kg")}
        </span>
        {spool.cost_per_kg === null ? (
          <NotRecorded />
        ) : currency === null ? (
          formatCost(spool.cost_per_kg)
        ) : (
          formatCurrency(spool.cost_per_kg, currency)
        )}
      </td>
    </tr>
  );
}

function runsLow(spool: SpoolRead): boolean {
  const fill = spoolFillPercent(spool);
  return fill !== null && isLowSpool(fill);
}

function SpoolTableHead() {
  const { t } = useI18n();
  return (
    <thead className="@max-[56rem]/page:sr-only bg-muted/40 text-xs wrap-anywhere text-muted-foreground">
      <tr className="text-start">
        <th scope="col" className="w-1/5 px-3 py-2 text-start font-medium">
          {t("Spool")}
        </th>
        <th scope="col" className="px-3 py-2 text-start font-medium">
          {t("Material")}
        </th>
        <th scope="col" className="w-36 px-3 py-2 text-start font-medium">
          {t("Manufacturer")}
        </th>
        <th scope="col" className="px-3 py-2 text-start font-medium">
          {t("Color")}
        </th>
        <th scope="col" className="w-1/5 px-3 py-2 text-start font-medium">
          {t("materials.storageLocation")}
        </th>
        <th scope="col" className="w-32 px-3 py-2 text-end font-medium">
          {t("materials.remaining")}
        </th>
        <th scope="col" className="px-3 py-2 text-end font-medium">
          {t("Cost per kg")}
        </th>
      </tr>
    </thead>
  );
}

function StockFilter({
  lowOnly,
  all,
  low,
  onChange,
}: {
  lowOnly: boolean;
  all: number;
  low: number;
  onChange: () => void;
}) {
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
      onChange={(next) => {
        onChange();
        router.replace(next === "low" ? "/materials?stock=low" : "/materials");
      }}
    />
  );
}

type StockSnapshot = { rows: SpoolRead[]; readAt: number };

function Catalog({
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
  const { t, locale } = useI18n();
  const titleId = useId();
  const rows = snapshot?.rows;
  const lowOnly = useSearchParams().get("stock") === "low";
  const config = useVaultConfig({ retry: false });
  const currency = config.isError ? null : (config.data?.currency ?? null);
  const [search, setSearch] = useState("");
  const [visible, setVisible] = useState(PAGE_SIZE);
  const [previousScope, setPreviousScope] = useState(scope);
  if (previousScope !== scope) {
    setPreviousScope(scope);
    setSearch("");
    setVisible(PAGE_SIZE);
  }
  const sorted = useMemo(() => rows?.toSorted((a, b) => a.id - b.id) ?? [], [rows]);
  const index = useMemo(() => buildSpoolSearchIndex(sorted, locale), [sorted, locale]);
  const low = useMemo(() => sorted.filter(runsLow), [sorted]);
  const filtered = useMemo(() => {
    const stock = lowOnly ? low : sorted;
    if (!search.trim()) return stock;
    const matches = spoolMatcher(index, search, locale);
    return stock.filter(({ id }) => matches(id));
  }, [index, locale, low, lowOnly, search, sorted]);

  return (
    <Card role="region" aria-labelledby={titleId} className="overflow-hidden">
      <div className="flex flex-wrap items-center justify-between gap-3 border-b px-4 py-4 sm:px-5">
        <div className="min-h-9">
          <h2 id={titleId} className="text-sm font-semibold">
            {t("materials.inventory")}
          </h2>
          {snapshot && <Observation readAt={snapshot.readAt} failed={problem !== null} />}
        </div>
        {snapshot && sorted.length > 0 && (
          <StockFilter
            lowOnly={lowOnly}
            all={sorted.length}
            low={low.length}
            onChange={() => setVisible(PAGE_SIZE)}
          />
        )}
      </div>
      <div className="flex flex-wrap items-center justify-between gap-3 border-b bg-muted/30 p-3">
        <div className="relative w-full sm:max-w-sm">
          <Search
            aria-hidden
            className="pointer-events-none absolute start-3 top-1/2 size-4 -translate-y-1/2 text-muted-foreground"
          />
          <Input
            type="search"
            className="ps-9"
            value={snapshot ? search : ""}
            disabled={!snapshot}
            aria-label={t("materials.search")}
            placeholder={t("materials.search")}
            onChange={(event) => {
              setSearch(event.currentTarget.value);
              setVisible(PAGE_SIZE);
            }}
          />
        </div>
        {snapshot && (
          <p role="status" className="text-sm text-muted-foreground">
            {t("materials.shownCount", {
              shown: formatNumber(Math.min(visible, filtered.length)),
              count: formatNumber(filtered.length),
            })}
          </p>
        )}
      </div>
      {children}
      {snapshot && filtered.length === 0 && (
        <EmptyState
          icon={!rows?.length || !search.trim() ? FilamentSpool : SearchX}
          title={t(
            !rows?.length
              ? "materials.empty"
              : search.trim()
                ? "materials.noMatches"
                : "materials.noneLow",
          )}
          description={rows?.length ? undefined : t("materials.emptyHelp")}
        />
      )}
      {(loading || (snapshot && filtered.length > 0)) && (
        <div className="overflow-x-auto">
          {loading && (
            <p role="status" className="sr-only">
              {t("Loading…")}
            </p>
          )}
          <table aria-busy={loading} className="w-full table-fixed text-sm">
            <caption className="sr-only">{t("materials.inventory")}</caption>
            <SpoolTableHead />
            <tbody>
              {loading
                ? ["first", "second", "third"].map((row) => (
                    <tr key={row} aria-hidden className="border-t border-border">
                      {[
                        "spool",
                        "material",
                        "manufacturer",
                        "color",
                        "location",
                        "remaining",
                        "cost",
                      ].map((column) => (
                        <td key={column} className="h-13 px-3 py-2 align-top">
                          <Skeleton
                            className={
                              column === "remaining" || column === "cost"
                                ? "ms-auto h-4 w-1/2"
                                : "h-4 w-3/4"
                            }
                          />
                          {column === "spool" && <Skeleton className="mt-1 h-3 w-1/2" />}
                        </td>
                      ))}
                    </tr>
                  ))
                : filtered
                    .slice(0, visible)
                    .map((spool) => <SpoolRow key={spool.id} spool={spool} currency={currency} />)}
            </tbody>
          </table>
        </div>
      )}
      {snapshot && filtered.length > PAGE_SIZE && (
        <div className="border-t p-3">
          <Button
            type="button"
            variant="outline"
            size="sm"
            aria-disabled={visible >= filtered.length}
            className="aria-disabled:opacity-50"
            onClick={() => {
              if (visible < filtered.length) setVisible(visible + PAGE_SIZE);
            }}
          >
            {t("Show more")}
          </Button>
        </div>
      )}
    </Card>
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

function InventoryPage({ session }: { session: number }) {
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
        <Catalog
          snapshot={snapshot}
          scope={snapshot && base ? JSON.stringify([base.edit_epoch, base.edit_version]) : null}
          problem={problem}
          loading={!snapshot && !problem && (!configured || base !== null)}
        >
          {problem && <ErrorState message={problem} title={t("materials.unavailable")} />}
        </Catalog>
      )}
    </PageContainer>
  );
}

export default function MaterialsPage() {
  const { t } = useI18n();
  const { verified, refresh } = useAuth();
  const session = useSpoolmanAdministrator();
  if (session !== null && verified === true)
    return <InventoryPage key={session} session={session} />;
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
