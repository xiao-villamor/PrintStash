/**
 * What the library holds: its size and growth, where its weight sits, its
 * largest collections and the imports waiting for review. Every read counts
 * only what the viewer can see.
 */
import { useQuery } from "@tanstack/react-query";
import { FolderClosed, HardDrive, Inbox, TriangleAlert } from "lucide-react";
import { RankingList, type RankedItem } from "@/components/statistics/ranking-list";
import { SummaryStrip } from "@/components/statistics/summary-strip";
import { getHeaviestModels, getLargestCollections, getLibraryGrowth } from "@/lib/api/home";
import { listPendingImports } from "@/lib/api/inbox";
import { useAuth } from "@/lib/auth-context";
import { formatBytes, formatNumber, timeAgo } from "@/lib/format";
import { useI18n, type MessageKey } from "@/lib/i18n";
import { Link } from "@/lib/link";
import type { InboxItemState } from "@/types/inbox";
import { Note, Panel, PanelLink, ReadError } from "../panel";
import { WidgetLoading } from "./row-link";

const GROWTH_WEEKS = 12;
/** Enough rows for the tallest cell; the panel shows only the ones that fit. */
const LIST_LIMIT = 24;

function useViewer() {
  const { user, verified } = useAuth();
  return { userId: user?.id, enabled: verified === true && user !== null };
}

export function LibraryFiguresWidget() {
  const { t } = useI18n();
  const { userId, enabled } = useViewer();
  const growth = useQuery({
    queryKey: ["home", "growth", userId, GROWTH_WEEKS],
    queryFn: ({ signal }) => getLibraryGrowth(GROWTH_WEEKS, { signal }),
    enabled,
    staleTime: 30_000,
  });
  const weeks = growth.data?.weeks ?? [];
  const added = weeks.reduce((sum, week) => sum + week.added, 0);
  return (
    <Panel title={t("workshop.widget.library_figures")}>
      {growth.isError && (
        <ReadError message={t("workshop.libraryUnavailable")} retry={() => void growth.refetch()} />
      )}
      {growth.isPending && !growth.isError && <WidgetLoading />}
      {growth.data && (
        <SummaryStrip
          framed={false}
          fill
          columns={2}
          items={[
            {
              label: t("workshop.models"),
              value: formatNumber(growth.data.model_count),
              change: null,
              better: "neither",
            },
            {
              label: t("Files"),
              value: formatNumber(growth.data.file_count),
              change: null,
              better: "neither",
            },
            {
              label: t("Collections"),
              value: formatNumber(growth.data.collection_count),
              change: null,
              better: "neither",
            },
            {
              label: t("workshop.addedInWeeks", { weeks: formatNumber(GROWTH_WEEKS) }),
              value: formatNumber(added),
              change: null,
              better: "up",
              series: weeks.map((week) => week.added),
              seriesMax: Math.max(1, ...weeks.map((week) => week.added)),
            },
          ]}
        />
      )}
    </Panel>
  );
}

export function HeaviestModelsWidget() {
  const { t } = useI18n();
  const { userId, enabled } = useViewer();
  const heaviest = useQuery({
    queryKey: ["home", "heaviest", userId, LIST_LIMIT],
    queryFn: ({ signal }) => getHeaviestModels(LIST_LIMIT, { signal }),
    enabled,
    staleTime: 30_000,
  });
  const items: RankedItem[] = (heaviest.data ?? []).map((model) => ({
    key: String(model.model_id),
    label: model.name,
    detail: t("workshop.fileCount", {
      value1: formatNumber(model.file_count),
      count: model.file_count,
    }),
    value: model.size_bytes,
    shown: formatBytes(model.size_bytes),
    href: `/models/${model.model_id}`,
  }));
  return (
    <Panel title={t("workshop.widget.heaviest_models")}>
      {heaviest.isError && (
        <ReadError
          message={t("workshop.libraryUnavailable")}
          retry={() => void heaviest.refetch()}
        />
      )}
      {heaviest.isPending && !heaviest.isError && <WidgetLoading />}
      {heaviest.data &&
        (items.length ? (
          <div className="p-4">
            <RankingList items={items} label={t("workshop.widget.heaviest_models")} />
          </div>
        ) : (
          <Note icon={HardDrive}>{t("workshop.noFiles")}</Note>
        ))}
    </Panel>
  );
}

export function CollectionsWidget() {
  const { t } = useI18n();
  const { userId, enabled } = useViewer();
  const collections = useQuery({
    queryKey: ["home", "collections", userId, LIST_LIMIT],
    queryFn: ({ signal }) => getLargestCollections(LIST_LIMIT, { signal }),
    enabled,
    staleTime: 30_000,
  });
  const items: RankedItem[] = (collections.data ?? []).map((collection) => ({
    key: String(collection.collection_id),
    label: collection.name,
    value: collection.model_count,
    shown: formatNumber(collection.model_count),
    href: `/?${new URLSearchParams({ c: collection.path, cid: String(collection.collection_id) })}`,
  }));
  return (
    <Panel title={t("workshop.widget.collections")}>
      {collections.isError && (
        <ReadError
          message={t("workshop.libraryUnavailable")}
          retry={() => void collections.refetch()}
        />
      )}
      {collections.isPending && !collections.isError && <WidgetLoading />}
      {collections.data &&
        (items.length ? (
          <div className="p-4">
            <RankingList items={items} label={t("workshop.widget.collections")} />
          </div>
        ) : (
          <Note icon={FolderClosed}>{t("workshop.noCollections")}</Note>
        ))}
    </Panel>
  );
}

const IMPORT_STATE = {
  captured: "inbox.state.captured",
  resolving: "inbox.state.resolving",
  importing: "inbox.state.importing",
  review: "workshop.reviewImport",
  failed: "workshop.failedImport",
} satisfies Partial<Record<InboxItemState, MessageKey>>;

function isWaiting(state: InboxItemState): state is keyof typeof IMPORT_STATE {
  return Object.hasOwn(IMPORT_STATE, state);
}

export function InboxWidget() {
  const { t } = useI18n();
  const { userId, enabled } = useViewer();
  const inbox = useQuery({
    queryKey: ["inbox", "home", userId],
    queryFn: ({ signal }) => listPendingImports(false, signal),
    enabled,
    refetchInterval: 15_000,
  });
  const waiting = (inbox.data ?? []).filter((item) => isWaiting(item.state));
  return (
    <Panel
      title={t("workshop.widget.inbox")}
      status={waiting.length > 0 ? formatNumber(waiting.length) : undefined}
      action={<PanelLink href="/inbox" label={t("workshop.openInbox")} />}
    >
      {inbox.isError && (
        <ReadError message={t("workshop.inboxUnavailable")} retry={() => void inbox.refetch()} />
      )}
      {inbox.isPending && !inbox.isError && <WidgetLoading />}
      {inbox.data &&
        (waiting.length ? (
          <ul className="divide-y divide-border">
            {waiting.map((item) => (
              <li key={item.id}>
                <Link
                  href={`/inbox/${item.id}`}
                  className="flex min-h-12 items-center gap-3 px-4 py-2 text-sm hover:bg-muted/50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring"
                >
                  {(item.state === "failed" || item.state === "review") && (
                    <TriangleAlert aria-hidden className="size-4 shrink-0 text-warning" />
                  )}
                  <span className="min-w-0 flex-1">
                    <span className="block truncate font-medium">
                      {item.display_title ?? t("workshop.pendingImport")}
                    </span>
                    <span className="block truncate text-xs text-muted-foreground">
                      {isWaiting(item.state) && t(IMPORT_STATE[item.state])}
                    </span>
                  </span>
                  <span className="shrink-0 text-xs text-muted-foreground">
                    {timeAgo(item.updated_at)}
                  </span>
                </Link>
              </li>
            ))}
          </ul>
        ) : (
          <Note icon={Inbox}>{t("workshop.noImports")}</Note>
        ))}
    </Panel>
  );
}
