import { ArrowRight, Box, FolderClosed, Search, TriangleAlert, Upload } from "lucide-react";
import { useState, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { ProtectedThumbnail } from "@/components/protected-thumbnail";
import { RankingList, type RankedItem } from "@/components/statistics/ranking-list";
import { SummaryStrip, type SummaryItem } from "@/components/statistics/summary-strip";
import { buttonVariants } from "@/components/ui/button";
import { PageContainer } from "@/components/ui/page-container";
import { Skeleton } from "@/components/ui/skeleton";
import { TabBar } from "@/components/ui/tabs";
import { Link } from "@/lib/link";
import { useI18n, type MessageKey } from "@/lib/i18n";
import { currentLocale } from "@/lib/locale";
import { useAuth } from "@/lib/auth-context";
import { formatCurrency } from "@/lib/currency";
import { formatDuration, formatNumber, parseApiInstant, timeAgo } from "@/lib/format";
import { searchCollections } from "@/lib/api/taxonomy";
import { MemberWelcome, SetupChecklist } from "@/features/workshop-home/guides";
import { useExplicitLibraryHref } from "@/features/workshop-home/library-navigation";
import { Note, Panel, ReadError } from "@/features/workshop-home/panel";
import { WorkshopPrinters } from "@/features/workshop-home/printers";
import { WorkshopUtilization } from "@/features/workshop-home/utilization";
import {
  RECENT_MODEL_LIMIT,
  useWorkshopFleet,
  useWorkshopModels,
  useWorkshopPrintSummary,
  useWorkshopReads,
  type WorkshopModelsView,
} from "@/features/workshop-home/reads";
import type { PrintStatisticsRead } from "@/types";
import type { LibraryBrowseEntry } from "@/types/library-browse";
import type { WorkshopIncident } from "@/types/fleet-overview";

const incidentText = {
  dispatch_outcome_unknown: "workshop.dispatchUnknown",
  paused: "workshop.paused",
  error: "workshop.printerError",
  pending_release: "workshop.releaseBed",
  blocked: "workshop.blocked",
} satisfies Record<WorkshopIncident["kind"], MessageKey>;

const incidentPriority = {
  dispatch_outcome_unknown: 0,
  error: 1,
  paused: 2,
  pending_release: 3,
  blocked: 4,
} satisfies Record<WorkshopIncident["kind"], number>;

const actionStyle = buttonVariants({ variant: "outline", size: "sm" });

function time(value: string) {
  const instant = parseApiInstant(value);
  return instant ? (
    <time dateTime={instant.toISOString()}>
      {new Intl.DateTimeFormat(currentLocale(), { dateStyle: "short", timeStyle: "short" }).format(
        instant,
      )}
    </time>
  ) : null;
}

function RowLink({
  href,
  title,
  caption,
  timestamp,
  thumbnail,
  attention = false,
}: {
  href: string;
  title: string;
  caption?: string;
  timestamp?: string;
  thumbnail?: ReactNode;
  attention?: boolean;
}) {
  return (
    <Link
      href={href}
      className="group flex min-h-12 items-center gap-3 px-4 py-2 text-sm hover:bg-muted/50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring"
    >
      {attention && <TriangleAlert aria-hidden className="size-4 shrink-0 text-warning" />}
      {thumbnail}
      <span className="min-w-0 flex-1">
        <span className="block truncate font-medium text-foreground">{title}</span>
        {caption && <span className="block text-xs text-muted-foreground">{caption}</span>}
      </span>
      {timestamp && (
        <span className="hidden text-xs text-muted-foreground sm:inline">{time(timestamp)}</span>
      )}
      <ArrowRight aria-hidden className="size-4 shrink-0 text-muted-foreground" />
    </Link>
  );
}

/** The greeting follows the viewer's clock, as the date beside it does. */
function greetingKey(hour: number): MessageKey {
  if (hour >= 5 && hour < 12) return "workshop.goodMorning";
  if (hour >= 12 && hour < 18) return "workshop.goodAfternoon";
  return "workshop.goodEvening";
}

export default function WorkshopHome() {
  const { t } = useI18n();
  const { user, verified, refresh } = useAuth();
  const libraryHref = useExplicitLibraryHref();
  const fleet = useWorkshopFleet();
  const library = useWorkshopModels("added");
  const { inbox, collection, collectionUnavailable, lastCollection } = useWorkshopReads();
  const canEdit = useQuery({
    queryKey: ["collections", "workshop-upload-access", user?.id],
    queryFn: ({ signal }) => searchCollections("", "edit", null, 1, { signal }),
    enabled: user !== null && verified === true && !user.is_superuser,
  });
  const canImport = !!(
    verified === true &&
    user &&
    (user.is_superuser || (!canEdit.isError && !!canEdit.data?.items.length))
  );
  if (verified !== true || !user) {
    return (
      <PageContainer>
        <h1 className="text-2xl font-semibold">{t("workshop.home")}</h1>
        <ReadError
          message={t("workshop.sessionUnavailable")}
          retry={() => void refresh().catch(() => undefined)}
        />
      </PageContainer>
    );
  }
  const fleetLoading = !fleet.isError && !fleet.isFetchedAfterMount;
  const inboxLoading = !inbox.isError && !inbox.isFetchedAfterMount;
  const fleetData = fleet.isError || fleetLoading ? undefined : fleet.data;
  const attentionLimit = 6;
  const inboxItems = inbox.isError || inboxLoading ? [] : (inbox.data ?? []);
  const incidentLimit = attentionLimit - (inboxItems.length ? 1 : 0);
  const incidents = [...(fleetData?.attention ?? [])]
    .sort((a, b) => incidentPriority[a.kind] - incidentPriority[b.kind])
    .slice(0, incidentLimit);
  const imports = inboxItems.slice(0, attentionLimit - incidents.length);
  const showAttention = incidents.length + imports.length > 0 || fleet.isError || inbox.isError;
  const libraryTotal = library.isSuccess && library.isFetchedAfterMount ? library.data.total : null;
  const now = new Date();

  const attention = showAttention && (
    <Panel
      title={t("workshop.attention")}
      status={
        incidents.length + imports.length > 0
          ? formatNumber(incidents.length + imports.length)
          : undefined
      }
    >
      {fleet.isError && (
        <ReadError message={t("workshop.printersUnavailable")} retry={() => void fleet.refetch()} />
      )}
      {inbox.isError && (
        <ReadError message={t("workshop.inboxUnavailable")} retry={() => void inbox.refetch()} />
      )}
      {(fleetLoading || inboxLoading) && <Note>{t("Loading…")}</Note>}
      {incidents.length + imports.length > 0 && (
        <ul className="divide-y divide-border">
          {incidents.map((incident) => {
            const { kind, job, printer, updated_at } = incident;
            const canFocus = kind !== "paused" && kind !== "error" && job?.model;
            const href = canFocus
              ? `/printers?tab=queue&job=${job.id}`
              : printer
                ? `/printers/${printer.id}`
                : null;
            const subject = job?.model?.name ?? (job ? t("build.attempt", { id: job.id }) : null);
            const title = printer?.name ?? subject ?? t("workshop.queuedPrint");
            const reason = t(incidentText[kind]);
            const caption = printer && subject ? `${subject} · ${reason}` : reason;
            return (
              <li key={`${kind}:${printer?.id ?? ""}:${job?.id ?? ""}`}>
                {href ? (
                  <RowLink
                    href={href}
                    title={title}
                    caption={caption}
                    timestamp={updated_at}
                    attention
                  />
                ) : (
                  <div className="flex items-center gap-3 px-4 py-2 text-sm">
                    <TriangleAlert aria-hidden className="size-4 shrink-0 text-warning" />
                    <div className="min-w-0">
                      <p>{title}</p>
                      <p className="text-xs text-muted-foreground">{caption}</p>
                    </div>
                  </div>
                )}
              </li>
            );
          })}
          {imports.map((item) => (
            <li key={`import:${item.id}`}>
              <RowLink
                href={`/inbox/${item.id}`}
                title={item.display_title ?? t("workshop.pendingImport")}
                caption={t(
                  item.state === "review" ? "workshop.reviewImport" : "workshop.failedImport",
                )}
                timestamp={item.updated_at}
                attention
              />
            </li>
          ))}
        </ul>
      )}
    </Panel>
  );

  // One row, so it sits above the models instead of holding a column open.
  const continuing = (lastCollection || collectionUnavailable) && (
    <section
      aria-label={t("workshop.continue")}
      className="min-w-0 overflow-hidden rounded-lg border border-border bg-card"
    >
      {lastCollection && (
        <RowLink
          href={`/?${new URLSearchParams({ c: lastCollection.path, cid: String(lastCollection.id) })}`}
          title={lastCollection.name}
          caption={t("workshop.lastCollection")}
          thumbnail={<FolderClosed aria-hidden className="size-5 shrink-0 text-muted-foreground" />}
        />
      )}
      {collectionUnavailable && (
        <ReadError
          message={t("workshop.collectionUnavailable")}
          retry={() => void collection.refetch()}
        />
      )}
    </section>
  );

  const facts = [
    new Intl.DateTimeFormat(currentLocale(), {
      weekday: "long",
      day: "numeric",
      month: "long",
    }).format(now),
    libraryTotal !== null &&
      t("workshop.modelCount", { value1: formatNumber(libraryTotal), count: libraryTotal }),
  ].filter(Boolean);

  return (
    <PageContainer className="mx-auto max-w-7xl">
      <header className="flex flex-wrap items-end justify-between gap-4">
        <div className="min-w-0">
          <h1 className="text-2xl font-semibold tracking-tight">
            {t(greetingKey(now.getHours()), { name: user.username })}
          </h1>
          <p className="mt-1 text-sm text-muted-foreground">{facts.join(" · ")}</p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Link href={libraryHref} className={actionStyle}>
            <FolderClosed className="size-4" aria-hidden />
            {t("Library")}
          </Link>
          <Link href="/search" className={actionStyle}>
            <Search className="size-4" aria-hidden />
            {t("Search")}
          </Link>
          {canImport && (
            <Link href="/?upload=1" className={buttonVariants({ size: "sm" })}>
              <Upload className="size-4" aria-hidden />
              {t("workshop.import")}
            </Link>
          )}
        </div>
      </header>
      <SetupChecklist
        hasModels={library.isError ? null : libraryTotal === null ? undefined : libraryTotal > 0}
        hasPrinters={fleet.isError ? null : fleetData?.has_printers}
      />
      <MemberWelcome
        libraryHref={libraryHref}
        canImport={canImport}
        hasPrinters={!!fleetData?.has_printers}
        emptyLibrary={libraryTotal === 0}
      />
      <PrintMonth />
      {/* The rail drops out when it has nothing to say, and the main column takes its width. */}
      <div className="flex flex-col items-start gap-4 lg:flex-row">
        <div className="grid w-full min-w-0 flex-1 gap-4">
          <WorkshopPrinters />
          <WorkshopUtilization />
          {continuing}
          {/* An empty library has nothing to list; the guides above say how to fill it. */}
          {libraryTotal !== 0 && <ModelsPanel />}
        </div>
        <aside
          aria-label={t("workshop.overview")}
          className="grid w-full min-w-0 gap-4 empty:hidden lg:w-88 lg:shrink-0"
        >
          {attention}
          <PrintRankings />
        </aside>
      </div>
    </PageContainer>
  );
}

/** Finished jobs in the month: what was printed, how reliably, and what it used. */
function PrintMonth() {
  const { t } = useI18n();
  const { enabled, stats, currency } = useWorkshopPrintSummary();
  if (!enabled) return null;
  if (stats.isError) {
    return (
      <ReadError message={t("workshop.printsUnavailable")} retry={() => void stats.refetch()} />
    );
  }
  // The summary exists only once the month has prints, so a placeholder would
  // hold space that an empty month gives back. It appears when the read answers.
  if (!stats.data) return null;
  const month = stats.data;
  const { failed, cancelled } = month.outcomes;
  if (month.total_prints + failed + cancelled === 0) return null;
  return (
    <section
      aria-labelledby="workshop-month"
      className="min-w-0 overflow-hidden rounded-lg border border-border bg-card"
    >
      <div className="flex min-h-12 items-center justify-between gap-2 border-b border-border px-4 py-2">
        <h2 id="workshop-month" className="text-sm font-semibold">
          {t("workshop.lastMonth")}
        </h2>
        <Link href="/statistics" className={actionStyle}>
          {t("Statistics")}
          <ArrowRight className="size-4" aria-hidden />
        </Link>
      </div>
      <SummaryStrip framed={false} items={monthFigures(month, currency, t)} />
    </section>
  );
}

function monthFigures(
  month: PrintStatisticsRead,
  currency: string | null,
  t: ReturnType<typeof useI18n>["t"],
): SummaryItem[] {
  const { failed } = month.outcomes;
  const decided = month.total_prints + failed;
  const days = month.cost_over_time;
  return [
    {
      label: t("Completed prints"),
      value: formatNumber(month.total_prints),
      change: null,
      better: "up",
      series: days.map((day) => day.print_count),
      seriesMax: Math.max(1, ...days.map((day) => day.print_count)),
    },
    {
      label: t("Success rate"),
      value:
        decided === 0
          ? null
          : formatNumber(month.total_prints / decided, {
              style: "percent",
              maximumFractionDigits: 1,
            }),
      change: null,
      better: "up",
    },
    { label: t("Failed"), value: formatNumber(failed), change: null, better: "down" },
    {
      label: t("Print time"),
      value: formatDuration(month.total_print_time_s),
      change: null,
      better: "neither",
    },
    {
      label: t("Filament used"),
      // Statistics reads the month's filament in kilograms, so both screens agree.
      value:
        month.total_filament_g === null
          ? null
          : `${formatNumber(month.total_filament_g / 1000, { maximumFractionDigits: 2 })} kg`,
      change: null,
      better: "neither",
      series: days.map((day) => day.filament_g),
      seriesMax: Math.max(1, ...days.map((day) => day.filament_g ?? 0)),
    },
    {
      label: t("Total cost"),
      value:
        currency === null
          ? t("stats.costUnavailable")
          : month.total_cost === null
            ? null
            : formatCurrency(month.total_cost, currency),
      change: null,
      better: "neither",
    },
  ];
}

/** The month's most printed models and busiest printers, beside the model grid. */
function PrintRankings() {
  const { t } = useI18n();
  const { enabled, stats } = useWorkshopPrintSummary();
  if (!enabled || !stats.data) return null;
  const models: RankedItem[] = stats.data.top_models.slice(0, 5).map((model) => ({
    key: String(model.model_id),
    label: model.name,
    value: model.print_count,
    shown: formatNumber(model.print_count),
    href: `/models/${model.model_id}`,
  }));
  const printers: RankedItem[] = stats.data.top_printers.slice(0, 5).map((printer) => ({
    key: String(printer.printer_id ?? printer.name),
    label: printer.name,
    detail: formatDuration(printer.print_time_s),
    value: printer.print_count,
    shown: formatNumber(printer.print_count),
    href: printer.printer_id === null ? null : `/printers/${printer.printer_id}`,
  }));
  return (
    <>
      {models.length > 0 && (
        <Panel title={t("workshop.mostPrinted")}>
          <div className="p-4">
            <RankingList items={models} label={t("workshop.mostPrinted")} />
          </div>
        </Panel>
      )}
      {printers.length > 0 && (
        <Panel title={t("workshop.printerActivity")}>
          <div className="p-4">
            <RankingList items={printers} label={t("workshop.printerActivity")} />
          </div>
        </Panel>
      )}
    </>
  );
}

const MODEL_VIEWS = ["added", "printed"] as const satisfies readonly WorkshopModelsView[];
const MODEL_VIEW_LABEL = {
  added: "workshop.recentlyAdded",
  printed: "workshop.recentlyPrinted",
} satisfies Record<WorkshopModelsView, MessageKey>;

function ModelsPanel() {
  const { t } = useI18n();
  const [view, setView] = useState<WorkshopModelsView>("added");
  const models = useWorkshopModels(view);
  const loading = !models.isError && !models.isFetchedAfterMount;
  // The printed order puts never-printed models last; they belong to the other list.
  const items =
    models.data?.items.filter((item) => view === "added" || lastPrinted(item) !== null) ?? [];
  return (
    <section
      aria-label={t("workshop.models")}
      className="@container/models min-w-0 overflow-hidden rounded-lg border border-border bg-card"
    >
      <div className="border-b border-border px-4">
        <TabBar
          variant="section"
          label={t("workshop.models")}
          className="-mb-px"
          active={view}
          tabs={MODEL_VIEWS.map((key) => ({ key, label: t(MODEL_VIEW_LABEL[key]) }))}
          onChange={setView}
        />
      </div>
      {loading && (
        <div
          role="status"
          aria-label={t("Loading…")}
          className="grid grid-cols-2 gap-3 p-4 @lg/models:grid-cols-3 @3xl/models:grid-cols-4 @5xl/models:grid-cols-6"
        >
          {Array.from({ length: RECENT_MODEL_LIMIT }, (_, index) => (
            <Skeleton key={index} className="aspect-[4/3]" />
          ))}
        </div>
      )}
      {models.isError && (
        <ReadError message={t("workshop.recentUnavailable")} retry={() => void models.refetch()} />
      )}
      {models.isSuccess &&
        !loading &&
        (items.length > 0 ? (
          <ul className="grid grid-cols-2 gap-3 p-4 @lg/models:grid-cols-3 @3xl/models:grid-cols-4 @5xl/models:grid-cols-6">
            {items.map((item) => (
              <ModelCard key={`${item.kind}:${modelOf(item).id}`} item={item} view={view} />
            ))}
          </ul>
        ) : (
          <Note>{t(view === "added" ? "workshop.noRecent" : "workshop.noPrinted")}</Note>
        ))}
    </section>
  );
}

function modelOf(item: LibraryBrowseEntry) {
  return item.kind === "model" ? item.model : item.multipart;
}

function lastPrinted(item: LibraryBrowseEntry) {
  return item.kind === "model" ? (item.model.print_summary?.last_printed_at ?? null) : null;
}

/** The collection a model is filed in, without the ancestors every model shares. */
function collectionName(label: string | null | undefined) {
  return label?.split("/").at(-1) || null;
}

function ModelCard({ item, view }: { item: LibraryBrowseEntry; view: WorkshopModelsView }) {
  const { t } = useI18n();
  const model = modelOf(item);
  const printedAt = lastPrinted(item);
  const success = item.kind === "model" ? (item.model.print_summary?.success_rate ?? null) : null;
  const folder = collectionName(model.collection_label);
  return (
    <li className="min-w-0">
      <Link
        href={`/${item.kind === "model" ? "models" : "multipart-models"}/${model.id}`}
        className="group flex h-full flex-col overflow-hidden rounded-lg border border-border hover:border-ring hover:bg-muted/40 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
      >
        <ProtectedThumbnail
          path={
            item.kind === "model" ? item.model.thumbnail_url : item.multipart.cover_thumbnail_url
          }
          alt=""
          className="relative aspect-[4/3] overflow-hidden border-b border-border bg-muted/40"
          imageClassName="size-full object-contain p-2"
          placeholder={
            <span className="grid size-full place-items-center">
              <Box aria-hidden className="size-8 text-muted-foreground" />
            </span>
          }
        />
        <span className="grid gap-1 px-3 py-2.5">
          <span className="line-clamp-2 text-sm font-medium [overflow-wrap:anywhere]">
            {model.name}
          </span>
          {view === "printed" && printedAt ? (
            <span className="grid text-xs text-muted-foreground">
              <span className="truncate">
                {t("workshop.printedAgo", { time: timeAgo(printedAt) })}
              </span>
              {success !== null && (
                <span className="truncate tabular-nums">
                  {t("workshop.successShare", {
                    rate: formatNumber(success, { style: "percent", maximumFractionDigits: 0 }),
                  })}
                </span>
              )}
            </span>
          ) : (
            folder && (
              <span
                className="truncate text-xs text-muted-foreground"
                title={model.collection_label ?? undefined}
              >
                {folder}
              </span>
            )
          )}
        </span>
      </Link>
    </li>
  );
}
