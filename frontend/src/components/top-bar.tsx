"use client";

import { SETTINGS_SECTION_LABELS, settingsSection } from "@/lib/settings-sections";
import { requestUpload } from "@/lib/upload-requests";
import { useUiLocale } from "@/lib/i18n";

import { useEffect, useState } from "react";
import { useRouter, usePathname, useSearchParams } from "@/lib/navigation";
import { useQuery } from "@tanstack/react-query";
import { Link } from "@/lib/link";
import { Bell, ChevronLeft, PanelLeft, PanelRight, Search, Upload } from "lucide-react";
import { useAuth } from "@/lib/auth-context";
import { useLibraryStartup } from "@/lib/library-startup-context";
import { useCollectionsPane } from "@/lib/collections-pane-context";
import { useCollectionSearch } from "@/lib/queries";
import { modelDetailOptions } from "@/features/library/model-detail";
import { multipartDetailOptions } from "@/features/library/multipart";
import { printerDetailOptions } from "@/features/printers/queries";
import { documentDetailOptions } from "@/lib/queries/documents";
import { LibraryBackLink } from "@/features/library/navigation";
import { uiText } from "@/lib/locale";
import { displayModelName } from "@/lib/display-name";
import { userMessage } from "@/lib/errors";
import { useWorkshopLibraryReturn } from "@/features/workshop-home/library-navigation";
import { useI18n, type MessageKey } from "@/lib/i18n";
import { BrandMark } from "@/components/brand-mark";
import { TaskList } from "@/components/task-list";
import { subscribeArchiveReviewRequests } from "@/lib/archive-review-events";
import { DropdownMenu } from "@/components/ui/dropdown-menu";
import { Button } from "@/components/ui/button";
import { useMediaQuery } from "@/lib/use-media-query";
import { useMobileFilterDrawer } from "@/lib/mobile-filter-context";
import {
  clearCompletedTasks,
  listTasks,
  needsArchiveReview,
  subscribeTasks,
  startImportJobSync,
  TaskItem,
} from "@/lib/task-center";

function pageTitle(pathname: string): MessageKey | null {
  if (pathname === "/") return "nav.vault";
  if (pathname === "/home") return "workshop.home";
  if (pathname.startsWith("/inbox")) return "inbox.title";
  if (pathname.startsWith("/printers")) return "nav.printers";
  if (pathname === "/materials" || pathname === "/materials/") return "nav.materials";
  if (pathname.startsWith("/profiles")) return "nav.profiles";
  if (pathname.startsWith("/statistics")) return "nav.statistics";
  if (pathname.startsWith("/settings")) return "nav.settings";
  if (pathname.startsWith("/search")) return "Search";
  if (pathname.startsWith("/getting-started")) return "nav.gettingStarted";
  if (pathname.startsWith("/documents")) return "nav.document";
  if (pathname.startsWith("/multipart-models")) return "nav.multipart";
  if (pathname.startsWith("/library/similar")) return "similarity.title";
  if (pathname.startsWith("/builds")) return "build.history";
  if (pathname.startsWith("/models/")) return "nav.model";
  return null;
}

const detailBackClass =
  "inline-flex h-11 min-w-0 items-center gap-1 rounded-md pe-2 text-base font-semibold hover:bg-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring";

export function TopBar() {
  useUiLocale();
  const { t } = useI18n();
  const pathname = usePathname();
  const searchParams = useSearchParams();
  const pane = useCollectionsPane();
  const attachBreadcrumbs = pane?.attachBreadcrumbs;
  const section = pathname === "/settings" ? settingsSection(searchParams.get("section")) : null;
  const titleKey = section ? SETTINGS_SECTION_LABELS[section] : pageTitle(pathname);
  const settingsBreadcrumb = section !== null && section !== "trash";
  const desktop = useMediaQuery("(min-width: 768px)");
  const wideBreadcrumbs = useMediaQuery("(min-width: 75rem) and (min-height: 36rem)");
  const mobileCollections = useMobileFilterDrawer();
  const router = useRouter();
  const { user } = useAuth();
  const startup = useLibraryStartup();
  const modelMatch = /^\/models\/(\d+)\/?$/.exec(pathname);
  const parsedModelId = modelMatch ? Number(modelMatch[1]) : null;
  const modelId =
    parsedModelId !== null && Number.isSafeInteger(parsedModelId) && parsedModelId > 0
      ? parsedModelId
      : null;
  const detail = useQuery({ ...modelDetailOptions(modelId), enabled: false });
  const multipartMatch = /^\/multipart-models\/(\d+)\/?$/.exec(pathname);
  const parsedMultipartId = multipartMatch ? Number(multipartMatch[1]) : null;
  const multipartId =
    parsedMultipartId !== null && Number.isSafeInteger(parsedMultipartId) && parsedMultipartId > 0
      ? parsedMultipartId
      : null;
  const multipart = useQuery({ ...multipartDetailOptions(multipartId), enabled: false });
  const documentMatch = /^\/documents\/(\d+)\/?$/.exec(pathname);
  const parsedDocumentId = documentMatch ? Number(documentMatch[1]) : null;
  const documentId =
    parsedDocumentId !== null && Number.isSafeInteger(parsedDocumentId) && parsedDocumentId > 0
      ? parsedDocumentId
      : null;
  const documentDetail = useQuery({ ...documentDetailOptions(documentId), enabled: false });
  const record =
    modelId !== null
      ? detail.isError
        ? null
        : detail.data
      : multipartId !== null
        ? multipart.isError
          ? null
          : multipart.data
        : documentId !== null && !documentDetail.isError
          ? documentDetail.data
          : null;
  const recordRoute = modelId !== null || multipartId !== null || documentId !== null;
  const printerMatch = /^\/printers\/(\d+)\/?$/.exec(pathname);
  const parsedPrinterId = printerMatch ? Number(printerMatch[1]) : null;
  const printerId =
    parsedPrinterId !== null && Number.isSafeInteger(parsedPrinterId) && parsedPrinterId > 0
      ? parsedPrinterId
      : null;
  const printerDetail = useQuery({ ...printerDetailOptions(printerId), enabled: false });
  const printerName =
    printerId !== null && !printerDetail.isError ? printerDetail.data?.name : null;
  // Library already owns this exact probe. Off-library the header keeps one
  // observer active so members do not get an upload action without edit access.
  const writableProbe = useCollectionSearch("", "edit", {
    enabled: !!user && !user.is_superuser && pathname !== "/" && pathname !== "/home",
  });
  const canUpload =
    !!user &&
    (user.is_superuser ||
      (!writableProbe.isError && (writableProbe.data?.pages[0]?.items.length ?? 0) > 0));
  const [tasks, setTasks] = useState<TaskItem[]>(() => listTasks());
  const [tasksOpen, setTasksOpen] = useState(false);
  const activityEnabled = (pathname !== "/home" || tasksOpen) && startup.canLoad("activity");
  const activeTaskCount = tasks.filter(
    (task) => task.status === "pending" || task.status === "running" || needsArchiveReview(task),
  ).length;
  const [inspector, setInspector] = useState({ available: false, open: false });
  useEffect(() => {
    function update(event: Event) {
      if (!(event instanceof CustomEvent)) return;
      const detail: unknown = event.detail;
      if (!(detail instanceof Object) || !("available" in detail) || !("open" in detail)) return;
      if (
        (detail.available === true || detail.available === false) &&
        (detail.open === true || detail.open === false)
      )
        setInspector({ available: detail.available, open: detail.open });
    }
    window.addEventListener("printstash:library-inspector-state", update);
    return () => window.removeEventListener("printstash:library-inspector-state", update);
  }, []);
  // Restore the last collection when returning to the Library from another section.
  const homeHref = useWorkshopLibraryReturn();
  const modelBackHref = record?.collection
    ? `/?c=${encodeURIComponent(record.collection)}`
    : record
      ? "/"
      : homeHref;

  useEffect(() => {
    const unsubscribe = subscribeTasks(() => setTasks(listTasks()));
    const stopSync = activityEnabled ? startImportJobSync() : () => {};
    return () => {
      unsubscribe();
      stopSync();
    };
  }, [activityEnabled]);

  useEffect(() => subscribeArchiveReviewRequests(() => setTasksOpen(false)), []);

  function openUpload() {
    if (!canUpload) return;
    // The mounted Library opens its dialog in place; a URL change would
    // re-render the whole browsing surface on every open and close.
    if (pathname === "/" && requestUpload()) return;
    const target = new URL(
      pathname === "/" ? `/?${searchParams}` : homeHref,
      window.location.origin,
    );
    target.searchParams.set("upload", "1");
    router.push(`${target.pathname}?${target.searchParams}`);
  }

  return (
    <header
      inert={!desktop && pathname === "/" && inspector.open}
      data-current-collection={
        recordRoute ? record?.collection : pathname === "/" ? searchParams.get("c") : undefined
      }
      className="shell-topbar relative z-dropdown flex h-14 shrink-0 items-center gap-2 border-b border-border bg-card px-2 sm:gap-3 sm:px-3"
    >
      {!desktop && !recordRoute && printerId === null && pathname !== "/" && (
        <Link
          href="/home"
          className="inline-flex h-11 min-w-0 items-center gap-1.5 rounded-md ps-1 text-lg font-semibold tracking-tight focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        >
          <BrandMark className="size-7 shrink-0" />
          PrintStash
        </Link>
      )}

      {pane && (
        <button
          type="button"
          aria-label={desktop ? uiText("Toggle sidebar") : uiText("Collections")}
          title={uiText("Toggle sidebar")}
          aria-controls={desktop ? "collections-pane" : "mobile-collections-pane"}
          aria-expanded={desktop ? pane.open : mobileCollections.open}
          onClick={
            desktop
              ? pane.toggle
              : mobileCollections.open
                ? mobileCollections.closeDrawer
                : mobileCollections.openDrawer
          }
          className={`${pathname === "/" ? "flex" : "hidden md:flex"} h-11 shrink-0 items-center justify-center gap-2 rounded-md px-2 text-base font-semibold md:h-8 md:w-8 md:p-0 md:text-muted-foreground hover:bg-muted hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring ${(desktop ? pane.open : mobileCollections.open) ? "bg-muted text-foreground" : ""}`}
        >
          <PanelLeft className="size-5 md:size-4" aria-hidden />
          {!desktop && uiText("Collections")}
        </button>
      )}
      {!wideBreadcrumbs && recordRoute ? (
        <LibraryBackLink
          data-shell-back
          href={modelBackHref}
          aria-label={uiText("Back to Library")}
          className={detailBackClass}
        >
          <ChevronLeft className="size-5 shrink-0" aria-hidden />
          {t("nav.vault")}
        </LibraryBackLink>
      ) : !wideBreadcrumbs && printerId !== null ? (
        <Link href="/printers" className={detailBackClass}>
          <ChevronLeft className="size-5 shrink-0" aria-hidden />
          {t("nav.printers")}
        </Link>
      ) : pathname === "/" && pane ? (
        <div ref={attachBreadcrumbs} className="hidden min-w-0 flex-1 md:block" />
      ) : (
        <nav
          aria-label={uiText("Breadcrumbs")}
          aria-hidden={!desktop || undefined}
          className="hidden min-w-0 flex-1 items-center gap-2 overflow-hidden whitespace-nowrap text-sm md:flex"
        >
          {recordRoute ? (
            <LibraryBackLink
              data-shell-back
              href={modelBackHref}
              aria-label={uiText("Back")}
              className="inline-flex min-h-6 shrink-0 items-center text-muted-foreground hover:text-foreground"
            >
              {t("nav.vault")}
            </LibraryBackLink>
          ) : (
            <Link
              href={homeHref}
              className="inline-flex min-h-6 shrink-0 items-center text-muted-foreground hover:text-foreground"
            >
              {t("nav.vault")}
            </Link>
          )}
          {settingsBreadcrumb && (
            <>
              <span aria-hidden className="text-muted-foreground">
                /
              </span>
              <span className="shrink-0 text-muted-foreground">{t("settings.title")}</span>
            </>
          )}
          {printerId !== null && (
            <>
              <span aria-hidden className="text-muted-foreground">
                /
              </span>
              <Link
                href="/printers"
                aria-label={uiText("Back")}
                className="inline-flex min-h-6 shrink-0 items-center text-muted-foreground hover:text-foreground"
              >
                {uiText("nav.printers")}
              </Link>
            </>
          )}
          <span aria-hidden className="text-muted-foreground">
            /
          </span>
          <span
            className="min-w-0 truncate font-medium text-foreground"
            aria-current="page"
            aria-label={modelId !== null ? record?.name : undefined}
            title={modelId !== null ? record?.name : undefined}
          >
            {printerName
              ? printerName
              : recordRoute && record
                ? modelId !== null
                  ? displayModelName(record.name)
                  : record.name
                : titleKey
                  ? t(titleKey)
                  : t("Page not found")}
          </span>
        </nav>
      )}

      <div className="ms-auto flex shrink-0 items-center rounded-lg max-md:bg-muted md:gap-2">
        {!desktop && pathname !== "/search" && pathname !== "/home" && (
          <Button
            variant="ghost"
            size="icon"
            className="size-11 hover:bg-popover-hover"
            aria-label={t("Search")}
            onClick={() => (pane ? pane.showSearch() : router.push("/"))}
          >
            <Search className="size-5" aria-hidden />
          </Button>
        )}
        {/* The Library keeps Upload beside its other creation actions. */}
        {pathname !== "/" && pathname !== "/home" && (
          <Button
            type="button"
            size={desktop ? "sm" : "icon"}
            variant={desktop ? "outline" : "ghost"}
            className="max-md:size-11 max-md:hover:bg-popover-hover"
            onClick={openUpload}
            disabled={!canUpload}
            aria-label={uiText("Upload")}
            title={
              writableProbe.isError
                ? userMessage(writableProbe.error)
                : canUpload
                  ? uiText("Upload artifacts")
                  : uiText("Sign in and get edit access to upload")
            }
          >
            <Upload className="size-5 md:size-4" aria-hidden />
            <span className="hidden md:inline">{uiText("Upload")}</span>
          </Button>
        )}
        <div
          className="contents"
          onBlur={(event) => {
            const next = event.relatedTarget;
            if (!tasksOpen || !(next instanceof Element)) return;
            if (event.currentTarget.contains(next) || next.closest("[data-task-panel]")) return;
            // A confirmation opened from a task takes focus without leaving the list.
            if (next.closest('[aria-modal="true"]')) return;
            setTasksOpen(false);
          }}
        >
          <DropdownMenu
            open={tasksOpen}
            onOpenChange={(open) => {
              if (open) startup.request("activity");
              setTasksOpen(open);
            }}
            align="end"
            role="dialog"
            aria-label={t("nav.notifications")}
            className="flex"
            trigger={
              <button
                type="button"
                data-menu-trigger
                onClick={() => {
                  startup.request("activity");
                  setTasksOpen((v) => !v);
                }}
                className="relative flex h-11 w-11 items-center justify-center rounded-md md:h-9 md:w-9 md:text-muted-foreground transition-colors max-md:hover:bg-popover-hover md:hover:bg-muted hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                aria-label={
                  activeTaskCount > 0
                    ? uiText("Notifications, {count} in progress", {
                        count: String(activeTaskCount),
                      })
                    : t("nav.notifications")
                }
                title={t("nav.notifications")}
                aria-haspopup="dialog"
                aria-expanded={tasksOpen}
              >
                <Bell className="size-5 md:size-4" aria-hidden />
                {activeTaskCount > 0 && (
                  <span
                    aria-hidden
                    className="absolute right-0 top-0 flex h-4 min-w-4 items-center justify-center rounded-full bg-primary px-1 text-2xs font-semibold leading-none text-primary-foreground ring-2 ring-background"
                  >
                    {activeTaskCount > 9 ? "9+" : activeTaskCount}
                  </span>
                )}
              </button>
            }
          >
            <TaskList
              onNavigate={() => setTasksOpen(false)}
              tasks={tasks}
              onClear={() => {
                clearCompletedTasks();
                setTasks(listTasks());
              }}
            />
          </DropdownMenu>
        </div>
        {pathname === "/" && inspector.available && (
          <button
            type="button"
            aria-label={uiText("Show or hide details")}
            title={uiText("Show or hide details")}
            aria-controls="model-drawer"
            aria-pressed={inspector.open}
            onClick={() => window.dispatchEvent(new Event("printstash:toggle-library-inspector"))}
            className={`hidden h-8 w-8 items-center justify-center rounded-md text-muted-foreground hover:bg-muted hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring md:inline-flex ${inspector.open ? "bg-muted text-foreground" : ""}`}
          >
            <PanelRight className="h-4 w-4" aria-hidden />
          </button>
        )}
      </div>
    </header>
  );
}
