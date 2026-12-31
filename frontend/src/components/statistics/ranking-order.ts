import type { SortState } from "@/lib/table-sort";

/** A ranking's columns: the figure it ranks by, the name, or a supporting figure. */
export type RankingColumn = "measure" | "name" | `column-${number}`;
export type RankingOrder = SortState<RankingColumn>;

export const LARGEST_FIRST: RankingOrder = { key: "measure", direction: "desc" };

export function isLargestFirst(order: RankingOrder) {
  return order.key === LARGEST_FIRST.key && order.direction === LARGEST_FIRST.direction;
}
