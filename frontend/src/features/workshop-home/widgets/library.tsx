/**
 * What the library holds: its size and growth, where its weight sits, its
 * largest collections and the imports waiting for review. Every read counts
 * only what the viewer can see.
 */
import { useChartEntrance } from "@/lib/use-chart-entrance";
import { useQuery } from "@tanstack/react-query";
import { FolderClosed, HardDrive, Inbox, TriangleAlert } from "lucide-react";
import { RankingList, type RankedItem } from "@/components/statistics/ranking-list";
import {
  getHeaviestModels,
  getLargestCollections,
  getLibraryGrowth,
  type LibraryGrowth,
} from "@/lib/api/home";
import { listPendingImports } from "@/lib/api/inbox";
import { useAuth } from "@/lib/auth-context";
import { formatBytes, formatNumber, timeAgo } from "@/lib/format";
import { useI18n, type MessageKey } from "@/lib/i18n";
import { Link } from "@/lib/link";
import { cn } from "@/lib/utils";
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
  return (
    <Panel title={t("workshop.widget.library_figures")}>
      {growth.isError && (
        <ReadError message={t("workshop.libraryUnavailable")} retry={() => void growth.refetch()} />
      )}
      {growth.isPending && !growth.isError && <WidgetLoading />}
      {growth.data && <LibraryFigures growth={growth.data} />}
    </Panel>
  );
}

/**
 * The library's counts first, then how it grew week by week. A tall cell
 * gives the weeks the room.
 */
function LibraryFigures({ growth }: { growth: LibraryGrowth }) {
  const { t } = useI18n();
  const added = growth.weeks.reduce((sum, week) => sum + week.added, 0);
  return (
    <div className="flex h-full flex-col gap-3 p-4">
      <div className="flex flex-wrap items-start justify-between gap-x-4 gap-y-2">
        <ul className="flex flex-wrap items-end gap-x-6 gap-y-2">
          <LibraryCount
            label={t("workshop.inLibrary")}
            value={growth.model_count + growth.multipart_model_count}
            href={libraryListHref("all")}
            lead
          />
          <LibraryCount label={t("workshop.models")} value={growth.model_count} />
          {growth.multipart_model_count > 0 && (
            <LibraryCount
              label={t("multipart.title")}
              value={growth.multipart_model_count}
              href={libraryListHref("multipart")}
            />
          )}
          <LibraryCount label={t("Files")} value={growth.file_count} />
          <LibraryCount
            label={t("Collections")}
            value={growth.collection_count}
            note={
              growth.collections_with_content < growth.collection_count
                ? t("workshop.withDirectContent", {
                    count: formatNumber(growth.collections_with_content),
                  })
                : undefined
            }
          />
        </ul>
        <span
          className={cn(
            "rounded-full px-2 py-0.5 text-xs font-medium tabular-nums",
            added > 0 ? "bg-success/15 text-success" : "bg-muted text-muted-foreground",
          )}
        >
          {added > 0
            ? t("workshop.addedLately", {
                count: added,
                value1: formatNumber(added),
                weeks: formatNumber(GROWTH_WEEKS),
              })
            : t("workshop.noneAddedLately", { weeks: formatNumber(GROWTH_WEEKS) })}
        </span>
      </div>
      <WeekColumns weeks={growth.weeks} />
    </div>
  );
}

function libraryListHref(type: "all" | "multipart") {
  return `/?${new URLSearchParams({ v: "models", type, scope: "all" })}`;
}

function LibraryCount({
  label,
  value,
  href,
  note,
  lead = false,
}: {
  label: string;
  value: number;
  href?: string;
  note?: string;
  lead?: boolean;
}) {
  const figure = (
    <>
      <span
        className={cn(
          "font-semibold tracking-tight tabular-nums",
          lead ? "text-3xl" : "text-xl text-foreground/90",
        )}
      >
        {formatNumber(value)}
      </span>
      <span className="text-xs text-muted-foreground">{label}</span>
      {note && <span className="text-xs text-muted-foreground">{note}</span>}
    </>
  );
  if (!href) return <li className="grid self-start">{figure}</li>;
  return (
    <li className="self-start">
      <Link
        href={href}
        aria-label={`${formatNumber(value)} ${label}`}
        className="grid rounded-sm underline-offset-4 hover:underline focus-visible:outline-2 focus-visible:outline-ring"
      >
        {figure}
      </Link>
    </li>
  );
}

/**
 * Models added each week as columns from the baseline, this week last. The
 * busiest and the latest week carry their count; every week is in the label.
 */
function WeekColumns({ weeks }: { weeks: LibraryGrowth["weeks"] }) {
  const { t, locale } = useI18n();
  const columns = useChartEntrance("chart-rise");
  const counts = useChartEntrance("chart-note");
  const top = Math.max(1, ...weeks.map((week) => week.added));
  const peak = weeks.findIndex((week) => week.added === top);
  const day = new Intl.DateTimeFormat(locale, { month: "short", day: "numeric", timeZone: "UTC" });
  const startsOn = (week: { starts_on: string }) =>
    day.format(new Date(`${week.starts_on}T00:00Z`));
  const summary = weeks
    .map((week) =>
      t("workshop.weekAdded", { week: startsOn(week), value1: formatNumber(week.added) }),
    )
    .join(", ");
  if (weeks.length === 0) return null;
  return (
    <figure className="flex min-h-16 flex-1 flex-col gap-1.5">
      <div role="img" aria-label={summary} className="flex min-h-0 flex-1 items-end gap-1">
        {weeks.map((week, index) => {
          const labelled = week.added > 0 && (index === peak || index === weeks.length - 1);
          return (
            <span key={week.starts_on} className="relative flex h-full min-w-0 flex-1 items-end">
              <span
                className={cn(
                  "w-full rounded-t-sm",
                  week.added === 0
                    ? "h-0.5 bg-muted"
                    : index === weeks.length - 1
                      ? "bg-chart-1"
                      : "bg-chart-1 opacity-80",
                  columns.className,
                )}
                onAnimationEnd={columns.onAnimationEnd}
                style={week.added > 0 ? { height: `${(week.added / top) * 100}%` } : undefined}
              />
              {labelled && (
                <span
                  aria-hidden
                  className={cn(
                    "absolute inset-x-0 text-center font-mono text-xs text-muted-foreground tabular-nums",
                    counts.className,
                  )}
                  onAnimationEnd={counts.onAnimationEnd}
                  style={{ bottom: `calc(${(week.added / top) * 100}% + 2px)` }}
                >
                  {formatNumber(week.added)}
                </span>
              )}
            </span>
          );
        })}
      </div>
      <figcaption aria-hidden className="flex justify-between text-xs text-muted-foreground">
        <span>{startsOn(weeks[0])}</span>
        <span>{t("workshop.thisWeek")}</span>
      </figcaption>
    </figure>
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
    detail: collection.multipart_model_count
      ? t("workshop.collectionEntries", {
          models: formatNumber(collection.model_count),
          sets: formatNumber(collection.multipart_model_count),
        })
      : null,
    value: collection.model_count + collection.multipart_model_count,
    shown: formatNumber(collection.model_count + collection.multipart_model_count),
    href: `/?${new URLSearchParams({
      c: collection.path,
      cid: String(collection.collection_id),
      v: "models",
      type: "all",
      scope: "here",
    })}`,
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
