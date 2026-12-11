import { currentLocale } from "./locale";

/** A table or list ordered by one of its columns, either way. */
export type SortDirection = "asc" | "desc";

export interface SortState<Key extends string> {
  key: Key;
  direction: SortDirection;
}

export type SortValue = number | string | null;

/**
 * Rows ordered by `value`, keeping equal rows in their given order. Rows with
 * nothing to compare go last in either direction, so a gap never leads.
 */
export function sortRows<Row>(
  rows: readonly Row[],
  value: (row: Row) => SortValue,
  direction: SortDirection,
): Row[] {
  // Names compare as people read them: case aside, and "v10" after "v9".
  const text = new Intl.Collator(currentLocale(), { numeric: true, sensitivity: "base" });
  const sign = direction === "asc" ? 1 : -1;
  return rows
    .map((row, index) => ({ row, index, value: value(row) }))
    .sort((left, right) => {
      if (left.value === null || right.value === null) {
        if (left.value === right.value) return left.index - right.index;
        return left.value === null ? 1 : -1;
      }
      const order =
        Number.isFinite(left.value) && Number.isFinite(right.value)
          ? Number(left.value) - Number(right.value)
          : text.compare(String(left.value), String(right.value));
      return order === 0 ? left.index - right.index : sign * order;
    })
    .map(({ row }) => row);
}

/**
 * The next order after choosing `key`: the same column flips direction, a new
 * column starts from its natural direction (names A–Z, figures largest first).
 */
export function nextSort<Key extends string>(
  current: SortState<Key>,
  key: Key,
  natural: SortDirection,
): SortState<Key> {
  if (current.key !== key) return { key, direction: natural };
  return { key, direction: current.direction === "asc" ? "desc" : "asc" };
}
