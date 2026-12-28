import type { QueryClient, QueryKey } from "@tanstack/react-query";
import { getSessionVersion } from "@/lib/session-transport";

export interface NoticeRefresh {
  request: () => void;
  stop: () => void;
}

/**
 * Replace snapshots read before a notice; notices arriving during the
 * replacement coalesce into one more. A first read in flight is cancelled
 * because Query's default refetch would join it and keep its older answer.
 */
export function noticeRefresh(client: QueryClient, queryKey: QueryKey): NoticeRefresh {
  const session = getSessionVersion();
  let active = true;
  let refreshing = false;
  let dirty = false;
  const current = () => active && session === getSessionVersion();
  async function refresh() {
    if (refreshing) return;
    refreshing = true;
    try {
      while (dirty && current()) {
        dirty = false;
        await client.cancelQueries({ queryKey, exact: true });
        if (current()) await client.invalidateQueries({ queryKey, exact: true });
      }
    } finally {
      refreshing = false;
    }
  }
  return {
    request: () => {
      if (!current()) return;
      dirty = true;
      void refresh();
    },
    stop: () => {
      active = false;
    },
  };
}
