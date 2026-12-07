import type { ReactNode } from "react";

import { StatsPanel } from "@/components/statistics/stats-panel";
import { formatNumber } from "@/lib/format";
import { uiText } from "@/lib/locale";

export interface RankingRow {
  key: string;
  name: ReactNode;
  /** A muted second line, such as a brand or a collection path. */
  detail?: string | null;
  /** The figure the table is ranked by; the bar shows its share of the leader. */
  measure: number;
  /** Further figures, one per extra column, already formatted. */
  cells: string[];
}

const SHOWN = 8;

/**
 * One ranked list as a compact table: rank, name, the ranked figure with a
 * thin bar against the leader, then the supporting figures.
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
  const ranked = rows
    .filter((row) => row.measure > 0)
    .sort((left, right) => right.measure - left.measure);
  const shown = ranked.slice(0, SHOWN);
  const leader = shown[0]?.measure ?? 0;
  const total = ranked.reduce((sum, row) => sum + row.measure, 0);
  return (
    <StatsPanel
      title={title}
      status={
        ranked.length > SHOWN
          ? uiText("stats.rankedTop", { shown: SHOWN, total: ranked.length, measure: measureLabel })
          : uiText("stats.rankedBy", { measure: measureLabel })
      }
    >
      {shown.length === 0 ? (
        <p className="px-4 py-6 text-sm text-muted-foreground">
          {uiText("No data for this period")}
        </p>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead>
              <tr className="text-left text-xs text-muted-foreground">
                <th scope="col" className="w-10 py-2.5 pl-4 pr-1 font-medium">
                  <span className="sr-only">{uiText("stats.rank")}</span>
                </th>
                <th scope="col" className="px-2 font-medium">
                  {nameLabel}
                </th>
                <th scope="col" className="w-2/5 px-2 font-medium">
                  {measureLabel}
                </th>
                {columns.map((column, index) => (
                  <th
                    key={column}
                    scope="col"
                    className={
                      index === columns.length - 1
                        ? "pl-2 pr-4 text-right font-medium"
                        : "px-2 text-right font-medium"
                    }
                  >
                    {column}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {shown.map((row, index) => (
                <tr key={row.key} className="border-t hover:bg-muted/50">
                  <td className="py-2.5 pl-4 pr-1 font-mono text-xs text-muted-foreground tabular-nums">
                    {index + 1}
                  </td>
                  <th scope="row" className="max-w-0 px-2 text-left font-normal">
                    <div className="truncate font-medium">{row.name}</div>
                    {row.detail && (
                      <div className="truncate text-xs text-muted-foreground">{row.detail}</div>
                    )}
                  </th>
                  <td className="px-2">
                    <div className="flex items-center gap-2.5">
                      <div className="h-1.5 flex-1 rounded-full bg-muted">
                        <div
                          className="h-1.5 rounded-full bg-chart-blue"
                          style={{ width: `${(row.measure / leader) * 100}%` }}
                        />
                      </div>
                      <span className="w-20 text-right font-mono font-semibold tabular-nums">
                        {formatMeasure(row.measure)}
                      </span>
                      <span className="w-10 text-right font-mono text-xs text-muted-foreground tabular-nums">
                        {formatNumber(row.measure / total, {
                          style: "percent",
                          maximumFractionDigits: 0,
                        })}
                      </span>
                    </div>
                  </td>
                  {row.cells.map((cell, cellIndex) => (
                    <td
                      key={columns[cellIndex] ?? cellIndex}
                      className={
                        cellIndex === row.cells.length - 1
                          ? "pl-2 pr-4 text-right font-mono tabular-nums"
                          : "px-2 text-right font-mono tabular-nums"
                      }
                    >
                      {cell}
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
