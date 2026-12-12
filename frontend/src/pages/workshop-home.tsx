import { ArrowRight, TriangleAlert, Box, FolderClosed, Search, Upload } from "lucide-react";
import { useId, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { PrinterProgress } from "@/components/printer-progress";
import { PrinterStatusBadge } from "@/components/printer-status-badge";
import { ProtectedThumbnail } from "@/components/protected-thumbnail";
import { buttonVariants } from "@/components/ui/button";
import { ErrorState } from "@/components/ui/error-state";
import { PageContainer } from "@/components/ui/page-container";
import { Link } from "@/lib/link";
import { useI18n, type MessageKey } from "@/lib/i18n";
import { currentLocale } from "@/lib/locale";
import { useAuth } from "@/lib/auth-context";
import { formatNumber, parseApiInstant } from "@/lib/format";
import { searchCollections } from "@/lib/api/taxonomy";
import { useExplicitLibraryHref } from "@/features/workshop-home/library-navigation";
import { useWorkshopFleet, useWorkshopReads } from "@/features/workshop-home/reads";
import type { WorkshopIncident, WorkshopRun } from "@/types/fleet-overview";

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

function Panel({
  title,
  action,
  children,
}: {
  title: string;
  action?: ReactNode;
  children: ReactNode;
}) {
  const id = useId();
  return (
    <section
      aria-labelledby={id}
      className="min-w-0 overflow-hidden rounded-lg border border-border bg-card"
    >
      <div className="flex min-h-12 flex-wrap items-center justify-between gap-2 border-b border-border px-4 py-2">
        <h2 id={id} className="text-sm font-semibold text-foreground">
          {title}
        </h2>
        {action}
      </div>
      {children}
    </section>
  );
}

function Note({ children }: { children: ReactNode }) {
  return (
    <p role="status" className="px-4 py-3 text-sm text-muted-foreground">
      {children}
    </p>
  );
}

function ReadError({ message, retry }: { message: string; retry: () => void }) {
  const { t } = useI18n();
  return <ErrorState className="m-3" message={message} retryLabel={t("Retry")} onRetry={retry} />;
}

function Thumb({ path }: { path?: string | null }) {
  return (
    <ProtectedThumbnail
      path={path}
      alt=""
      className="relative size-10 shrink-0 overflow-hidden rounded-md border border-border bg-muted"
      imageClassName="size-full object-contain"
      placeholder={
        <span className="grid size-full place-items-center">
          <Box aria-hidden className="size-4 text-muted-foreground" />
        </span>
      }
    />
  );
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

function RunningRow({ run }: { run: WorkshopRun }) {
  const { t } = useI18n();
  const id = useId();
  const current = run.current_job?.model;
  const next = run.next_job?.model;
  return (
    <li>
      <Link
        href={`/printers/${run.printer.id}`}
        aria-labelledby={id}
        className="grid gap-2 px-4 py-3 hover:bg-muted/50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring"
      >
        <div className="flex items-center gap-3">
          <Thumb path={current?.thumbnail_url} />
          <div className="min-w-0 flex-1">
            <span className="block truncate text-sm font-medium" id={id}>
              {run.printer.name}
            </span>
            {current && <p className="truncate text-xs text-muted-foreground">{current.name}</p>}
          </div>
          <PrinterStatusBadge status={run.status} />
          <ArrowRight aria-hidden className="size-4 shrink-0 text-muted-foreground" />
        </div>
        <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
          {run.progress === null ? (
            t("workshop.progressUnknown")
          ) : (
            <>
              <div className="min-w-16 flex-1">
                <PrinterProgress value={run.progress * 100} labelledBy={id} />
              </div>
              <span className="tabular-nums">
                {formatNumber(run.progress, { style: "percent", maximumFractionDigits: 0 })}
              </span>
            </>
          )}
          {run.estimated_finish_at && (
            <span>
              {t("workshop.estimatedFinish")} {time(run.estimated_finish_at)}
            </span>
          )}
        </div>
        {run.next_job && (
          <dl className="flex min-w-0 items-baseline gap-2 text-xs">
            <dt className="shrink-0 text-muted-foreground">{t("workshop.next")}</dt>
            <dd className="truncate font-medium text-foreground">
              {next?.name ?? t("workshop.queuedPrint")}
            </dd>
          </dl>
        )}
      </Link>
    </li>
  );
}

export default function WorkshopHome() {
  const { t } = useI18n();
  const { user, verified, refresh } = useAuth();
  const libraryHref = useExplicitLibraryHref();
  const fleet = useWorkshopFleet();
  const { inbox, recent, collection, collectionUnavailable, lastCollection } = useWorkshopReads();
  const canEdit = useQuery({
    queryKey: ["collections", "workshop-upload-access", user?.id],
    queryFn: ({ signal }) => searchCollections("", "edit", null, 1, { signal }),
    enabled: user !== null && verified === true && !user.is_superuser,
  });
  const canImport =
    verified === true &&
    user &&
    (user.is_superuser || (!canEdit.isError && !!canEdit.data?.items.length));
  if (verified !== true) {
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
  const recentLoading = !recent.isError && !recent.isFetchedAfterMount;
  const fleetData = fleet.isError || fleetLoading ? undefined : fleet.data;
  const attentionLimit = 6;
  const inboxItems = inbox.isError || inboxLoading ? [] : (inbox.data ?? []);
  const incidentLimit = attentionLimit - (inboxItems.length ? 1 : 0);
  const incidents = [...(fleetData?.attention ?? [])]
    .sort((a, b) => incidentPriority[a.kind] - incidentPriority[b.kind])
    .slice(0, incidentLimit);
  const imports = inboxItems.slice(0, attentionLimit - incidents.length);

  const attention = (
    <Panel title={t("workshop.attention")}>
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
      {fleetData && inbox.isSuccess && !inboxLoading && incidents.length + imports.length === 0 && (
        <Note>{t("workshop.noAttention")}</Note>
      )}
    </Panel>
  );

  const running = (
    <Panel
      title={t("workshop.inProgress")}
      action={
        fleetData?.has_printers && (
          <Link href="/printers" className={actionStyle}>
            {t("nav.printers")}
          </Link>
        )
      }
    >
      {fleetLoading && <Note>{t("Loading…")}</Note>}
      {fleetData &&
        (fleetData.running.length > 0 ? (
          <ul className="divide-y divide-border">
            {fleetData.running.slice(0, 4).map((run) => (
              <RunningRow key={run.printer.id} run={run} />
            ))}
          </ul>
        ) : (
          <Note>{t("workshop.noRunning")}</Note>
        ))}
    </Panel>
  );

  const continuing = (
    <Panel title={t("workshop.continue")}>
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
      <h3 className="px-4 pt-3 text-xs font-medium text-muted-foreground">
        {t("workshop.recent")}
      </h3>
      {recentLoading && <Note>{t("Loading…")}</Note>}
      {recent.isError && (
        <ReadError message={t("workshop.recentUnavailable")} retry={() => void recent.refetch()} />
      )}
      {recent.isSuccess &&
        !recentLoading &&
        (recent.data.items.length > 0 ? (
          <ul className="divide-y divide-border">
            {recent.data.items.map((item) => {
              const model = item.kind === "model" ? item.model : item.multipart;
              return (
                <li key={`${item.kind}:${model.id}`}>
                  <RowLink
                    href={`/${item.kind === "model" ? "models" : "multipart-models"}/${model.id}`}
                    title={model.name}
                    timestamp={model.updated_at}
                    thumbnail={
                      <Thumb
                        path={
                          item.kind === "model"
                            ? item.model.thumbnail_url
                            : item.multipart.cover_thumbnail_url
                        }
                      />
                    }
                  />
                </li>
              );
            })}
          </ul>
        ) : (
          <Note>{t("workshop.noRecent")}</Note>
        ))}
    </Panel>
  );

  return (
    <PageContainer className="mx-auto max-w-6xl">
      <header className="flex flex-wrap items-center justify-between gap-4">
        <h1 className="text-2xl font-semibold tracking-tight">{t("workshop.home")}</h1>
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
            <Link href="/?upload=1" className={actionStyle}>
              <Upload className="size-4" aria-hidden />
              {t("workshop.import")}
            </Link>
          )}
        </div>
      </header>
      {fleetData?.has_printers === false || fleet.isError ? (
        <div className="grid items-start gap-4 lg:grid-cols-2">
          {continuing}
          {attention}
        </div>
      ) : (
        <>
          <div className="grid items-start gap-4 lg:grid-cols-2">
            {attention}
            {running}
          </div>
          {continuing}
        </>
      )}
    </PageContainer>
  );
}
