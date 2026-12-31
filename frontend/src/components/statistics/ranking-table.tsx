import { useState, type ReactNode } from "react";

import { Reading } from "@/components/statistics/figure";
import { RankBand } from "@/components/statistics/ranking-list";
import {
  LARGEST_FIRST,
  type RankingColumn,
  type RankingOrder,
} from "@/components/statistics/ranking-order";
import { useRankGlide } from "@/components/statistics/use-rank-motion";
import { namedFirst } from "@/lib/statistics-readings";
import { SortableHeader } from "@/components/statistics/sortable-header";
import { StatsPanel } from "@/components/statistics/stats-panel";
import type { RankingTotals } from "@/lib/api/analytics";
import { formatNumber } from "@/lib/format";
import { uiText } from "@/lib/locale";
import { nextSort, sortRows } from "@/lib/table-sort";
import { cn } from "@/lib/utils";
import "./ranking-table.css";

/** A supporting figure: how it reads, and what it sorts by. */
export interface RankingCell {
  shown: string;
  value: number | null;
}

export interface RankingRow {
  key: string;
  name: ReactNode;
  /** The name as text, for sorting by name. */
  label: string;
  /** A muted second line, such as a brand or a collection path. */
  detail?: string | null;
  /** The group has no name to show; it reads quieter and ranks after named groups. */
  unknown?: boolean;
  /** The figure the table is ranked by; the bar shows its share of the leader. */
  measure: number;
  /** Further figures, one per extra column. */
  cells: RankingCell[];
}

const SHOWN = 8;

export interface RankingTableProps {
  title: string;
  nameLabel: string;
  measureLabel: string;
  formatMeasure: (value: number) => string;
  columns: string[];
  rows: RankingRow[];
  note?: string | null;
}

function sortedValue(row: RankingRow, column: RankingColumn) {
  if (column === "measure") return row.measure;
  if (column === "name") return row.label;
  return row.cells[Number(column.slice("column-".length))]?.value ?? null;
}

/** A ranking that holds every row, sorted here by whichever column is chosen. */
export function RankingTable(props: RankingTableProps) {
  const [order, setOrder] = useState(LARGEST_FIRST);
  return <OrderedRankingTable {...props} order={order} onOrder={setOrder} />;
}

/**
 * One ranked list as a compact table: rank, the name on a band measured
 * against the leader, the ranked figure, its share of the whole, then the
 * supporting figures. Groups without a name rank after the named ones. Its
 * owner holds the order; `whole` describes the groups that `rows` leaves out.
 */
export function OrderedRankingTable({
  title,
  nameLabel,
  measureLabel,
  formatMeasure,
  columns,
  rows,
  whole,
  order: sort,
  onOrder,
  notice,
  note,
}: RankingTableProps & {
  whole?: RankingTotals | null;
  order: RankingOrder;
  onOrder: (change: (current: RankingOrder) => RankingOrder) => void;
  notice?: ReactNode;
}) {
  const body = useRankGlide<HTMLTableSectionElement>();
  const counted = rows.filter((row) => row.measure > 0);
  const ranked = sortRows(counted, (row) => sortedValue(row, sort.key), sort.direction);
  const shown = namedFirst(ranked).slice(0, SHOWN);
  const leader = whole?.largest ?? Math.max(0, ...counted.map((row) => row.measure));
  const total = whole?.total ?? counted.reduce((sum, row) => sum + row.measure, 0);
  const groups = whole?.groups ?? ranked.length;
  const sortLabel =
    sort.key === "measure"
      ? measureLabel
      : sort.key === "name"
        ? nameLabel
        : (columns[Number(sort.key.slice("column-".length))] ?? measureLabel);
  const header = (key: RankingColumn, label: string, align: "start" | "end", className: string) => (
    <SortableHeader
      key={key}
      label={label}
      active={sort.key === key}
      direction={sort.direction}
      align={align}
      className={className}
      onSort={() => onOrder((current) => nextSort(current, key, key === "name" ? "asc" : "desc"))}
    />
  );
  return (
    <StatsPanel
      title={title}
      status={
        groups > SHOWN
          ? uiText("stats.rankedTop", { shown: SHOWN, total: groups, measure: sortLabel })
          : uiText("stats.rankedBy", { measure: sortLabel })
      }
    >
      {notice}
      {shown.length === 0 ? (
        <p className="px-4 py-6 text-sm text-muted-foreground">
          {note ?? uiText("No data for this period")}
        </p>
      ) : (
        <div className="@container/ranking overflow-x-auto pb-3">
          <table className="ranking-table w-full text-sm">
            <thead>
              <tr className="text-left text-xs text-muted-foreground [&>th]:pt-4 [&>th]:pb-1.5">
                <th scope="col" className="w-10 pl-4 pr-1 font-medium">
                  <span className="sr-only">{uiText("stats.rank")}</span>
                </th>
                {header("name", nameLabel, "start", "pl-2.5 pr-2")}
                {header("measure", measureLabel, "end", "w-0 whitespace-nowrap px-2")}
                <th scope="col" className="w-0 whitespace-nowrap px-2 text-right font-medium">
                  {uiText("stats.share")}
                </th>
                {columns.map((column, index) =>
                  header(
                    `column-${index}`,
                    column,
                    "end",
                    index === columns.length - 1
                      ? "w-0 whitespace-nowrap pl-4 pr-4"
                      : "w-0 whitespace-nowrap px-4",
                  ),
                )}
              </tr>
            </thead>
            <tbody ref={body}>
              {shown.map((row, index) => (
                <tr key={row.key} data-rank={row.key} className="hover:bg-muted/50">
                  <td
                    className={cn(
                      "py-1 pl-4 pr-1 font-mono text-xs tabular-nums",
                      index === 0 && !row.unknown
                        ? "font-semibold text-foreground"
                        : "text-muted-foreground",
                    )}
                  >
                    {index + 1}
                  </td>
                  <th scope="row" className="max-w-0 py-1 pl-0 pr-2 text-left font-normal">
                    <RankBand fraction={row.measure / leader} muted={row.unknown}>
                      <div className="px-2.5 py-1.5">
                        <div
                          className={cn(
                            "truncate font-medium",
                            row.unknown && "font-normal text-muted-foreground",
                          )}
                          title={row.label}
                        >
                          {row.name}
                        </div>
                        {row.detail && (
                          <div className="truncate text-xs text-muted-foreground">{row.detail}</div>
                        )}
                      </div>
                    </RankBand>
                  </th>
                  <td className="whitespace-nowrap px-2 text-right" data-label={measureLabel}>
                    <Reading shown={formatMeasure(row.measure)} size="sm" />
                  </td>
                  <td
                    className="whitespace-nowrap px-2 text-right font-mono text-xs text-muted-foreground tabular-nums"
                    data-label={uiText("stats.share")}
                  >
                    {formatNumber(row.measure / total, {
                      style: "percent",
                      maximumFractionDigits: 0,
                    })}
                  </td>
                  {row.cells.map((cell, cellIndex) => (
                    <td
                      key={columns[cellIndex] ?? cellIndex}
                      className={
                        cellIndex === row.cells.length - 1
                          ? "whitespace-nowrap pl-4 pr-4 text-right font-mono tabular-nums"
                          : "whitespace-nowrap px-4 text-right font-mono tabular-nums"
                      }
                      data-label={columns[cellIndex]}
                    >
                      {cell.shown}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
          {note && <p className="px-4 pt-3 text-xs text-muted-foreground">{note}</p>}
        </div>
      )}
    </StatsPanel>
  );
}
