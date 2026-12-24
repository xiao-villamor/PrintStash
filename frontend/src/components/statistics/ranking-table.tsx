import { useState, type ReactNode } from "react";

import { Reading } from "@/components/statistics/figure";
import { RankBand } from "@/components/statistics/ranking-list";
import { useRankGlide } from "@/components/statistics/use-rank-motion";
import { namedFirst } from "@/lib/statistics-readings";
import { SortableHeader } from "@/components/statistics/sortable-header";
import { StatsPanel } from "@/components/statistics/stats-panel";
import { formatNumber } from "@/lib/format";
import { uiText } from "@/lib/locale";
import { nextSort, sortRows, type SortState } from "@/lib/table-sort";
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

type SortKey = "measure" | "name" | `column-${number}`;

const SHOWN = 8;

/**
 * One ranked list as a compact table: rank, the name on a band measured
 * against the leader, the ranked figure, its share of the whole, then the
 * supporting figures. Groups without a name rank after the named ones.
 */
export function RankingTable({
  title,
  nameLabel,
  measureLabel,
  formatMeasure,
  columns,
  rows,
}: {
  title: string;
  nameLabel: string;
  measureLabel: string;
  formatMeasure: (value: number) => string;
  columns: string[];
  rows: RankingRow[];
}) {
  const [sort, setSort] = useState<SortState<SortKey>>({ key: "measure", direction: "desc" });
  const body = useRankGlide<HTMLTableSectionElement>();
  const counted = rows.filter((row) => row.measure > 0);
  const ranked = sortRows(
    counted,
    (row) => {
      if (sort.key === "measure") return row.measure;
      if (sort.key === "name") return row.label;
      return row.cells[Number(sort.key.slice("column-".length))]?.value ?? null;
    },
    sort.direction,
  );
  const shown = namedFirst(ranked).slice(0, SHOWN);
  const leader = Math.max(0, ...counted.map((row) => row.measure));
  const total = counted.reduce((sum, row) => sum + row.measure, 0);
  const sortLabel =
    sort.key === "measure"
      ? measureLabel
      : sort.key === "name"
        ? nameLabel
        : (columns[Number(sort.key.slice("column-".length))] ?? measureLabel);
  const header = (key: SortKey, label: string, align: "start" | "end", className: string) => (
    <SortableHeader
      key={key}
      label={label}
      active={sort.key === key}
      direction={sort.direction}
      align={align}
      className={className}
      onSort={() => setSort((current) => nextSort(current, key, key === "name" ? "asc" : "desc"))}
    />
  );
  return (
    <StatsPanel
      title={title}
      status={
        ranked.length > SHOWN
          ? uiText("stats.rankedTop", { shown: SHOWN, total: ranked.length, measure: sortLabel })
          : uiText("stats.rankedBy", { measure: sortLabel })
      }
    >
      {shown.length === 0 ? (
        <p className="px-4 py-6 text-sm text-muted-foreground">
          {uiText("No data for this period")}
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
        </div>
      )}
    </StatsPanel>
  );
}
