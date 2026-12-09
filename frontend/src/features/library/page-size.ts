/** Browse's largest page. */
const BROWSE_PAGE_MAX = 100;

/**
 * Every page reads as many whole rows as browse allows, and at least the rows
 * the viewport shows. A cursor is bound to its page size, so the first page
 * sets it: a viewport-sized page made a large collection a read per screen.
 */
export function libraryPageSize(columns: number, viewportRows: number): number {
  const perRow = Math.max(1, columns);
  const wholeRows = Math.floor(BROWSE_PAGE_MAX / perRow) * perRow;
  return Math.min(BROWSE_PAGE_MAX, Math.max(perRow * viewportRows, wholeRows));
}
