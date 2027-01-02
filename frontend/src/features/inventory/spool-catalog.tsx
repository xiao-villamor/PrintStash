import { Search, SearchX } from "lucide-react";
import { useId, useMemo, useRef, useState, type ReactNode, type RefObject } from "react";

import { FilamentSpool as ColorSpool } from "@/components/filament-spool";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { EmptyState } from "@/components/ui/empty-state";
import { FilamentSpool } from "@/components/ui/filament-spool";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import {
  buildSpoolSearchIndex,
  isLowSpool,
  spoolDisplayColor,
  spoolMatcher,
  spoolWeight,
} from "@/features/printers/spool-display";
import { SpoolFillMeter } from "@/features/printers/spool-fill-meter";
import { formatNumber, formatPercent } from "@/lib/format";
import { uiText } from "@/lib/locale";
import { useI18n } from "@/lib/i18n";

const PAGE_SIZE = 50;
const cellClass =
  "min-w-0 align-middle wrap-anywhere @min-[56rem]/page:px-3 @min-[56rem]/page:py-2";

/** One physical spool as the catalog lists it, whichever inventory it comes from. */
export interface CatalogSpool {
  id: number;
  name: string | null;
  filament_name: string | null;
  material: string | null;
  vendor_name: string | null;
  color_hex: string | null;
  location: string | null;
  remaining: number | null;
  keywords?: string;
  liveUsage?: string;
  meters?: number | null;
  fill: number | null;
}

interface LastColumn<T> {
  label: string;
  headClass: string;
  cellClass: string;
  render: (spool: T) => ReactNode;
}

function NotRecorded() {
  const { t } = useI18n();
  return (
    <span className="text-muted-foreground">
      <span aria-hidden>—</span>
      <span className="sr-only">{t("Unknown")}</span>
    </span>
  );
}

function Fact({
  label,
  className,
  children,
}: {
  label: string;
  className?: string;
  children: ReactNode;
}) {
  return (
    <td className={`${cellClass} ${className ?? ""}`}>
      <span aria-hidden className="block text-xs text-muted-foreground @min-[56rem]/page:hidden">
        {label}
      </span>
      {children}
    </td>
  );
}

function SpoolRow({ spool, children }: { spool: CatalogSpool; children: ReactNode }) {
  const { t, locale } = useI18n();
  const color = spoolDisplayColor(spool.color_hex, locale);
  const name = spool.name?.trim();
  const filament = spool.filament_name?.trim();
  return (
    <tr className="border-t border-border hover:bg-muted/40 focus-within:bg-muted/40 @max-[56rem]/page:grid @max-[56rem]/page:grid-cols-2 @max-[56rem]/page:gap-3 @max-[56rem]/page:p-4">
      <th scope="row" className={`${cellClass} col-span-full text-start font-medium`}>
        <span>{name || filament || t("Spool")}</span>
        <span className="block text-xs tabular-nums text-muted-foreground">#{spool.id}</span>
        {name && filament && name !== filament && (
          <span className="block text-xs text-muted-foreground">{filament}</span>
        )}
      </th>
      <Fact label={t("Material")}>{spool.material?.trim() || <NotRecorded />}</Fact>
      <Fact label={t("Manufacturer")}>{spool.vendor_name?.trim() || <NotRecorded />}</Fact>
      <Fact label={t("Color")}>
        {color ? (
          <span className="flex items-center gap-2" title={color.hex}>
            <span aria-hidden>
              <ColorSpool colorHex={spool.color_hex} className="size-6" />
            </span>
            {color.label}
          </span>
        ) : (
          <NotRecorded />
        )}
      </Fact>
      <Fact label={t("materials.storageLocation")}>
        {spool.location?.trim() || <NotRecorded />}
      </Fact>
      <Fact label={t("materials.remaining")} className="@min-[56rem]/page:text-end">
        <span className="block tabular-nums">{spoolWeight(spool.remaining)}</span>
        {spool.liveUsage && (
          <span className="block text-xs tabular-nums text-muted-foreground">
            {spool.liveUsage}
          </span>
        )}
        {spool.meters != null && (
          <span className="block text-xs tabular-nums text-muted-foreground">
            {new Intl.NumberFormat(locale, {
              style: "unit",
              unit: "meter",
              maximumFractionDigits: 2,
            }).format(spool.meters)}
          </span>
        )}
        {spool.fill !== null && (
          <span className="@min-[56rem]/page:ms-auto mt-1.5 flex max-w-36 items-center gap-2">
            <SpoolFillMeter percent={spool.fill} className="min-w-0 flex-1" />
            <span
              className={`w-9 shrink-0 text-end font-mono text-xs tabular-nums ${
                isLowSpool(spool.fill) ? "font-medium text-warning" : "text-muted-foreground"
              }`}
            >
              {formatPercent(Math.round(spool.fill))}
            </span>
          </span>
        )}
      </Fact>
      {children}
    </tr>
  );
}

function SpoolTableHead({ last }: { last: Pick<LastColumn<never>, "label" | "headClass"> }) {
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
        <th scope="col" className={`px-3 py-2 text-end font-medium ${last.headClass}`}>
          {last.label}
        </th>
      </tr>
    </thead>
  );
}

function LoadingRows() {
  return ["first", "second", "third"].map((row) => (
    <tr key={row} aria-hidden className="border-t border-border">
      {["spool", "material", "manufacturer", "color", "location", "remaining", "last"].map(
        (column) => (
          <td key={column} className="h-13 px-3 py-2 align-top">
            <Skeleton
              className={
                column === "remaining" || column === "last" ? "ms-auto h-4 w-1/2" : "h-4 w-3/4"
              }
            />
            {column === "spool" && <Skeleton className="mt-1 h-3 w-1/2" />}
          </td>
        ),
      )}
    </tr>
  ));
}

function SpoolSearch({
  input,
  value,
  disabled,
  onChange,
}: {
  input: RefObject<HTMLInputElement | null>;
  value: string;
  disabled: boolean;
  onChange: (value: string) => void;
}) {
  const { t } = useI18n();
  return (
    <div className="relative w-full sm:max-w-sm">
      <Search
        aria-hidden
        className="pointer-events-none absolute start-3 top-1/2 size-4 -translate-y-1/2 text-muted-foreground"
      />
      <Input
        type="search"
        ref={input}
        className="ps-9"
        value={value}
        disabled={disabled}
        aria-label={t("materials.search")}
        placeholder={t("materials.search")}
        onChange={(event) => onChange(event.currentTarget.value)}
      />
    </div>
  );
}

interface SpoolCatalogProps<T extends { id: number }> {
  spools: readonly T[] | null;
  total: number;
  describe: (spool: T) => CatalogSpool;
  scope: string | null;
  view: string;
  loading: boolean;
  observation?: ReactNode;
  filter?: ReactNode;
  resetFilters?: () => void;
  filtersActive?: boolean;
  controls?: ReactNode;
  groupBy?: (spool: T) => string | null;
  empty: { title: string; description?: string };
  last: LastColumn<T>;
  headingRef?: RefObject<HTMLHeadingElement | null>;
  children?: ReactNode;
}

/** The searchable table of spools. Its owner reads the stock and decides what each row can do. */
export function SpoolCatalog<T extends { id: number }>({
  spools,
  total,
  describe,
  scope,
  view,
  loading,
  observation,
  filter,
  resetFilters,
  filtersActive,
  controls,
  groupBy,
  empty,
  last,
  headingRef,
  children,
}: SpoolCatalogProps<T>) {
  const { t, locale } = useI18n();
  const titleId = useId();
  const input = useRef<HTMLInputElement>(null);
  const [search, setSearch] = useState("");
  function changeSearch(value: string) {
    setSearch(value);
    setVisible(PAGE_SIZE);
  }
  const [visible, setVisible] = useState(PAGE_SIZE);
  const [shown, setShown] = useState({ scope, view });
  if (shown.scope !== scope || shown.view !== view) {
    if (shown.scope !== scope) setSearch("");
    setVisible(PAGE_SIZE);
    setShown({ scope, view });
  }
  const rows = useMemo(
    () => spools?.map((spool) => ({ spool, facts: describe(spool) })) ?? [],
    [describe, spools],
  );
  const index = useMemo(
    () =>
      buildSpoolSearchIndex(
        rows.map(({ facts }) =>
          facts.keywords ? { ...facts, name: [facts.name, facts.keywords].join(" ") } : facts,
        ),
        locale,
      ),
    [locale, rows],
  );
  const searching = search.trim() !== "" && total > 0;
  const filtered = useMemo(() => {
    if (!search.trim()) return rows;
    const matches = spoolMatcher(index, search, locale);
    return rows.filter(({ facts }) => matches(facts.id));
  }, [index, locale, rows, search]);

  return (
    <Card role="region" aria-labelledby={titleId} className="overflow-hidden">
      <div className="flex flex-wrap items-center justify-between gap-3 border-b px-4 py-4 sm:px-5">
        <div className="min-h-9">
          <h2
            id={titleId}
            ref={headingRef}
            tabIndex={headingRef ? -1 : undefined}
            className="rounded-sm text-sm font-semibold focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          >
            {t("materials.inventory")}
          </h2>
          {observation}
        </div>
        {filter}
      </div>
      <div className="flex flex-wrap items-center gap-2 border-b bg-muted/30 p-3">
        <SpoolSearch
          input={input}
          value={spools ? search : ""}
          disabled={!spools}
          onChange={changeSearch}
        />
        {controls}
        {resetFilters && (filtersActive || search) && (
          <Button
            type="button"
            variant="ghost"
            size="sm"
            onClick={() => {
              changeSearch("");
              resetFilters();
              input.current?.focus();
            }}
          >
            {uiText("Clear filters")}
          </Button>
        )}
        {spools && (
          <p role="status" className="ms-auto text-sm tabular-nums text-muted-foreground">
            {t("materials.shownCount", {
              shown: formatNumber(Math.min(visible, filtered.length)),
              count: formatNumber(resetFilters ? total : filtered.length),
            })}
          </p>
        )}
      </div>
      {children}
      {spools && filtered.length === 0 && (
        <EmptyState
          icon={searching ? SearchX : FilamentSpool}
          title={searching ? t("materials.noMatches") : empty.title}
          description={searching ? undefined : empty.description}
        />
      )}
      {(loading || (spools && filtered.length > 0)) && (
        <div className="overflow-x-auto">
          {loading && (
            <p role="status" className="sr-only">
              {t("Loading…")}
            </p>
          )}
          <table aria-busy={loading} className="w-full table-fixed text-sm">
            <caption className="sr-only">{t("materials.inventory")}</caption>
            <SpoolTableHead last={last} />
            {loading ? (
              <tbody>
                <LoadingRows />
              </tbody>
            ) : (
              <StockRows rows={filtered} visible={visible} last={last} groupBy={groupBy} />
            )}
          </table>
        </div>
      )}
      {spools && filtered.length > PAGE_SIZE && (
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

function StockRows<T extends { id: number }>({
  rows,
  visible,
  last,
  groupBy,
}: {
  rows: { spool: T; facts: CatalogSpool }[];
  visible: number;
  last: LastColumn<T>;
  groupBy?: (spool: T) => string | null;
}) {
  const { t, locale } = useI18n();
  const groups = new Map<string | null, typeof rows>();
  for (const row of rows) {
    const key = groupBy?.(row.spool) ?? null;
    const existing = groups.get(key);
    if (existing) existing.push(row);
    else groups.set(key, [row]);
  }
  let left = visible;
  const sections: ReactNode[] = [];
  for (const [key, items] of [...groups].sort(([a], [b]) =>
    (a ?? "").localeCompare(b ?? "", locale),
  )) {
    if (left <= 0) break;
    const page = items.slice(0, left);
    left -= page.length;
    sections.push(
      <tbody key={JSON.stringify(key)}>
        {groupBy && (
          <tr className="border-t bg-muted/40">
            <th
              scope="rowgroup"
              colSpan={7}
              className="px-3 py-2 text-start font-medium wrap-anywhere"
            >
              {key ?? t("Unknown")}{" "}
              <span className="ms-2 text-xs tabular-nums text-muted-foreground">
                {formatNumber(items.length)} ·{" "}
                {spoolWeight(items.reduce((sum, row) => sum + (row.facts.remaining ?? 0), 0))}
              </span>
            </th>
          </tr>
        )}
        {page.map(({ spool, facts }) => (
          <SpoolRow key={spool.id} spool={facts}>
            <td className={`${cellClass} ${last.cellClass}`}>{last.render(spool)}</td>
          </SpoolRow>
        ))}
      </tbody>,
    );
  }
  return sections;
}
