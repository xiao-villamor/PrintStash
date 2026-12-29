import { useCallback, useEffect, useRef, useState } from "react";
import {
  Activity,
  ArrowLeft,
  ArrowRight,
  Box,
  Camera,
  Check,
  ChevronRight,
  Clock3,
  Eye,
  FolderOpen,
  Loader2,
  Plus,
  Upload,
} from "lucide-react";
import { Printer3D } from "@/components/ui/printer-3d";
import { Link } from "@/lib/link";
import { useRouter } from "@/lib/navigation";
import { useAuth } from "@/lib/auth-context";
import { FoundCountNote } from "@/features/printers/discovery";
import { useI18n } from "@/lib/i18n";
import { useQuery } from "@tanstack/react-query";
import {
  guideModelsOptions,
  guideLocationsOptions,
  usePrepareGuideStorage,
} from "@/features/setup/guide";
import { taskDetail } from "@/lib/task-center";
import { useTasks } from "@/lib/use-tasks";
import { readStartupPage, type StartupPage } from "@/features/workshop-home/entry";
import { StartupSetting } from "@/features/workshop-home/startup-setting";
import { SetupFolder } from "@/components/setup-folder";
import { SetupStorageChoice } from "@/components/setup-storage-choice";
import { addSampleCollection } from "@/lib/api/config";
import { ApiError } from "@/lib/errors";
import { toast } from "@/lib/toast";
import { Button } from "@/components/ui/button";
import { PageContainer } from "@/components/ui/page-container";
import { PageHeader } from "@/components/ui/page-header";
import { UploadModal } from "@/components/upload-modal";

function SampleModels() {
  const { t } = useI18n();
  const [adding, setAdding] = useState(false);
  async function add() {
    setAdding(true);
    try {
      const { job_id } = await addSampleCollection();
      toast.success(t(job_id ? "Sample collection queued" : "Sample collection already exists"));
    } catch (error) {
      toast.error(error);
    } finally {
      setAdding(false);
    }
  }
  return (
    <button
      type="button"
      disabled={adding}
      className="flex items-center gap-3 py-3 text-start text-foreground hover:text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:text-muted-foreground"
      onClick={() => void add()}
    >
      <Box className="h-4 w-4 text-muted-foreground" aria-hidden />
      <span className="flex-1">{t("setup.sampleModels")}</span>
      {adding ? (
        <Loader2 className="h-4 w-4 animate-spin text-muted-foreground" aria-hidden />
      ) : (
        <Plus className="h-4 w-4 text-muted-foreground" aria-hidden />
      )}
    </button>
  );
}

export default function GettingStartedPage() {
  const { user, loading } = useAuth();
  const router = useRouter();
  const { t } = useI18n();
  const heading = useRef<HTMLHeadingElement>(null);
  const [storage, setStorage] = useState<"checking" | "choose" | "pending" | "ready">("checking");
  const [upload, setUpload] = useState(false);
  const [folder, setFolder] = useState(false);
  const [folderBusy, setFolderBusy] = useState(false);
  const prepare = usePrepareGuideStorage();
  const enabled = !loading && !!user?.is_superuser && storage === "ready";
  const catalog = useQuery({ ...guideModelsOptions(), enabled });
  const discovery = useQuery({ ...guideLocationsOptions(), enabled });
  const locations = discovery.data ?? [];
  const models = catalog.data?.items ?? [];
  const modelCount = catalog.data?.total ?? 0;
  const loadError = catalog.isError;
  const catalogBusy = catalog.isFetching;
  const { refetch } = catalog;
  const [taskId, setTaskId] = useState<string | null>(null);
  const tasks = useTasks();
  const task = taskId === null ? undefined : tasks.find((item) => item.id === taskId);
  const refresh = useCallback(async () => {
    const result = await refetch();
    return result.isError ? null : (result.data?.total ?? null);
  }, [refetch]);
  const handlePrepared = useCallback(() => setStorage("ready"), []);
  // An owner provisioned from VAULT_SETUP_ADMIN_* has no storage yet: the
  // server says so instead of finishing a choice nobody made.
  const handleUnprepared = useCallback((error: Error) => {
    if (error instanceof DOMException && error.name === "AbortError") return;
    setStorage(
      error instanceof ApiError && error.code === "setup_storage_choice_required"
        ? "choose"
        : "pending",
    );
  }, []);
  const userId = user?.id;
  const isAdmin = user?.is_superuser;
  useEffect(() => {
    if (loading) return;
    if (userId === undefined) {
      router.replace("/login");
      return;
    }
    if (!isAdmin) {
      router.replace("/");
      return;
    }
    void prepare().then(handlePrepared, handleUnprepared);
  }, [loading, userId, isAdmin, router, prepare, handlePrepared, handleUnprepared]);
  useEffect(() => {
    heading.current?.focus();
  }, [folder]);
  function finish(destination: StartupPage) {
    try {
      localStorage.setItem("printstash.getting-started", "deferred");
    } catch {
      /* Optional preference. */
    }
    router.push(destination);
  }
  const uploading = task?.status === "running" || task?.status === "pending";
  // The owner provisioned from VAULT_SETUP_ADMIN_* is still on the storage step.
  const choosing = storage === "choose";
  const headingKey = choosing
    ? "setup.files"
    : folder
      ? "setup.connect"
      : models.length
        ? "setup.firstSuccess"
        : storage === "ready"
          ? "setup.uploadTitle"
          : "setup.firstTitle";
  if (!user?.is_superuser) return null;
  return (
    <PageContainer>
      <div className="space-y-5">
        <PageHeader title={t("nav.gettingStarted")} description={t("setup.guideSubtitle")} />
        <div
          className={
            !folder && !choosing && storage === "ready"
              ? "grid items-start gap-5 @min-[54rem]/page:grid-cols-[minmax(0,1fr)_20rem]"
              : "grid items-start gap-4"
          }
        >
          <section className="min-w-0 space-y-6 rounded-lg border border-border bg-card p-4 sm:p-6">
            {folder && (
              <Button
                variant="ghost"
                className="-ml-3 h-11"
                disabled={folderBusy}
                onClick={() => setFolder(false)}
              >
                <ArrowLeft className="h-4 w-4" aria-hidden />
                {t("setup.backChoices")}
              </Button>
            )}
            <div className="space-y-3">
              {!folder && storage === "ready" && (
                <div className="flex items-start gap-2 rounded-md bg-success/10 px-3 py-2 text-sm text-foreground">
                  <Check className="h-4 w-4 text-success" aria-hidden />
                  <div>
                    <p className="font-medium">{t("setup.accountReady")}</p>
                    {catalog.data && !catalog.isError && (
                      <p className="mt-1 text-muted-foreground">
                        {t("setup.modelsReady", { count: String(modelCount) })}
                      </p>
                    )}
                  </div>
                </div>
              )}
              <h2
                ref={heading}
                aria-live="polite"
                tabIndex={-1}
                className="text-base font-semibold tracking-tight outline-none"
              >
                {t(headingKey)}
              </h2>
              {!folder && !choosing && (
                <p className="max-w-lg text-sm leading-relaxed text-muted-foreground">
                  {t(
                    models.length
                      ? "setup.successHelp"
                      : storage === "ready"
                        ? "setup.uploadHelp"
                        : "setup.startHelp",
                  )}
                </p>
              )}
            </div>
            {loadError && (
              <div
                role="alert"
                className="space-y-3 rounded-md border border-destructive/30 p-4 text-sm"
              >
                <p>{t("setup.catalogFailed")}</p>
                <Button variant="outline" disabled={catalogBusy} onClick={() => void refresh()}>
                  {t("setup.retry")}
                </Button>
              </div>
            )}
            {choosing ? (
              <SetupStorageChoice onPrepared={() => void handlePrepared()} />
            ) : storage !== "ready" ? (
              <div
                role="status"
                className="space-y-3 rounded-md bg-muted p-4 text-sm leading-relaxed"
              >
                <p>{t(storage === "checking" ? "setup.checking" : "setup.pending")}</p>
                {storage === "pending" && (
                  <Button
                    variant="outline"
                    onClick={() => {
                      setStorage("checking");
                      void prepare().then(handlePrepared, handleUnprepared);
                    }}
                  >
                    {t("setup.retry")}
                  </Button>
                )}
              </div>
            ) : (
              <>
                <div hidden={!folder}>
                  <SetupFolder
                    locations={locations}
                    locationsUnavailable={
                      discovery.isError
                        ? {
                            error: discovery.error,
                            retry: () => void discovery.refetch(),
                            retrying: discovery.isFetching,
                          }
                        : undefined
                    }
                    onBusyChange={setFolderBusy}
                    onIndexed={async (complete) => {
                      const count = await refresh();
                      if (complete && count !== null && count > 0) setFolder(false);
                      return count;
                    }}
                  />
                </div>
                {!folder && (
                  <>
                    {models.length > 0 ? (
                      <div className="space-y-4">
                        <ul
                          aria-label={t("setup.modelsReady", { count: String(modelCount) })}
                          className="divide-y divide-border rounded-md border border-border"
                        >
                          {models.map((model) => (
                            <li key={model.id}>
                              <Link
                                className="flex min-h-16 items-center gap-3 px-4 py-3 hover:bg-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                                href={`/models/${model.id}`}
                              >
                                <Box
                                  className="h-5 w-5 shrink-0 text-muted-foreground"
                                  aria-hidden
                                />
                                <span className="min-w-0 flex-1 break-words text-sm font-medium">
                                  {model.name}
                                </span>
                                <ArrowRight
                                  className="h-4 w-4 shrink-0 text-muted-foreground"
                                  aria-hidden
                                />
                              </Link>
                            </li>
                          ))}
                        </ul>
                        <Button className="h-11 w-full" onClick={() => finish("/")}>
                          {t("setup.library")}
                          <ArrowRight className="h-4 w-4" aria-hidden />
                        </Button>
                        <div className="flex flex-wrap gap-2">
                          <Button
                            variant="ghost"
                            disabled={uploading}
                            onClick={() => setUpload(true)}
                          >
                            {t("setup.addAnother")}
                          </Button>
                          <Button
                            variant="ghost"
                            disabled={uploading}
                            onClick={() => setFolder(true)}
                          >
                            {t("setup.connect")}
                          </Button>
                        </div>
                      </div>
                    ) : (
                      <div className="space-y-5">
                        <section className="flex flex-wrap items-center gap-4 rounded-md border border-dashed border-border bg-muted/30 p-5">
                          <Upload className="h-5 w-5 shrink-0 text-muted-foreground" aria-hidden />
                          <div className="min-w-0 flex-1 basis-40">
                            <h3 className="text-sm font-semibold">{t("setup.upload")}</h3>
                            <p className="mt-1 text-xs leading-relaxed text-muted-foreground">
                              {t("setup.fileFormats")}
                            </p>
                          </div>
                          <Button
                            className="h-11 @max-[32rem]/page:w-full"
                            aria-label={t("setup.upload")}
                            disabled={uploading}
                            onClick={() => setUpload(true)}
                          >
                            {t("Choose files")}
                          </Button>
                        </section>
                        <div className="flex min-h-16 flex-wrap items-center gap-3 px-2 text-left">
                          <FolderOpen
                            className="h-5 w-5 shrink-0 text-muted-foreground"
                            aria-hidden
                          />
                          <span className="min-w-0 flex-1 basis-40">
                            <span className="block text-sm font-medium">{t("setup.connect")}</span>
                            <span className="mt-1 block text-xs font-normal leading-relaxed text-muted-foreground">
                              {t("setup.connectHelp")}
                            </span>
                          </span>
                          <Button
                            variant="outline"
                            disabled={uploading}
                            onClick={() => setFolder(true)}
                          >
                            {t("Connect folder")}
                          </Button>
                        </div>
                      </div>
                    )}
                    {uploading && (
                      <p
                        role="status"
                        className="flex items-center gap-2 rounded-md bg-muted p-4 text-sm"
                      >
                        <Loader2 className="h-4 w-4 shrink-0 animate-spin" aria-hidden />
                        {t("setup.uploading")}
                      </p>
                    )}
                    {task?.status === "failed" && (
                      <div
                        role="alert"
                        className="space-y-3 rounded-md border border-destructive/30 p-4 text-sm"
                      >
                        <p className="font-medium">{t("setup.uploadFailed")}</p>
                        <p className="text-muted-foreground">{taskDetail(task)}</p>
                        <Button variant="outline" onClick={() => setUpload(true)}>
                          {t("setup.chooseAnother")}
                        </Button>
                      </div>
                    )}
                  </>
                )}
                <UploadModal
                  open={upload}
                  onboarding
                  onClose={() => setUpload(false)}
                  onTaskStarted={setTaskId}
                  onUploaded={async () => {
                    await refresh();
                  }}
                />
              </>
            )}
          </section>
          {/* Deferring is not offered before storage exists: every page leads back here. */}
          {!folder && !choosing && storage === "ready" && (
            <aside className="space-y-4 rounded-lg border border-border bg-card p-4 text-sm">
              <h2 className="font-semibold">{t("setup.nextOptional")}</h2>
              <nav className="flex flex-col divide-y divide-border">
                <SampleModels />
                <Link
                  className="flex items-center gap-3 py-3 text-foreground hover:text-primary"
                  href="/settings?section=backup"
                >
                  <Clock3 className="h-4 w-4 text-muted-foreground" aria-hidden />
                  <span className="flex-1">{t("setup.backup")}</span>
                  <ChevronRight className="h-4 w-4 text-muted-foreground" aria-hidden />
                </Link>
                <Link
                  className="flex items-center gap-3 py-3 text-foreground hover:text-primary"
                  href="/printers"
                >
                  <Printer3D className="h-4 w-4 text-muted-foreground" aria-hidden />
                  <span className="grid flex-1">
                    {t("setup.printer")}
                    <FoundCountNote />
                  </span>
                  <ChevronRight className="h-4 w-4 text-muted-foreground" aria-hidden />
                </Link>
                <Link
                  className="flex items-center gap-3 py-3 text-foreground hover:text-primary"
                  href="/setup-appearance"
                >
                  <Eye className="h-4 w-4 text-muted-foreground" aria-hidden />
                  <span className="flex-1">{t("setup.customizePreviews")}</span>
                  <ChevronRight className="h-4 w-4 text-muted-foreground" aria-hidden />
                </Link>
                <Link
                  className="flex items-center gap-3 py-3 text-foreground hover:text-primary"
                  href="/setup-telemetry"
                >
                  <Activity className="h-4 w-4 text-muted-foreground" aria-hidden />
                  <span className="flex-1">{t("setup.telemetry")}</span>
                  <ChevronRight className="h-4 w-4 text-muted-foreground" aria-hidden />
                </Link>
                <Link
                  className="flex items-center gap-3 py-3 text-foreground hover:text-primary"
                  href="/settings?section=failure-alerts"
                >
                  <Camera className="h-4 w-4 text-muted-foreground" aria-hidden />
                  <span className="flex-1">{t("failureAlerts.watch")}</span>
                  <ChevronRight className="h-4 w-4 text-muted-foreground" aria-hidden />
                </Link>
              </nav>
              <StartupSetting layout="setup" />
              <p className="text-xs leading-relaxed text-muted-foreground">
                {t("setup.resumeHelp")}
              </p>
              {!models.length && (
                <Button variant="ghost" onClick={() => finish(readStartupPage(user.id))}>
                  {t("setup.later")}
                </Button>
              )}
            </aside>
          )}
        </div>
      </div>
    </PageContainer>
  );
}
