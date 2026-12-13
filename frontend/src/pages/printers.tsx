import { PrintersPage } from "@/components/printers-list";
import { useSearchParams } from "@/lib/navigation";
import { positiveId } from "@/features/workshop-home/entry";
import { FLEET_LIVE_REFRESH_MS } from "@/features/printers/queries";
import { usePrinters } from "@/lib/queries";
import { useAuth } from "@/lib/auth-context";
import { ErrorState } from "@/components/ui/error-state";
import { useI18n } from "@/lib/i18n";
import { Link } from "@/lib/link";
import { FleetQueuePanel } from "@/components/fleet-panels";
import { buttonVariants } from "@/components/ui/button";
import { PageContainer } from "@/components/ui/page-container";

function FocusedFleetQueue({ jobId }: { jobId: number | null }) {
  const { t } = useI18n();
  const { verified, refresh } = useAuth();
  const printers = usePrinters({
    enabled: jobId !== null && verified === true,
    staleTime: 0,
    refetchOnMount: "always",
    refetchInterval: FLEET_LIVE_REFRESH_MS,
  });
  const catalogReady = printers.isSuccess && printers.isFetchedAfterMount;
  return (
    <>
      <header className="flex items-center justify-between gap-3">
        <h1 className="text-xl font-semibold">{t("workshop.focusJob")}</h1>
        <Link
          href="/printers?tab=queue"
          className={buttonVariants({ variant: "outline", size: "sm" })}
        >
          {t("workshop.normalQueue")}
        </Link>
      </header>
      {verified !== true ? (
        <ErrorState
          message={t("workshop.sessionUnavailable")}
          retryLabel={t("Retry")}
          onRetry={() => void refresh().catch(() => undefined)}
        />
      ) : jobId === null ? (
        <p role="status">{t("workshop.focusGone")}</p>
      ) : (
        <>
          {printers.isError ? (
            <ErrorState
              message={t("Couldn’t load printers.")}
              retryLabel={t("Retry")}
              onRetry={() => void printers.refetch()}
            />
          ) : !catalogReady ? (
            <p role="status" className="text-sm text-muted-foreground">
              {t("Loading…")}
            </p>
          ) : null}
          <FleetQueuePanel
            key={jobId}
            focusJobId={jobId}
            focusCatalogReady={catalogReady}
            printers={
              catalogReady ? printers.data.filter((printer) => printer.access.can_print) : []
            }
          />
        </>
      )}
    </>
  );
}

export default function PrintersRoute() {
  const search = useSearchParams();
  const focused = search.get("tab") === "queue" && search.has("job");
  return (
    <PageContainer>
      {focused ? <FocusedFleetQueue jobId={positiveId(search.get("job"))} /> : <PrintersPage />}
    </PageContainer>
  );
}
