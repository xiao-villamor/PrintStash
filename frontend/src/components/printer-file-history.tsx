import { useIsFetching, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArrowUp,
  Ban,
  ChevronDown,
  ChevronRight,
  CircleAlert,
  CircleCheck,
  CircleHelp,
  CirclePause,
  CirclePlay,
  Clock,
  Folder,
  type LucideIcon,
  Send,
} from "lucide-react";
import {
  lazy,
  Suspense,
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
  type ReactNode,
  type RefObject,
} from "react";

import { StatePill } from "@/components/state-pill";
import { PrintJobReproducibility } from "@/components/print-job-reproducibility";
import { PrintJobCost } from "@/components/print-job-cost";
import { Button, buttonVariants } from "@/components/ui/button";
import { Input, inputClasses } from "@/components/ui/input";
import { Modal } from "@/components/ui/modal";
import {
  identifyPrintJob,
  printerArtifactInventory,
  printerFileTitle,
  remoteFileName,
} from "@/features/printers/artifact-identity";
import { PrinterFileDownload, PrintTimelapse } from "@/features/printers/bambu";
import { AttemptHistoryAction } from "@/features/printers/attempts";
import { PastFailureAlerts } from "@/features/printers/failure-alerts";
import { printDuration } from "@/features/printers/print-duration";
import {
  finishPhotoOf,
  OUTCOME_LABELS,
  overruledReport,
  PrintPhoto,
  PrintPhotoDialog,
  PrintPhotoThumbnail,
  PrintReviewControl,
  printReviewLabel,
  shownOutcome,
  type ShownOutcome,
} from "@/features/printers/outcomes";
import { printErrorText } from "@/features/printers/print-error";
import { printerJobOptions, printerKeys } from "@/features/printers/queries";
import { formatBytes, formatDuration, formatNumber, parseApiInstant } from "@/lib/format";
import { useUiLocale } from "@/lib/i18n";
import { currentLocale, knownUiText, uiText } from "@/lib/locale";
import { Link } from "@/lib/link";
import { useSearchParams } from "@/lib/navigation";
import { isArchivedPrintArtifact } from "@/lib/print-job-reproducibility";
import type { PrinterFileRead, PrinterRead, PrintJobRead } from "@/types";
import "./printer-file-history.css";

const LibraryUpload = lazy(() =>
  import("./printer-library-upload").then((module) => ({ default: module.PrinterLibraryUpload })),
);

const QueueAgain = lazy(() =>
  import("./fleet-add-job").then((module) => ({ default: module.FleetQueueAgainAction })),
);

function isShownOutcome(value: string): value is ShownOutcome {
  return Object.hasOwn(OUTCOME_LABELS, value);
}

const outcomeIcons = {
  completed: CircleCheck,
  failed: CircleAlert,
  cancelled: Ban,
  unknown: CircleHelp,
  sent: Send,
  printing: CirclePlay,
  paused: CirclePause,
  started: CirclePlay,
  uploading: Clock,
  queued: Clock,
} as const satisfies Record<ShownOutcome, LucideIcon>;

function outcomeTone(shown: ShownOutcome) {
  if (shown === "completed") return "text-success";
  return shown === "failed" ? "text-destructive" : undefined;
}

function JobOutcome({ job }: { job: PrintJobRead }) {
  const shown = shownOutcome(job);
  const reported = overruledReport(job);
  return (
    <span className="inline-flex flex-col items-start gap-1">
      <StatePill icon={outcomeIcons[shown]} destructive={shown === "failed"}>
        {uiText(OUTCOME_LABELS[shown])}
      </StatePill>
      {reported && <span className="text-xs text-muted-foreground">{reported}</span>}
      {(shown === "sent" || (job.state === "completed" && job.started_at == null)) && (
        <span className="text-xs text-muted-foreground">{uiText("No print start recorded")}</span>
      )}
    </span>
  );
}

function useReadStatus(key: ReturnType<typeof printerKeys.files | typeof printerKeys.jobs>) {
  const client = useQueryClient();
  const fetching = useIsFetching({ queryKey: key, exact: true });
  const state = client.getQueryState(key);
  if (state?.status === "error") return "error";
  return fetching > 0 && !state?.dataUpdatedAt ? "loading" : "ready";
}

function dateValue(value: string | null, presentation: "short" | "full" = "full") {
  const date = parseApiInstant(value);
  if (!date) return uiText("Not recorded");
  const locale = currentLocale();
  const full = date.toLocaleString(locale, { dateStyle: "medium", timeStyle: "long" });
  return (
    <time dateTime={date.toISOString()} title={full}>
      {presentation === "short"
        ? date.toLocaleString(locale, { dateStyle: "short", timeStyle: "short" })
        : full}
    </time>
  );
}

function directory(path: string) {
  const index = path.lastIndexOf("/");
  return index < 0 ? "" : path.slice(0, index);
}

function ancestors(path: string) {
  const result = [path];
  while (path) {
    path = directory(path);
    result.unshift(path);
  }
  return result;
}

function buildFolders(files: readonly PrinterFileRead[]) {
  const folders = new Map<string, string[]>([["", []]]);
  for (const file of files) {
    for (const path of ancestors(directory(file.remote_filename)).slice(1)) {
      if (folders.has(path)) continue;
      folders.set(path, []);
      folders.get(directory(path))?.push(path);
    }
  }
  return folders;
}

function matches(query: string, fields: readonly (string | null | undefined)[]) {
  return fields.some((field) => field?.toLocaleLowerCase(currentLocale()).includes(query));
}

function matchLabel(method: string) {
  switch (method) {
    case "upload_history":
      return uiText("Upload history");
    case "vault_marker":
      return uiText("Saved Revision ID");
    case "filename":
      return uiText("Original filename");
    case "sliced_archive":
      return uiText("Sliced archive name");
    case "size":
      return uiText("File size");
    default:
      return uiText("Other match method");
  }
}

function WorkHeader({ id, title, count }: { id: string; title: string; count?: string }) {
  return (
    <header className="printer-explorer-header">
      <h2 id={id} className="text-sm font-semibold">
        {title}
      </h2>
      {count && <span className="text-xs text-muted-foreground">{count}</span>}
    </header>
  );
}

function Details({ fields }: { fields: readonly (readonly [string, ReactNode])[] }) {
  return (
    <dl className="printer-explorer-details">
      {fields.map(([label, value]) => (
        <div key={label}>
          <dt className="text-muted-foreground">{label}</dt>
          <dd>{value}</dd>
        </div>
      ))}
    </dl>
  );
}

function useExplorerFocus(label: string) {
  const explorer = useRef<HTMLElement>(null);
  const selectedButton = useRef<HTMLButtonElement>(null);
  const back = useRef<HTMLButtonElement>(null);
  const heading = useRef<HTMLHeadingElement>(null);

  useEffect(() => {
    // The tablet tree can open after the viewport resizes, rewrapping every
    // row above the inspector. Follow the actual available width.
    const host = explorer.current;
    if (!host || !("ResizeObserver" in globalThis)) return;
    let width = host.clientWidth;
    const observer = new ResizeObserver(() => {
      if (host.clientWidth === width) return;
      width = host.clientWidth;
      const button = back.current;
      if (
        button?.getClientRects().length &&
        (document.activeElement === button || document.activeElement === heading.current)
      ) {
        button.scrollIntoView({ block: "start" });
      }
    });
    observer.observe(host);
    return () => observer.disconnect();
  }, []);

  function revealDetails(row: HTMLTableRowElement) {
    // The container query exposes a return action only when the inspector
    // moves below the full list. Keep focus in the row for side-by-side panes.
    if (!back.current?.getClientRects().length) {
      row.querySelector("button")?.focus();
      return;
    }
    heading.current?.focus({ preventScroll: true });
    back.current.scrollIntoView({ block: "start" });
  }

  const returnAction = (
    <Button
      type="button"
      variant="ghost"
      ref={back}
      className="printer-explorer-back mb-2 min-h-11 max-w-full scroll-mt-3 whitespace-normal"
      onClick={() => {
        selectedButton.current?.focus({ preventScroll: true });
        selectedButton.current?.scrollIntoView({ block: "center" });
      }}
    >
      <ArrowUp className="size-4 shrink-0" aria-hidden />
      {label}
    </Button>
  );

  return { explorer, selectedButton, heading, revealDetails, returnAction };
}

function TableState({ message }: { message: string }) {
  return (
    <tr>
      <td colSpan={4} className="text-muted-foreground">
        <p role="status">{message}</p>
      </td>
    </tr>
  );
}

function FolderBranch({
  path,
  rootLabel,
  folders,
  current,
  expanded,
  navigate,
}: {
  path: string;
  rootLabel: string;
  folders: ReadonlyMap<string, string[]>;
  current: string;
  expanded: ReadonlySet<string>;
  navigate: (path: string) => void;
}) {
  const open = expanded.has(path);
  const children = folders.get(path) ?? [];
  return (
    <li>
      <button
        type="button"
        className="printer-explorer-folder hover:bg-muted focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring"
        aria-current={path === current ? "location" : undefined}
        onClick={() => navigate(path)}
      >
        {children.length > 0 &&
          (open ? <ChevronDown aria-hidden="true" /> : <ChevronRight aria-hidden="true" />)}
        <Folder aria-hidden="true" />
        <span>{path ? remoteFileName(path) : rootLabel}</span>
      </button>
      {open && children.length > 0 && (
        <ul>
          {children.map((child) => (
            <FolderBranch
              key={child}
              path={child}
              rootLabel={rootLabel}
              folders={folders}
              current={current}
              expanded={expanded}
              navigate={navigate}
            />
          ))}
        </ul>
      )}
    </li>
  );
}

interface PrinterFilesProps {
  printer: PrinterRead;
  files: readonly PrinterFileRead[];
  activeFilename?: string | null;
  authBlockReason?: string | null;
  startBlockReason?: string | null;
  deletionBlockReason?: string | null;
  startingId: number | null;
  deletingId: number | null;
  syncing: boolean;
  notes?: ReactNode;
  onSync: () => void;
  onStart: (file: PrinterFileRead) => void;
  onDelete: (file: PrinterFileRead) => void;
  onOpenJobs: () => void;
}

function offersStart(printer: PrinterRead, file: PrinterFileRead) {
  return (
    printer.provider !== "bambu_lan" ||
    (file.plate_index != null &&
      file.file_id != null &&
      file.original_filename?.toLowerCase().endsWith(".gcode.3mf") &&
      file.remote_filename.toLowerCase().endsWith(".3mf") &&
      ["upload_history", "vault_marker"].includes(file.matched_by)) ||
    /\.(?:gcode|gco|g)$/i.test(file.remote_filename)
  );
}

function SelectedFileActions({
  printer,
  file,
  active,
  authBlockReason,
  startBlockReason,
  deletionBlockReason,
  startingId,
  deletingId,
  onStart,
  onDelete,
}: Pick<
  PrinterFilesProps,
  | "printer"
  | "authBlockReason"
  | "startBlockReason"
  | "deletionBlockReason"
  | "startingId"
  | "deletingId"
  | "onStart"
  | "onDelete"
> & { file: PrinterFileRead; active: boolean }) {
  const startBlockReasonId = useId();
  const selectionBusy = startingId !== null || deletingId !== null;
  return (
    <>
      <div className="printer-explorer-actions">
        {offersStart(printer, file) && (
          <Button
            size="sm"
            onClick={() => onStart(file)}
            loading={startingId === file.id}
            disabled={
              !printer.access.can_print ||
              !printer.capabilities.can_start ||
              startBlockReason != null ||
              selectionBusy
            }
            aria-describedby={startBlockReason ? startBlockReasonId : undefined}
            title={authBlockReason ?? startBlockReason ?? uiText("Start this printer file")}
          >
            {uiText("Start")}
          </Button>
        )}
        {file.model_id && (
          <Button asChild size="sm" variant="outline">
            <Link href={`/models/${file.model_id}`}>{uiText("Open Model")}</Link>
          </Button>
        )}
        {printer.provider === "bambu_lan" && printer.access.can_admin && (
          <PrinterFileDownload file={file} disabled={selectionBusy} />
        )}
        <Button
          size="sm"
          variant="danger"
          onClick={() => onDelete(file)}
          loading={deletingId === file.id}
          disabled={
            !printer.access.can_admin ||
            (printer.provider !== "moonraker" && printer.provider !== "bambu_lan") ||
            selectionBusy ||
            active ||
            deletionBlockReason != null
          }
          title={
            active
              ? uiText("Cannot delete active print file")
              : (authBlockReason ?? deletionBlockReason ?? uiText("Delete this printer file"))
          }
        >
          {uiText("Delete")}
        </Button>
      </div>
      {printer.provider === "bambu_lan" && deletionBlockReason && (
        <p className="mt-2 text-xs text-muted-foreground">{deletionBlockReason}</p>
      )}
      {startBlockReason && (
        <p id={startBlockReasonId} className="mt-2 text-xs text-muted-foreground">
          {startBlockReason}
        </p>
      )}
    </>
  );
}

export function PrinterFiles({
  printer,
  files,
  activeFilename,
  authBlockReason,
  startBlockReason,
  deletionBlockReason,
  startingId,
  deletingId,
  syncing,
  notes,
  onSync,
  onStart,
  onDelete,
  onOpenJobs,
}: PrinterFilesProps) {
  useUiLocale();
  const id = useId();
  const status = useReadStatus(printerKeys.files(printer.id));
  const rootLabel =
    printer.provider === "moonraker"
      ? "gcodes"
      : printer.provider === "bambu_lan"
        ? "/cache"
        : uiText("Printer files");
  const inventory = useMemo(() => files.filter((file) => !file.missing_since), [files]);
  const folders = useMemo(() => buildFolders(inventory), [inventory]);
  const [path, setPath] = useState("");
  const [search, setSearch] = useState("");
  const { explorer, selectedButton, heading, revealDetails, returnAction } = useExplorerFocus(
    uiText("Printer files"),
  );
  const [selectedId, setSelectedId] = useState<number | null>(null);
  const [uploadOpen, setUploadOpen] = useState(false);
  const [uploadedFilename, setUploadedFilename] = useState<string | null>(null);
  const uploadedFile = inventory.find((file) => file.remote_filename === uploadedFilename);
  const uploadAction = printer.access.can_print && printer.capabilities.can_upload && (
    <Button size="sm" disabled={authBlockReason != null} onClick={() => setUploadOpen(true)}>
      {uiText("Upload from library")}
    </Button>
  );
  const current = ancestors(path).findLast((candidate) => folders.has(candidate)) ?? "";
  const breadcrumbs = ancestors(current);
  const query = search.trim().toLocaleLowerCase(currentLocale());
  const visible = inventory.filter((file) =>
    query
      ? matches(query, [file.remote_filename, file.original_filename, file.model_name])
      : directory(file.remote_filename) === current,
  );
  const selected = visible.find((file) => file.id === selectedId) ?? visible[0];

  function navigate(folder: string) {
    setPath(folder);
    setSearch("");
    setSelectedId(null);
  }

  const activeSelection = selected !== undefined && selected.remote_filename === activeFilename;
  const librarySource =
    selected?.model_id &&
    (selected.matched_by === "upload_history" || selected.matched_by === "vault_marker");
  return (
    <section ref={explorer} className="printer-explorer" aria-labelledby={id}>
      <WorkHeader
        id={id}
        title={uiText("Printer files")}
        count={
          printer.capabilities.can_list_files && status === "ready"
            ? uiText("printerFiles.syncedCount", { count: inventory.length })
            : undefined
        }
      />
      {uploadOpen && (
        <Suspense
          fallback={
            <p role="status" className="p-3 text-sm">
              {uiText("Loading...")}
            </p>
          }
        >
          <LibraryUpload
            printer={printer}
            onClose={() => setUploadOpen(false)}
            onUploaded={(filename) => {
              setUploadedFilename(filename);
              setUploadOpen(false);
            }}
          />
        </Suspense>
      )}
      {uploadedFilename !== null && (
        <div className="flex flex-wrap items-center gap-3 border-b border-border px-4 py-2 text-sm">
          <p role="status" className="min-w-0 break-words">
            {uiText("Uploaded {value1}", { value1: uploadedFilename })}
          </p>
          {printer.capabilities.can_list_files && uploadedFile && (
            <Button
              variant="outline"
              size="xs"
              onClick={() => {
                navigate(directory(uploadedFile.remote_filename));
                setSelectedId(uploadedFile.id);
              }}
            >
              {uiText("Inspect file")}
            </Button>
          )}
        </div>
      )}
      {notes}
      {!printer.capabilities.can_list_files ? (
        <div className="printer-explorer-unsupported">
          <p className="text-sm text-muted-foreground">{uiText("printers.filesNotListed")}</p>
          <p className="text-sm">
            {uiText(
              printer.capabilities.can_upload
                ? "Files you send appear in Jobs."
                : "printerFiles.monitorOnly",
            )}
          </p>
          <Button size="sm" variant="outline" onClick={onOpenJobs}>
            {uiText("Open in Jobs")}
          </Button>
          {uploadAction}
        </div>
      ) : (
        <>
          <div className="printer-explorer-toolbar">
            <nav aria-label={uiText("Printer file path")} className="printer-explorer-path">
              {breadcrumbs.map((crumb, index) => (
                <span key={crumb}>
                  {index > 0 && <ChevronRight aria-hidden="true" />}
                  {crumb === current ? (
                    <span className="font-semibold" aria-current="location">
                      {crumb ? remoteFileName(crumb) : rootLabel}
                    </span>
                  ) : (
                    <Button variant="ghost" size="xs" onClick={() => navigate(crumb)}>
                      {crumb ? remoteFileName(crumb) : rootLabel}
                    </Button>
                  )}
                </span>
              ))}
            </nav>
            <Input
              className="printer-explorer-search"
              type="search"
              aria-label={uiText("Search files")}
              placeholder={uiText("Search files")}
              value={search}
              onChange={(event) => setSearch(event.target.value)}
            />
            <Button
              size="sm"
              variant="outline"
              onClick={onSync}
              loading={syncing}
              disabled={!printer.access.can_admin}
              title={authBlockReason ?? uiText("Sync printer files")}
            >
              {uiText("Sync printer files")}
            </Button>
            {uploadAction}
          </div>
          <div className="printer-explorer-files">
            <nav aria-label={uiText("Folders")} className="printer-explorer-folders">
              <h3 className="mb-2 text-sm font-semibold">{uiText("Folders")}</h3>
              <ul>
                <FolderBranch
                  path=""
                  rootLabel={rootLabel}
                  folders={folders}
                  current={current}
                  expanded={new Set(breadcrumbs)}
                  navigate={navigate}
                />
              </ul>
            </nav>
            <div className="printer-explorer-table">
              <table aria-label={uiText("Printer files")}>
                <thead>
                  <tr>
                    <th scope="col">{uiText("Name")}</th>
                    <th scope="col">{uiText("Size")}</th>
                    <th scope="col">{uiText("Library")}</th>
                    <th scope="col">{uiText("Last seen")}</th>
                  </tr>
                </thead>
                <tbody>
                  {visible.map((file) => {
                    const title = printerFileTitle(file);
                    const detail = query
                      ? file.remote_filename
                      : remoteFileName(file.remote_filename);
                    return (
                      <tr
                        key={file.id}
                        data-selected={file.id === selected?.id}
                        onClick={({ currentTarget }) => {
                          setSelectedId(file.id);
                          revealDetails(currentTarget);
                        }}
                      >
                        <td>
                          <h3>
                            <button
                              type="button"
                              className="printer-explorer-pick focus-visible:ring-2 focus-visible:ring-ring"
                              ref={file.id === selected?.id ? selectedButton : undefined}
                              aria-pressed={file.id === selected?.id}
                            >
                              {title}
                            </button>
                          </h3>
                          {detail !== title && (
                            <p className="printer-explorer-secondary">{detail}</p>
                          )}
                        </td>
                        <td>{file.size_bytes === null ? "—" : formatBytes(file.size_bytes)}</td>
                        <td>
                          <StatePill icon={file.model_id ? CircleCheck : undefined}>
                            {uiText(file.model_id ? "Matched" : "External")}
                          </StatePill>
                        </td>
                        <td>{dateValue(file.last_seen_at, "short")}</td>
                      </tr>
                    );
                  })}
                  {visible.length === 0 && (
                    <TableState
                      message={
                        status === "error"
                          ? uiText("Could not load printer files.")
                          : status === "loading"
                            ? uiText("Loading...")
                            : query
                              ? uiText("No files match your search.")
                              : inventory.length === 0
                                ? uiText("No printer files synced yet.")
                                : uiText("No files in this folder.")
                      }
                    />
                  )}
                </tbody>
              </table>
            </div>
            <aside className="printer-explorer-inspector" aria-label={uiText("Selected file")}>
              {selected && returnAction}
              <h3 ref={heading} tabIndex={-1} className="printer-explorer-secondary">
                {uiText("Selected file")}
              </h3>
              {selected ? (
                <>
                  <p className="printer-explorer-title">{printerFileTitle(selected)}</p>
                  <p className="wrap-anywhere font-mono text-xs">{selected.remote_filename}</p>
                  <dl className="mt-3 space-y-1 text-xs">
                    <dt className="text-muted-foreground">{uiText("Original filename")}</dt>
                    <dd className="wrap-anywhere">
                      {selected.original_filename ?? uiText("Not recorded")}
                    </dd>
                  </dl>
                  <Details
                    fields={[
                      [uiText("Model"), selected.model_name ?? "—"],
                      ...(selected.plate_index != null
                        ? [[uiText("Plate"), String(selected.plate_index)] as const]
                        : []),
                      [
                        uiText("Size"),
                        selected.size_bytes === null ? "—" : formatBytes(selected.size_bytes),
                      ],
                      [uiText("Source"), uiText(librarySource ? "Library" : "Printer")],
                      ...(selected.model_id
                        ? [[uiText("Library match"), matchLabel(selected.matched_by)] as const]
                        : []),
                      [uiText("Last seen"), dateValue(selected.last_seen_at)],
                    ]}
                  />
                  <SelectedFileActions
                    printer={printer}
                    file={selected}
                    active={activeSelection}
                    authBlockReason={authBlockReason}
                    startBlockReason={startBlockReason}
                    deletionBlockReason={deletionBlockReason}
                    startingId={startingId}
                    deletingId={deletingId}
                    onStart={onStart}
                    onDelete={onDelete}
                  />
                </>
              ) : (
                <p className="mt-2 text-sm text-muted-foreground">
                  {uiText("Select a file to inspect it.")}
                </p>
              )}
            </aside>
          </div>
          <p className="printer-explorer-footnote text-xs text-muted-foreground">
            {printer.provider === "bambu_lan"
              ? uiText(
                  "To print a sliced 3MF from the Library, choose its plate when sending the Revision.",
                )
              : uiText(
                  "An active print file cannot be deleted. Start checks the loaded material; it does not check that the G-code is safe for this printer.",
                )}
          </p>
        </>
      )}
    </section>
  );
}

export function PrinterRecentRuns({
  printerId,
  jobs,
  inventory,
  jobsHref,
}: {
  printerId: number;
  jobs: readonly PrintJobRead[];
  inventory: ReturnType<typeof printerArtifactInventory>;
  jobsHref: string;
}) {
  useUiLocale();
  const status = useReadStatus(printerKeys.jobs(printerId));
  const recent = jobs
    .flatMap((job) => {
      if (job.printer_id !== printerId) return [];
      if (job.state !== "completed" && job.state !== "failed" && job.state !== "cancelled")
        return [];
      const finished = parseApiInstant(job.finished_at);
      return finished ? [{ job, finished }] : [];
    })
    .sort((left, right) => right.finished.getTime() - left.finished.getTime())
    .slice(0, 4);
  if (status === "ready" && recent.length === 0 && jobs.length > 0) return null;

  return (
    <section className="printer-desk-section" aria-label={uiText("Print history")}>
      <div className="printer-desk-heading">
        <h2>{uiText("Print history")}</h2>
        <Link href={jobsHref} className={buttonVariants({ variant: "outline", size: "xs" })}>
          {uiText("Jobs")}
        </Link>
      </div>
      {recent.length > 0 && (
        <ul className="divide-y divide-border">
          {recent.map(({ job }, index) => {
            const elapsed = printDuration(job);
            const title = identifyPrintJob(job, inventory).title;
            return (
              <li key={job.id} className="printer-recent-run">
                <div className="min-w-0">
                  <p className="break-words font-medium">{title}</p>
                  <div className="mt-0.5 text-xs text-muted-foreground">
                    {dateValue(job.finished_at, "short")}
                    {elapsed !== null && ` · ${formatDuration(elapsed)}`}
                  </div>
                  {job.state === "failed" && job.error && (
                    <p className="mt-0.5 text-xs text-muted-foreground wrap-anywhere">
                      {printErrorText(job.error)}
                    </p>
                  )}
                  {job.production_cost && <PrintJobCost cost={job.production_cost} />}
                  <div className="mt-1 flex flex-wrap items-center gap-2">
                    <PrintPhoto photo={finishPhotoOf(job, printerId, title)} />
                    <PrintReviewControl
                      job={job}
                      modelId={job.model_id}
                      variant={index === 0 ? "prompt" : "compact"}
                    />
                    <AttemptHistoryAction jobId={job.id} earlier={job.earlier_attempts} />
                  </div>
                </div>
                <div className={outcomeTone(shownOutcome(job)) ?? "text-muted-foreground"}>
                  <JobOutcome job={job} />
                </div>
              </li>
            );
          })}
        </ul>
      )}
      {(status === "error" || recent.length === 0) && (
        <p className="py-1 text-xs text-muted-foreground">
          {status === "error"
            ? uiText("Could not load print history.")
            : status === "loading"
              ? uiText("Loading...")
              : uiText("No print jobs yet.")}
        </p>
      )}
    </section>
  );
}

function useLinkedJob(printerId: number, jobs: readonly PrintJobRead[], listed: boolean) {
  const candidate = Number(useSearchParams().get("job"));
  const id = Number.isSafeInteger(candidate) && candidate > 0 ? candidate : null;
  const missing = id !== null && listed && !jobs.some((job) => job.id === id);
  const query = useQuery({
    ...printerJobOptions(printerId, id),
    enabled: missing,
  });
  return { id, job: missing ? (query.data ?? null) : null };
}

interface PrinterRun {
  job: PrintJobRead;
  title: string;
  artifact: string;
  original: string | null | undefined;
  elapsed: number | null;
  photo: ReturnType<typeof finishPhotoOf>;
}

function PrinterJobRow({
  row: { job, title, artifact, original, elapsed, photo },
  sectionId,
  selected,
  pick,
  onSelect,
  onOpenPhoto,
}: {
  row: PrinterRun;
  sectionId: string;
  selected: boolean;
  pick: RefObject<HTMLButtonElement | null>;
  onSelect: (row: HTMLTableRowElement) => void;
  onOpenPhoto: () => void;
}) {
  return (
    <tr data-selected={selected} onClick={({ currentTarget }) => onSelect(currentTarget)}>
      <td>
        {photo && (
          <PrintPhotoThumbnail photo={photo} onOpen={onOpenPhoto} className="float-right ml-3" />
        )}
        <h3>
          <button
            type="button"
            className="printer-explorer-pick focus-visible:ring-2 focus-visible:ring-ring"
            ref={selected ? pick : undefined}
            aria-pressed={selected}
            aria-describedby={`${sectionId}-run-${job.id} ${sectionId}-outcome-${job.id}`}
          >
            {title}
          </button>
        </h3>
        <p id={`${sectionId}-run-${job.id}`} className="printer-explorer-secondary">
          {uiText("Run #{value1}", { value1: String(job.id) })}
          {(original ?? artifact) !== title ? ` · ${original ?? artifact}` : ""}
        </p>
        {job.production_cost && <PrintJobCost cost={job.production_cost} />}
      </td>
      <td id={`${sectionId}-outcome-${job.id}`} className={outcomeTone(shownOutcome(job))}>
        <JobOutcome job={job} />
        {job.review && (
          <p className="mt-1 text-xs text-muted-foreground">{printReviewLabel(job.review)}</p>
        )}
      </td>
      <td>{dateValue(job.finished_at, "short")}</td>
      <td>{elapsed === null ? "—" : formatDuration(elapsed)}</td>
    </tr>
  );
}

function listedCount(rows: readonly PrinterRun[]) {
  const sent = rows.filter(({ job }) => shownOutcome(job) === "sent").length;
  const runs = rows.length - sent;
  return [
    (runs > 0 || sent === 0) && uiText("printerJobs.runCount", { count: runs }),
    sent > 0 && uiText("printerJobs.sentCount", { count: sent }),
  ]
    .filter(Boolean)
    .join(" · ");
}

function RecordingAction({
  printer,
  job,
  title,
}: {
  printer: PrinterRead;
  job: PrintJobRead;
  title: string;
}) {
  if (printer.provider !== "bambu_lan" || !printer.access.can_admin || job.state !== "completed")
    return null;
  return (
    <PrintTimelapse
      key={job.id}
      printerId={printer.id}
      jobId={job.id}
      filename={title}
      date={dateValue(job.finished_at)}
    />
  );
}

export function PrinterJobHistory({
  printer,
  jobs,
  files,
  canViewPhotos = false,
}: {
  printer: PrinterRead;
  jobs: readonly PrintJobRead[];
  files: readonly PrinterFileRead[];
  canViewPhotos?: boolean;
}) {
  useUiLocale();
  const id = useId();
  const status = useReadStatus(printerKeys.jobs(printer.id));
  const [search, setSearch] = useState("");
  const [outcome, setOutcome] = useState<ShownOutcome | "">("");
  const { explorer, selectedButton, heading, revealDetails, returnAction } = useExplorerFocus(
    uiText("Print history"),
  );
  const linked = useLinkedJob(printer.id, jobs, status === "ready");
  const [selectedId, setSelectedId] = useState<number | null>(linked.id);
  const [photoId, setPhotoId] = useState<number | null>(null);
  const [evidenceId, setEvidenceId] = useState<number | null>(null);
  const inventory = useMemo(() => printerArtifactInventory(files), [files]);
  const rows = (linked.job ? [linked.job, ...jobs] : jobs).map((job) => {
    const identity = identifyPrintJob(job, inventory);
    return {
      job,
      ...identity,
      elapsed: printDuration(job),
      photo: finishPhotoOf(job, printer.id, identity.title),
    };
  });
  const query = search.trim().toLocaleLowerCase(currentLocale());
  const visible = rows.filter(
    ({ job, title, artifact, original }) =>
      (!outcome || shownOutcome(job) === outcome) &&
      (!query || matches(query, [title, artifact, original, job.remote_filename, `#${job.id}`])),
  );
  const selected = visible.find(({ job }) => job.id === selectedId) ?? visible[0];
  const openPhoto = rows.find(({ job }) => job.id === photoId)?.photo ?? null;
  const evidence = rows.find(({ job }) => job.id === evidenceId);
  const archived = (job: PrintJobRead) =>
    job.model_id > 0 && isArchivedPrintArtifact(job.artifact_evidence);

  return (
    <section ref={explorer} className="printer-explorer" aria-labelledby={id}>
      <WorkHeader
        id={id}
        title={uiText("Print history")}
        count={status === "ready" ? listedCount(visible) : undefined}
      />
      <div className="printer-explorer-toolbar">
        <Input
          className="printer-explorer-search"
          type="search"
          aria-label={uiText("Search runs")}
          placeholder={uiText("Search runs")}
          value={search}
          onChange={(event) => setSearch(event.target.value)}
        />
        <select
          className={`${inputClasses} printer-explorer-outcome`}
          aria-label={uiText("Outcome")}
          value={outcome}
          onChange={({ target: { value } }) => setOutcome(isShownOutcome(value) ? value : "")}
        >
          <option value="">{uiText("All outcomes")}</option>
          {Object.entries(OUTCOME_LABELS).map(([state, label]) => (
            <option key={state} value={state}>
              {uiText(label)}
            </option>
          ))}
        </select>
      </div>
      <div className="printer-explorer-jobs">
        <div className="printer-explorer-table">
          <table aria-label={uiText("Print history")}>
            <thead>
              <tr>
                <th scope="col">{uiText("printer.historyPrintColumn")}</th>
                <th scope="col">{uiText("Outcome")}</th>
                <th scope="col">{uiText("Finished")}</th>
                <th scope="col">{uiText("Duration")}</th>
              </tr>
            </thead>
            <tbody>
              {visible.map((row) => (
                <PrinterJobRow
                  key={row.job.id}
                  row={row}
                  sectionId={id}
                  selected={row.job.id === selected?.job.id}
                  pick={selectedButton}
                  onSelect={(element) => {
                    setSelectedId(row.job.id);
                    revealDetails(element);
                  }}
                  onOpenPhoto={() => setPhotoId(row.job.id)}
                />
              ))}
              {visible.length === 0 && (
                <TableState
                  message={
                    status === "error"
                      ? uiText("Could not load print history.")
                      : status === "loading"
                        ? uiText("Loading...")
                        : query || outcome
                          ? uiText("No runs match your filters.")
                          : uiText("No print jobs yet.")
                  }
                />
              )}
            </tbody>
          </table>
        </div>
        <aside className="printer-explorer-inspector" aria-label={uiText("Selected run")}>
          {selected && returnAction}
          <h3 ref={heading} tabIndex={-1} className="printer-explorer-secondary">
            {uiText("Selected run")}
          </h3>
          {selected ? (
            <>
              <p className="printer-explorer-title">{selected.title}</p>
              <p className="printer-explorer-secondary">
                {uiText("Run #{value1}", { value1: String(selected.job.id) })}
                {selected.original && selected.original !== selected.title
                  ? ` · ${selected.original}`
                  : ""}
              </p>
              {selected.photo && (
                <PrintPhotoThumbnail
                  photo={selected.photo}
                  onOpen={() => setPhotoId(selected.job.id)}
                  className="mt-3 w-full"
                />
              )}
              {canViewPhotos && selected.job.is_print && (
                <PastFailureAlerts
                  key={`alerts-${selected.job.id}`}
                  printerId={printer.id}
                  jobId={selected.job.id}
                  title={selected.title}
                />
              )}
              <div className="mt-3 empty:hidden">
                <PrintReviewControl
                  key={selected.job.id}
                  job={selected.job}
                  modelId={selected.job.model_id}
                  variant="prompt"
                />
              </div>
              <Details
                fields={[
                  [uiText("Result"), <JobOutcome key="result" job={selected.job} />],
                  ...(selected.job.state === "failed" && selected.job.error
                    ? [[uiText("Reason"), printErrorText(selected.job.error)] as const]
                    : []),
                  ...(selected.job.feed_assignment?.some((feed) => feed.spool_replaced)
                    ? [[uiText("Filament feeds"), uiText("Spool replaced")] as const]
                    : []),
                  ...(selected.job.feed_assignment ?? []).flatMap((feed) =>
                    feed.printer_estimated_usage_pct_points == null
                      ? []
                      : [
                          [
                            uiText("Filament {value1}", { value1: feed.filament_index + 1 }),
                            uiText("Used about {value1}% of the spool (printer estimate)", {
                              value1: formatNumber(feed.printer_estimated_usage_pct_points),
                            }),
                          ] as const,
                        ],
                  ),
                  [uiText("Created"), dateValue(selected.job.created_at)],
                  [uiText("Started"), dateValue(selected.job.started_at)],
                  [uiText("Finished"), dateValue(selected.job.finished_at)],
                  [
                    uiText("Duration"),
                    selected.elapsed === null
                      ? uiText("Not recorded")
                      : formatDuration(selected.elapsed),
                  ],
                  [
                    uiText("Progress"),
                    `${formatNumber(selected.job.progress * 100, { maximumFractionDigits: 0 })}%`,
                  ],
                  [
                    uiText("Source"),
                    uiText(selected.job.source === "vault" ? "Library" : "Printer"),
                  ],
                  ...(selected.job.source === "external"
                    ? [[uiText("Evidence"), knownUiText(selected.job.artifact_evidence)] as const]
                    : []),
                ]}
              />
              <div className="printer-explorer-actions">
                <RecordingAction printer={printer} job={selected.job} title={selected.title} />
                <AttemptHistoryAction
                  jobId={selected.job.id}
                  earlier={selected.job.earlier_attempts}
                />
                <Suspense fallback={null}>
                  <QueueAgain key={selected.job.id} job={selected.job} printer={printer} />
                </Suspense>
                {selected.job.started_at && (
                  <Button asChild size="sm" variant="outline">
                    <Link href={`/printers/${printer.id}?tab=telemetry&job=${selected.job.id}`}>
                      {uiText("View telemetry")}
                    </Link>
                  </Button>
                )}
                {archived(selected.job) && (
                  <Button asChild size="sm" variant="outline">
                    <Link href={`/models/${selected.job.model_id}`}>{uiText("Open Model")}</Link>
                  </Button>
                )}
                <Button size="sm" variant="outline" onClick={() => setEvidenceId(selected.job.id)}>
                  {uiText("Evidence")}
                </Button>
              </div>
            </>
          ) : (
            <p className="mt-2 text-sm text-muted-foreground">
              {uiText("Select a run to inspect it.")}
            </p>
          )}
        </aside>
      </div>
      <PrintPhotoDialog photo={openPhoto} onClose={() => setPhotoId(null)} />
      <Modal
        open={evidence !== undefined}
        onClose={() => setEvidenceId(null)}
        title={evidence?.title ?? uiText("Evidence")}
        className="max-w-3xl"
      >
        {evidence && (
          <PrintJobReproducibility
            job={evidence.job}
            previewHref={archived(evidence.job) ? `/models/${evidence.job.model_id}` : null}
          />
        )}
      </Modal>
    </section>
  );
}
