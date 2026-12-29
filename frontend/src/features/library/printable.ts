import { infiniteQueryOptions, keepPreviousData, useInfiniteQuery } from "@tanstack/react-query";
import { listPrintable } from "@/lib/api/printable";
import { ApiError } from "@/lib/errors";
import { queryKeys } from "@/lib/query-client";
import type { PrintableModel, PrintablePage, PrintableParams } from "@/types/printable";

const REFRESH_MS = 30_000;
const ANSWERS_PER_PAGE = 8;
const FIRST_PAGE: string | null = null;

export function isReady(item: PrintableModel): boolean {
  return item.reasons.length === 0;
}

async function fillPage(
  params: PrintableParams,
  cursor: string | null,
  signal: AbortSignal,
): Promise<PrintablePage> {
  const wanted = (item: PrintableModel) => params.group === "check" || isReady(item);
  const items: PrintableModel[] = [];
  let page = await listPrintable(params, cursor, { signal });
  items.push(...page.items);
  for (let answers = 1; answers < ANSWERS_PER_PAGE; answers += 1) {
    if (page.next_cursor === null || items.filter(wanted).length >= params.limit) break;
    page = await listPrintable(params, page.next_cursor, { signal });
    items.push(...page.items);
  }
  return { ...page, items };
}

export function printableOptions(params: PrintableParams) {
  return infiniteQueryOptions({
    queryKey: [...queryKeys.models, "printable", params] as const,
    initialPageParam: FIRST_PAGE,
    queryFn: ({ pageParam, signal }) => fillPage(params, pageParam, signal),
    getNextPageParam: (last) => last.next_cursor,
    staleTime: 0,
    refetchInterval: REFRESH_MS,
    retry: (failures, error) =>
      failures < 1 && !(error instanceof ApiError && error.status >= 400 && error.status < 500),
  });
}

export function usePrintable(params: PrintableParams, enabled = true) {
  const query = useInfiniteQuery({
    ...printableOptions(params),
    enabled,
    placeholderData: keepPreviousData,
  });
  const pages = query.data?.pages ?? [];
  return { query, items: pages.flatMap((page) => page.items), last: pages.at(-1) };
}

export type PrintableRead = ReturnType<typeof usePrintable>;

/**
 * Split what both reads found by what each Model still needs, not by the read
 * that returned it, and list a Model once even if it moved between the two.
 */
export function printableSections(ready: PrintableModel[], check: PrintableModel[]) {
  const found = new Map<number, PrintableModel>();
  for (const item of [...ready, ...check])
    if (!found.has(item.model.id) || isReady(item)) found.set(item.model.id, item);
  const items = [...found.values()];
  return { ready: items.filter(isReady), check: items.filter((item) => !isReady(item)) };
}
