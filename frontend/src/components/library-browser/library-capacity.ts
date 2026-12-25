import { libraryPageSize } from "@/features/library/browse";

/**
 * Layout-free hosts use a bounded fallback; browsers measure their first batch.
 * Later pages keep the measured size and use the server cursor.
 */
export const UNMEASURED_PAGE_SIZE = 24;

/** How many cards fill the reader's viewport below the first one matching `selector`. */
export function viewportPageSize(node: HTMLElement, columns: number, selector: string): number {
  const main = node.closest("main");
  const first = node.querySelector<HTMLElement>(selector);
  if (!main || !first || main.clientHeight === 0 || first.clientHeight === 0)
    return UNMEASURED_PAGE_SIZE;
  const firstRect = first.getBoundingClientRect();
  const rowGap = Number.parseFloat(getComputedStyle(first.parentElement!).rowGap);
  const gap = Number.isFinite(rowGap) ? rowGap : 0;
  const available = Math.max(0, main.getBoundingClientRect().bottom - firstRect.top);
  const rows = Math.max(1, Math.ceil((available + gap) / (firstRect.height + gap)));
  return libraryPageSize(columns, rows);
}
