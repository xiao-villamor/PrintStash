"use client";

import { useQueryClient } from "@tanstack/react-query";
import { useLocation } from "@tanstack/react-router";
import { useEffect, useState } from "react";
import { useRouter } from "@/lib/navigation";

import { BottomNavBar } from "@/components/bottom-nav-bar";
import {
  CollectionsPaneProvider,
  CollectionsPaneHost,
  MobileLibrarySearch,
} from "@/components/collections-pane";
import { SidebarNav } from "@/components/sidebar-nav";
import { Toaster } from "@/components/toaster";
import { TopBar } from "@/components/top-bar";
import { MobileFilterProvider } from "@/lib/mobile-filter-provider";
import { NavigationShellProvider } from "@/lib/navigation-shell-provider";
import { LibraryStartupProvider } from "@/lib/library-startup-provider";
import { PreviewActivityTracker } from "@/components/preview-activity-tracker";
import { useAuth } from "@/lib/auth-context";
import { useCameraCatalog, cameraAccessDenied } from "@/features/printers/cameras";
import { usePrinters } from "@/lib/queries";
import { useI18n, type MessageKey } from "@/lib/i18n";
import { ExternalSessionRecovery } from "@/components/external-session-recovery";
import { Localized } from "@/components/ui/localized";
import { DeferredDialog } from "@/components/deferred-dialog";
import { lazyImport } from "@/lib/lazy-component";
import { subscribeArchiveReviewRequests } from "@/lib/archive-review-events";
import { subscribeImportJobCompletions } from "@/lib/task-center";
import { toast } from "@/lib/toast";
import { uiText } from "@/lib/locale";
import { followLibraryChanges, refreshAfterBackgroundImport } from "@/lib/library-changes";
import { useSystemTheme } from "@/lib/theme";
import { KeyboardShortcuts } from "@/components/keyboard-shortcuts";
import {
  isDocumentLibraryEntry,
  readStartupPage,
  retireDocumentEntry,
} from "@/features/workshop-home/entry";
import { signInReturn, takeLogoutIntent } from "@/features/auth/return-destination";
import { useWorkshopFleet } from "@/features/workshop-home/reads";
import "./app-shell.css";

const ArchiveReviewDialog = lazyImport(() =>
  import("@/components/archive-review").then((module) => ({ default: module.ArchiveReviewDialog })),
);

const IMPORTS_WITHOUT_A_WAITER: ReadonlySet<string> = new Set([
  "ingestion.archive_selection",
  "ingestion.collection",
  "ingestion.inbox_import",
  "ingestion.library_import",
  "ingestion.samples",
]);

const CHROMELESS_PREFIXES = ["/setup", "/login"];
const SELF_EXPLAINING_SCREEN = /^\/printers\/[^/]+\/bed\/?$/;

export function AppShell({ children }: { children: React.ReactNode }) {
  useSystemTheme();
  const client = useQueryClient();
  const location = useLocation();
  const { pathname } = location;
  const router = useRouter();
  const { user, loading, verified, externalSessionCheck } = useAuth();
  const { t } = useI18n();
  const chromeless = CHROMELESS_PREFIXES.some((p) => pathname.startsWith(p));
  const bedScreen = SELF_EXPLAINING_SCREEN.test(pathname);
  const sessionRecovery = chromeless ? undefined : externalSessionCheck;
  const isVault = pathname === "/";
  const isHome = pathname === "/home";
  const cleanEntry = isVault && isDocumentLibraryEntry(location.state.__TSR_key);
  const openHome =
    cleanEntry && user !== null && verified === true && readStartupPage(user.id) === "/home";
  const member = Boolean(user && !user.is_superuser && !loading);
  const printerSearch = pathname === "/printers" ? new URLSearchParams(location.searchStr) : null;
  const focusedQueue = printerSearch?.get("tab") === "queue" && printerSearch.has("job");
  const printerRoute =
    !focusedQueue && !bedScreen && (pathname === "/printers" || pathname.startsWith("/printers/"));
  const materialsRoute = pathname === "/materials" || pathname === "/materials/";
  const printerMatch = /^\/printers\/(\d+)\/?$/.exec(pathname);
  const printerId = printerMatch ? Number(printerMatch[1]) : null;
  const printers = usePrinters({
    enabled: member && !isHome && !openHome && !focusedQueue && !bedScreen,
  });
  const workshopFleet = useWorkshopFleet(false);
  const visiblePrinters = Array.isArray(printers.data) ? printers.data : [];
  const canBrowsePrinters = Boolean(
    user?.is_superuser ||
    (isHome
      ? !workshopFleet.isError && workshopFleet.data?.has_printers
      : visiblePrinters.length > 0),
  );
  const hasPrinterGrant =
    printerId !== null
      ? visiblePrinters.some((printer) => printer.id === printerId)
      : canBrowsePrinters;
  const needsCameraGrant = member && printerId !== null && !hasPrinterGrant && !printers.isPending;
  const camera = useCameraCatalog(printerId, needsCameraGrant);
  const hasCameraGrant = Boolean(camera.data?.role && !cameraAccessDenied(camera.error));
  const pendingPrinterAccess =
    member && printerRoute && (printers.isPending || (needsCameraGrant && camera.isPending));
  const deniedRoute =
    member &&
    (pathname.startsWith("/statistics") ||
      materialsRoute ||
      (printerRoute && !pendingPrinterAccess && !hasPrinterGrant && !hasCameraGrant));

  const [archiveJobId, setArchiveJobId] = useState<string | null>(null);
  useEffect(() => subscribeArchiveReviewRequests(setArchiveJobId), []);
  useEffect(() => followLibraryChanges(client), [client]);
  useEffect(() => {
    if (archiveJobId) toast.dismiss(`archive-review:${archiveJobId}`);
  }, [archiveJobId]);

  useEffect(
    () =>
      subscribeImportJobCompletions((job) => {
        if (IMPORTS_WITHOUT_A_WAITER.has(job.kind) && job.state === "completed") {
          void refreshAfterBackgroundImport();
        }
        if (job.kind === "ingestion.archive_inspect" && job.state === "failed") {
          toast.error(job.error ?? uiText("ZIP preparation failed."));
          return;
        }
        if (job.kind !== "ingestion.archive_inspect" || job.state !== "completed") return;
        if (archiveJobId === job.job_id) return;
        toast.successAction(
          uiText("ZIP ready. Choose which files to add."),
          uiText("Choose ZIP files"),
          () => setArchiveJobId(job.job_id),
          `archive-review:${job.job_id}`,
        );
      }),
    [archiveJobId],
  );

  useEffect(() => {
    const titleKey: MessageKey | null =
      pathname === "/"
        ? "nav.vault"
        : isHome
          ? "workshop.home"
          : pathname.startsWith("/inbox")
            ? "inbox.title"
            : pathname.startsWith("/requests")
              ? "requests.title"
              : pathname.startsWith("/builds")
                ? "build.title"
                : pathname.startsWith("/search")
                  ? "Search"
                  : pathname === "/getting-started"
                    ? "nav.gettingStarted"
                    : pathname.startsWith("/models/")
                      ? "nav.model"
                      : pathname.startsWith("/library/similar")
                        ? "similarity.title"
                        : pathname.startsWith("/multipart-models/")
                          ? "nav.multipart"
                          : pathname.startsWith("/documents/")
                            ? "nav.document"
                            : pathname.startsWith("/printers/")
                              ? "nav.printer"
                              : pathname.startsWith("/printers")
                                ? "nav.printers"
                                : materialsRoute
                                  ? "nav.materials"
                                  : pathname.startsWith("/statistics")
                                    ? "nav.statistics"
                                    : pathname.startsWith("/settings")
                                      ? "nav.settings"
                                      : pathname.startsWith("/profiles")
                                        ? "nav.profiles"
                                        : pathname.startsWith("/login")
                                          ? "nav.signIn"
                                          : pathname.startsWith("/setup")
                                            ? "nav.setup"
                                            : null;
    document.title = titleKey ? `${t(titleKey)} · PrintStash` : "PrintStash";
  }, [isHome, materialsRoute, pathname, t]);

  useEffect(() => {
    if (loading || sessionRecovery) return;
    retireDocumentEntry();
    if (chromeless) {
      takeLogoutIntent();
      return;
    }
    if (!user) {
      const loggedOut = takeLogoutIntent();
      const resume = cleanEntry || loggedOut ? null : signInReturn(location.href);
      router.replace("/login", resume ? { state: { signInReturn: resume } } : undefined);
      return;
    }
    if (openHome) router.replace("/home");
    else if (deniedRoute) router.replace("/");
  }, [
    chromeless,
    cleanEntry,
    deniedRoute,
    loading,
    location.href,
    openHome,
    router,
    sessionRecovery,
    user,
  ]);

  if (sessionRecovery) return <ExternalSessionRecovery check={sessionRecovery} />;

  if (!chromeless && (loading || pendingPrinterAccess || deniedRoute || openHome)) {
    return <div className="min-h-screen w-full bg-background" aria-busy="true" />;
  }

  if (!chromeless && !loading && !user) {
    return (
      <Localized>
        <Toaster />
      </Localized>
    );
  }

  return (
    <Localized>
      <>
        <Toaster />
        {chromeless || bedScreen ? (
          children
        ) : (
          <LibraryStartupProvider key={user?.id ?? "signed-out"} active={isVault}>
            <CollectionsPaneProvider>
              <NavigationShellProvider pathname={pathname}>
                <MobileFilterProvider>
                  <KeyboardShortcuts />
                  <div className="flex h-dvh overflow-hidden">
                    <SidebarNav canBrowsePrinters={canBrowsePrinters} />
                    <CollectionsPaneHost />
                    <div className="flex min-w-0 flex-1 flex-col overflow-hidden">
                      <TopBar />
                      <MobileLibrarySearch />
                      <PreviewActivityTracker enabled={!isHome && !!user?.is_superuser} />
                      <div className="shell-route-viewport flex min-h-0 flex-1 overflow-hidden">
                        <div
                          role={isVault ? undefined : "main"}
                          className="min-w-0 flex-1 overflow-hidden bg-background"
                        >
                          {children}
                        </div>
                      </div>
                      <BottomNavBar canBrowsePrinters={canBrowsePrinters} />
                    </div>
                    {archiveJobId && (
                      <DeferredDialog
                        open
                        title={uiText("ZIP ready. Choose which files to add.")}
                        onClose={() => setArchiveJobId(null)}
                      >
                        <ArchiveReviewDialog
                          key={archiveJobId}
                          jobId={archiveJobId}
                          onClose={() => setArchiveJobId(null)}
                        />
                      </DeferredDialog>
                    )}
                  </div>
                </MobileFilterProvider>
              </NavigationShellProvider>
            </CollectionsPaneProvider>
          </LibraryStartupProvider>
        )}
      </>
    </Localized>
  );
}
