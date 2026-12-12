import { Disclosure } from "../../disclosure";
import { useState, useSyncExternalStore } from "react";
import {
  useInfiniteQuery,
  type InfiniteData,
  type UseInfiniteQueryResult,
} from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Modal } from "@/components/ui/modal";
import {
  readTariffSchedule,
  type TariffRevision,
  type TariffSchedule,
} from "@/lib/api/energy-tariffs";
import { useAuth } from "@/lib/auth-context";
import { onAuthChange } from "@/lib/auth-store";
import { parseApiInstant } from "@/lib/format";
import { useUiLocale } from "@/lib/i18n";
import { getSessionVersion } from "@/lib/session-transport";
import { TariffEditor, type EditIntent } from "./editor";
import { accessDenied } from "./errors";
import { RevisionCaption, RevisionDetails } from "./revision";
import { effectiveDate, tariffText as t } from "./text";

const recheckInterval = 15_000;
type ScheduleQuery = UseInfiniteQueryResult<InfiniteData<TariffSchedule>>;

export function EnergyTariffs({ printerId }: { printerId: number }) {
  const { user, loading } = useAuth();
  const version = useSyncExternalStore(onAuthChange, getSessionVersion, getSessionVersion);
  if (loading || !user?.is_superuser) return null;
  const scope = `${user.id}:${version}:${printerId}`;
  return <ScopedTariffs key={scope} scope={scope} printerId={printerId} />;
}

function ScopedTariffs({ scope, printerId }: { scope: string; printerId: number }) {
  useUiLocale();
  const [writeDenied, setWriteDenied] = useState(false);
  const query = useInfiniteQuery({
    queryKey: ["energy-tariffs", scope],
    initialPageParam: 0,
    queryFn: ({ pageParam, signal }) => readTariffSchedule(printerId, pageParam, signal),
    getNextPageParam: (last) => (last.has_more ? last.future.at(-1)?.version : undefined),
    retry: false,
    staleTime: 0,
    gcTime: 0,
    refetchOnWindowFocus: true,
    refetchInterval: ({ state }) => {
      if (state.error && accessDenied(state.error)) return false;
      const next = parseApiInstant(state.data?.pages[0]?.future[0]?.effective_at);
      // The server selects the revision. Recheck at the next boundary and
      // periodically while visible so that server-side access changes surface.
      // A fresh answer still reporting this revision as future can mean
      // the browser clock is ahead. Use the normal interval after that read.
      return next && next.getTime() > state.dataUpdatedAt
        ? Math.min(recheckInterval, Math.max(250, next.getTime() - Date.now()))
        : recheckInterval;
    },
  });
  const denied = writeDenied || (query.error && accessDenied(query.error));
  const reload = async () => {
    const result = await query.refetch();
    if (result.isSuccess) {
      setWriteDenied(false);
      return result.data.pages[0]?.latest_version;
    }
  };

  return (
    <Card>
      <CardHeader>
        <CardTitle>{t("title")}</CardTitle>
      </CardHeader>
      <CardContent className="space-y-3">
        {(denied || query.isError) && (
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p role="alert" className="text-sm">
              {t(denied ? "denied" : "readFailed")}
            </p>
            <Button
              variant="outline"
              size="sm"
              disabled={query.isFetching}
              onClick={() => void reload()}
            >
              {t("retry")}
            </Button>
          </div>
        )}
        {!denied && query.isPending && (
          <p role="status" className="text-sm text-muted-foreground">
            {t("loading")}
          </p>
        )}
        {!denied && (
          <TariffControls
            printerId={printerId}
            query={query}
            denyWrite={() => setWriteDenied(true)}
            reload={reload}
          />
        )}
      </CardContent>
    </Card>
  );
}

function TariffControls({
  printerId,
  query,
  denyWrite,
  reload,
}: {
  printerId: number;
  query: ScheduleQuery;
  denyWrite: () => void;
  reload: () => Promise<number | null | undefined>;
}) {
  const locale = useUiLocale();
  const [edit, setEdit] = useState<EditIntent | null>(null);
  const [detail, setDetail] = useState<number | null>(null);
  const [saved, setSaved] = useState<number | null>(null);
  const pages = query.isSuccess ? query.data.pages : [];
  const head = pages[0];
  const consistent = pages.every(
    (page) =>
      page.latest_version === head.latest_version &&
      page.current?.version === head.current?.version,
  );
  const future = consistent ? pages.flatMap((page) => page.future) : (head?.future ?? []);
  const nextDate = future[0] && effectiveDate(future[0].effective_at, locale);
  const revisions = head?.current ? [head.current, ...future] : future;
  const inspected = revisions.find(({ version }) => version === detail);
  const latest = revisions.find(({ version }) => version === head?.latest_version);
  const more = consistent && query.hasNextPage ? () => void query.fetchNextPage() : null;

  function open(
    kind: EditIntent["kind"],
    source: TariffRevision | null,
    effectiveAt: string | null = null,
  ) {
    if (!head) return;
    setDetail(null);
    setSaved(null);
    setEdit({ kind, source, effectiveAt, base: head.latest_version });
  }

  return (
    <>
      {head && (
        <>
          {saved !== null && (
            <p role="status" className="text-sm">
              {t("saved", { version: saved })}
            </p>
          )}
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="min-w-0">
              {head.current ? (
                <>
                  <p className="mb-1 text-xs text-muted-foreground">{t("current")}</p>
                  <RevisionCaption revision={head.current} locale={locale} />
                </>
              ) : (
                <p className="text-sm text-muted-foreground">{t("inactive")}</p>
              )}
            </div>
            <div className="flex flex-wrap gap-2">
              {head.current?.kind === "calendar" ? (
                <>
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={() => setDetail(head.current?.version ?? null)}
                  >
                    {t("details")}
                  </Button>
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={() => open("calendar", head.current)}
                  >
                    {t("editCalendar")}
                  </Button>
                </>
              ) : (
                <Button variant="outline" size="sm" onClick={() => open("calendar", null)}>
                  {t("newCalendar")}
                </Button>
              )}
              {revisions.some((revision) => revision.kind === "calendar") && (
                <Button variant="ghost" size="sm" onClick={() => open("disabled", null)}>
                  {t("disable")}
                </Button>
              )}
            </div>
          </div>
          {future.length > 0 && (
            <Disclosure
              className="space-y-2 border-t border-border pt-3"
              triggerClassName="cursor-action text-sm font-semibold"
              label={
                <>
                  {" "}
                  {t("future")}
                  {nextDate && (
                    <span className="ms-2 font-normal text-muted-foreground">
                      <time dateTime={future[0].effective_at}>
                        {t("effective", { date: nextDate })}
                      </time>
                    </span>
                  )}{" "}
                </>
              }
            >
              <ul className="space-y-2">
                {future.map((revision) => (
                  <li
                    key={revision.version}
                    className="flex flex-wrap items-center justify-between gap-2"
                  >
                    <RevisionCaption revision={revision} locale={locale} />
                    {revision.kind === "calendar" && (
                      <Button variant="ghost" size="sm" onClick={() => setDetail(revision.version)}>
                        {t("details")}
                      </Button>
                    )}
                  </li>
                ))}
              </ul>
              {more && (
                <Button variant="outline" size="sm" onClick={more} disabled={query.isFetching}>
                  {t("more")}
                </Button>
              )}
            </Disclosure>
          )}
          {!consistent && (
            <div className="flex flex-wrap items-center gap-2">
              <p role="alert" className="text-sm">
                {t("pagesChanged")}
              </p>
              <Button
                variant="outline"
                size="sm"
                disabled={query.isFetching}
                onClick={() => void reload()}
              >
                {t("retry")}
              </Button>
            </div>
          )}
        </>
      )}
      {inspected?.kind === "calendar" && (
        <Modal
          open
          onClose={() => setDetail(null)}
          title={t("details")}
          description={<RevisionCaption revision={inspected} locale={locale} />}
          footer={
            <Button
              onClick={() =>
                open(
                  "calendar",
                  inspected,
                  inspected.version === head?.current?.version ? null : inspected.effective_at,
                )
              }
            >
              {t("editCalendar")}
            </Button>
          }
        >
          <RevisionDetails revision={inspected} />
        </Modal>
      )}
      {edit && (
        <TariffEditor
          printerId={printerId}
          intent={edit}
          locale={locale}
          schedule={
            head
              ? {
                  version: head.latest_version,
                  latest: latest ?? null,
                  busy: query.isFetching,
                  more,
                  reload,
                }
              : null
          }
          close={() => setEdit(null)}
          saved={(revision) => {
            setEdit(null);
            setSaved(revision.version);
            void reload();
          }}
          denied={denyWrite}
        />
      )}
    </>
  );
}
