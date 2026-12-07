"use client";

import { useEffect, useId, useMemo, useRef, useState, useSyncExternalStore } from "react";
import { useQuery } from "@tanstack/react-query";
import { ChevronDown, ChevronRight, File, FileArchive, RefreshCw } from "lucide-react";

import { getJobStatus } from "@/lib/api/jobs";
import { selectArchiveEntries } from "@/lib/api/models";
import { useAuth } from "@/lib/auth-context";
import { ApiError, userMessage } from "@/lib/errors";
import { onAuthChange } from "@/lib/auth-store";
import { getSessionVersion, requireSessionVersion } from "@/lib/session-transport";
import { formatBytes } from "@/lib/format";
import { useUiLocale } from "@/lib/i18n";
import { uiMessage, uiText, type MessageKey } from "@/lib/locale";
import { useCollectionLookup, useCollectionSearch } from "@/lib/queries";
import { listTasks, trackImportJob, updateTask } from "@/lib/task-center";
import { toast } from "@/lib/toast";
import type {
  ArchiveEntry,
  ArchiveManifest,
  ArchiveSkipReason,
  CollectionNodeRead,
  JobStatus,
} from "@/types";

import { Input, inputClasses } from "@/components/ui/input";
import { Checkbox } from "@/components/ui/checkbox";
import { Button } from "@/components/ui/button";
import { DropdownMenu } from "@/components/ui/dropdown-menu";
import { CollectionPicker } from "@/components/collection-picker";
import {
  SelectionBrowserToolbar,
  SelectionBrowserViewport,
  SelectionBrowserBreadcrumbs,
  SelectionFolderCard,
  SelectionItemCard,
} from "@/components/selection-browser";
import { Modal } from "@/components/ui/modal";

class ArchiveReviewUnavailableError extends Error {}

function manifestFromJob(job: JobStatus): ArchiveManifest {
  const result = job.result;
  if (
    job.kind !== "ingestion.archive_inspect" ||
    job.state !== "completed" ||
    result?.kind !== "archive_manifest" ||
    !result.archive_id ||
    !result.archive_name ||
    !Array.isArray(result.entries)
  ) {
    throw new ArchiveReviewUnavailableError(uiText("This ZIP is not ready for review."));
  }
  return {
    archive_id: result.archive_id,
    archive_name: result.archive_name,
    entries: result.entries,
    // A review finished before inner archives were opened recorded neither.
    expanded_archives: result.expanded_archives ?? [],
    skipped_archives: result.skipped_archives ?? [],
  };
}

const SKIP_REASONS = {
  layer_limit: "Inside too many archives",
  encrypted: "Password-protected",
  corrupt: "Damaged or unreadable",
  unsupported_format: "Archive format not supported",
  format_unavailable: "This server can't extract this format",
  too_many_entries: "Too many files",
  too_large: "Too large when extracted",
  compression_ratio: "Expands far more than its size",
  path_too_deep: "File paths too long or too deep",
  unsafe_entry: "Contains an unsafe file path",
  duplicate_entry: "Paths clash with other files",
} as const satisfies Record<ArchiveSkipReason, MessageKey>;

/** `parts/arm.rar/v2/arm.stl` as `parts/arm.rar › v2/arm.stl` when the rar was opened. */
function archivePath(name: string, archives: ReadonlySet<string>): string {
  const parts = name.replaceAll("\\", "/").split("/");
  let path = "";
  let shown = "";
  parts.forEach((part, index) => {
    path = index === 0 ? part : `${path}/${part}`;
    shown += part;
    if (index < parts.length - 1) shown += archives.has(path) ? " › " : "/";
  });
  return shown;
}

function segments(entry: ArchiveEntry): string[] {
  return entry.name.replaceAll("\\", "/").split("/");
}

function parentOf(entry: ArchiveEntry): string | null {
  const parts = segments(entry);
  return parts.length > 1 ? parts.slice(0, -1).join("/") : null;
}

export function ArchiveReviewDialog({ jobId, onClose }: { jobId: string; onClose: () => void }) {
  const [mountedSession] = useState(getSessionVersion);
  const session = useSyncExternalStore(onAuthChange, getSessionVersion, getSessionVersion);
  if (session !== mountedSession) return null;
  return <ArchiveReview key={jobId} jobId={jobId} onClose={onClose} session={session} />;
}

function ArchiveReview({
  jobId,
  onClose,
  session,
}: {
  jobId: string;
  onClose: () => void;
  session: number;
}) {
  useUiLocale();
  const { user } = useAuth();
  // The first folder a non-administrator may write to, found without listing
  // the library (#295).
  const writableProbe = useCollectionSearch("", "edit", { enabled: !user?.is_superuser });
  const firstWritable = writableProbe.data?.pages[0]?.items[0] ?? null;
  // A completed archive manifest is immutable review input, not a live Job poll.
  const manifestQuery = useQuery({
    queryKey: ["archive-manifest", session, jobId],
    queryFn: async ({ signal }) => {
      requireSessionVersion(session);
      return manifestFromJob(await getJobStatus(jobId, { signal }));
    },
    staleTime: Infinity,
    retry: false,
  });
  const denied =
    manifestQuery.error instanceof ApiError && [401, 403, 404].includes(manifestQuery.error.status);
  const manifest = denied ? null : (manifestQuery.data ?? null);
  const loadError =
    manifestQuery.error instanceof ArchiveReviewUnavailableError
      ? manifestQuery.error.message
      : manifestQuery.error
        ? userMessage(manifestQuery.error)
        : null;
  const live = useRef(true);
  useEffect(() => {
    live.current = true;
    return () => {
      live.current = false;
    };
  }, []);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [mode, setMode] = useState<"separate" | "multipart">("separate");
  const [groupName, setGroupName] = useState<string | null>(null);
  const [partNames, setPartNames] = useState<Record<string, string>>({});
  const [cover, setCover] = useState<string | null>(null);
  const [documents, setDocuments] = useState<Set<string>>(new Set());
  const [openFiles, setOpenFiles] = useState<"documents" | "omitted" | "skipped" | null>(null);
  const filesId = useId();
  const defaultGroupName = manifest?.archive_name.replace(/\.[^.]+$/, "") ?? "";
  const nameForPart = (name: string) =>
    partNames[name] ??
    name
      .split("/")
      .at(-1)!
      .replace(/\.[^.]+$/, "");
  const invalidIntake =
    documents.size > 100 ||
    (mode === "multipart" &&
      (selected.size > 100 ||
        !(groupName ?? defaultGroupName).trim() ||
        (groupName ?? defaultGroupName).trim().length > 255 ||
        [...selected].some(
          (name) => !nameForPart(name).trim() || nameForPart(name).trim().length > 128,
        )));
  const [folder, setFolder] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  // The collection picked, "none" for the vault root, or undefined for no pick yet.
  const [pickedCollection, setPickedCollection] = useState<CollectionNodeRead | "none" | undefined>(
    undefined,
  );
  const [pickerOpen, setPickerOpen] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const task = listTasks().find((item) => item.jobId === jobId);
  const collection: string | null =
    pickedCollection !== undefined
      ? pickedCollection === "none"
        ? null
        : pickedCollection.path
      : (task?.archiveCollection ?? (!user?.is_superuser ? (firstWritable?.path ?? null) : null));
  // A destination that was not picked here still needs its names.
  const destinationLookup = useCollectionLookup(pickedCollection === undefined ? collection : null);
  const destinationLabel =
    pickedCollection !== undefined && pickedCollection !== "none"
      ? pickedCollection.display_path
      : destinationLookup.data?.collection.path === collection
        ? destinationLookup.data.collection.display_path
        : null;
  const tags = task?.archiveTags ?? [];

  const importable = useMemo(
    () => manifest?.entries.filter((entry) => entry.file_type !== null) ?? [],
    [manifest],
  );
  const archiveFolders = useMemo(
    () => new Set(manifest?.expanded_archives.map((archive) => archive.path) ?? []),
    [manifest],
  );
  const skippedArchives = manifest?.skipped_archives ?? [];
  const fullPath = (name: string) =>
    `${manifest?.archive_name ?? ""} › ${archivePath(name, archiveFolders)}`;
  const auxiliary = manifest?.entries.filter((entry) => entry.file_type === null) ?? [];
  const auxiliaryGroups = [
    {
      kind: "documents",
      label: uiText("Documents"),
      entries: auxiliary.filter((entry) => entry.is_document || entry.is_image),
    },
    {
      kind: "omitted",
      label: uiText("Omitted files"),
      entries: auxiliary.filter((entry) => !entry.is_document && !entry.is_image),
    },
  ] as const;
  const search = query.trim().toLocaleLowerCase();
  const visibleFiles = (
    search
      ? importable.filter((entry) => entry.name.toLocaleLowerCase().includes(search))
      : importable.filter((entry) => parentOf(entry) === folder)
  ).sort((a, b) => a.name.localeCompare(b.name, undefined, { numeric: true }));
  const folders = useMemo(() => {
    const children = new Set<string>();
    for (const entry of importable) {
      const parent = parentOf(entry);
      if (parent === null) continue;
      const prefix = folder === null ? "" : `${folder}/`;
      if (!parent.startsWith(prefix)) continue;
      const remainder = parent.slice(prefix.length);
      const child = remainder.split("/")[0];
      if (child) children.add(prefix + child);
    }
    return [...children].sort((a, b) => a.localeCompare(b));
  }, [folder, importable]);
  const breadcrumbs =
    folder?.split("/").map((_, index, parts) => parts.slice(0, index + 1).join("/")) ?? [];

  function toggle(name: string) {
    setSelected((current) => {
      const next = new Set(current);
      if (next.has(name)) next.delete(name);
      else next.add(name);
      return next;
    });
  }

  function toggleDocument(name: string) {
    setDocuments((current) => {
      const next = new Set(current);
      if (next.has(name)) next.delete(name);
      else next.add(name);
      return next;
    });
  }

  function filesInFolder(path: string): ArchiveEntry[] {
    return importable.filter((entry) => entry.name.startsWith(`${path}/`));
  }

  function toggleFolder(path: string) {
    const names = filesInFolder(path).map((entry) => entry.name);
    setSelected((current) => {
      const next = new Set(current);
      const allSelected = names.every((name) => next.has(name));
      for (const name of names) {
        if (allSelected) next.delete(name);
        else next.add(name);
      }
      return next;
    });
  }

  async function importSelected() {
    if (
      !manifest ||
      selected.size === 0 ||
      submitting ||
      invalidIntake ||
      (!user?.is_superuser && !collection)
    )
      return;
    setSubmitting(true);
    try {
      if (!live.current) return;
      requireSessionVersion(session);
      const accepted = await selectArchiveEntries(manifest.archive_id, {
        names: [...selected],
        intake:
          mode === "multipart"
            ? {
                mode,
                name: (groupName ?? defaultGroupName).trim(),
                cover,
                documents: [...documents],
                parts: [...selected].map((name) => ({
                  entry_name: name,
                  name: nameForPart(name).trim(),
                })),
              }
            : { mode, documents: [...documents] },
        collection: collection ?? undefined,
        tags: tags.length ? tags.join(",") : undefined,
      });
      requireSessionVersion(session);
      if (!live.current) return;
      trackImportJob(
        accepted.job_id,
        uiMessage("Import {value1}", { value1: manifest.archive_name }),
      );
      if (task) updateTask(task.id, { archiveReviewDone: true });
      toast.info(uiText("Selected ZIP files are importing in the background."));
      onClose();
    } catch (error) {
      if (!live.current || session !== getSessionVersion()) return;
      toast.error(error);
      setSubmitting(false);
    }
  }

  return (
    <Modal
      open
      onClose={onClose}
      title={uiText("Choose ZIP files")}
      className="flex max-h-[90dvh] max-w-5xl flex-col"
      footer={
        manifest && (
          <div className="flex w-full flex-wrap items-end justify-between gap-3">
            <p role="status" className="text-sm text-muted-foreground">
              {uiText("{value1} of {value2} files selected", {
                value1: String(selected.size),
                value2: String(importable.length),
              })}
            </p>
            <div className="flex w-full flex-col gap-3 sm:w-auto sm:flex-row sm:items-end sm:gap-2">
              <div className="flex min-w-0 flex-col gap-1 text-xs text-muted-foreground">
                {uiText("Destination collection")}
                <DropdownMenu
                  open={pickerOpen}
                  onOpenChange={setPickerOpen}
                  align="end"
                  role="dialog"
                  contentClassName="w-72 border border-border bg-popover p-2 text-popover-foreground shadow-lg"
                  trigger={
                    <Button
                      type="button"
                      variant="outline"
                      aria-haspopup="dialog"
                      aria-expanded={pickerOpen}
                      onClick={() => setPickerOpen((value) => !value)}
                      className="dropdown-field w-full justify-between text-left sm:max-w-56"
                    >
                      <span className="truncate">
                        {destinationLabel ??
                          (collection === null
                            ? user?.is_superuser
                              ? uiText("Vault root")
                              : uiText("Choose a collection")
                            : collection)}
                      </span>
                      <ChevronDown className="h-4 w-4 shrink-0 text-muted-foreground" aria-hidden />
                    </Button>
                  }
                >
                  <CollectionPicker
                    autoFocus
                    minRole="edit"
                    selectedPath={collection ?? ""}
                    onSelect={(picked) => {
                      setPickedCollection(picked ?? "none");
                      setPickerOpen(false);
                    }}
                    noneLabel={user?.is_superuser ? uiText("Vault root") : undefined}
                    emptyLabel={uiText("No editable collections.")}
                  />
                </DropdownMenu>
              </div>
              <div className="flex flex-wrap items-center justify-end gap-2">
                <Button variant="outline" onClick={onClose}>
                  {uiText("Cancel")}
                </Button>
                <Button
                  disabled={
                    selected.size === 0 ||
                    submitting ||
                    invalidIntake ||
                    (!user?.is_superuser && !collection)
                  }
                  onClick={() => void importSelected()}
                >
                  {submitting
                    ? uiText("Importing…")
                    : uiText("Import {value1} selected", { value1: String(selected.size) })}
                </Button>
              </div>
            </div>
          </div>
        )
      }
    >
      <div className="flex flex-col gap-4">
        <p className="break-words text-sm text-muted-foreground">
          {manifest
            ? uiText(
                "Choose the files to add from {value1}. Your selection stays while you browse.",
                {
                  value1: manifest.archive_name,
                },
              )
            : uiText("Loading ZIP files…")}
        </p>
        {loadError && (
          <div className="flex flex-col gap-3">
            <p role="alert" className="text-sm text-destructive">
              {loadError}
            </p>
            <Button
              variant="outline"
              className="self-end"
              onClick={() => void manifestQuery.refetch()}
              disabled={manifestQuery.isFetching}
            >
              <RefreshCw className="h-4 w-4" aria-hidden />
              {uiText("Retry")}
            </Button>
            <Button variant="outline" className="self-end" onClick={onClose}>
              {uiText("Cancel")}
            </Button>
          </div>
        )}
        {manifest && (
          <>
            <p className="text-sm text-muted-foreground">
              {uiText(
                "Each selected model file creates or reuses a Model. Subfolders become collections; changing the collection does not move source files.",
              )}
            </p>
            <fieldset className="space-y-3 rounded border border-border p-3" disabled={submitting}>
              <legend className="px-1 text-sm font-medium">{uiText("Import as")}</legend>
              <div className="flex flex-wrap gap-4 text-sm">
                <label className="flex items-center gap-2">
                  <input
                    type="radio"
                    name="archive-grouping"
                    checked={mode === "separate"}
                    onChange={() => setMode("separate")}
                  />
                  {uiText("Separate Models")}
                </label>
                <label className="flex items-center gap-2">
                  <input
                    type="radio"
                    name="archive-grouping"
                    checked={mode === "multipart"}
                    onChange={() => setMode("multipart")}
                  />
                  {uiText("Multipart Model")}
                </label>
              </div>
              {mode === "multipart" && (
                <div className="space-y-3">
                  <label className="block space-y-1 text-sm">
                    <span>{uiText("Multipart name")}</span>
                    <Input
                      value={groupName ?? defaultGroupName}
                      onChange={(event) => setGroupName(event.target.value)}
                      maxLength={255}
                    />
                  </label>
                  <p className="text-sm text-muted-foreground">
                    {uiText(
                      "Creates references to the selected Models after every required piece and guide has imported. Originals stay unchanged.",
                    )}
                  </p>
                  <label className="block space-y-1 text-sm">
                    <span>{uiText("Multipart cover")}</span>
                    <select
                      value={cover ?? ""}
                      onChange={(event) => setCover(event.target.value || null)}
                      className={inputClasses}
                    >
                      <option value="">{uiText("No selected cover")}</option>
                      {manifest.entries
                        .filter(
                          (entry) => entry.is_image && /\.(png|jpe?g|webp)$/i.test(entry.name),
                        )
                        .map((entry) => (
                          <option key={entry.name} value={entry.name}>
                            {entry.name}
                          </option>
                        ))}
                    </select>
                  </label>
                  {[...selected].map((name) => (
                    <label key={name} className="block space-y-1 text-sm">
                      <span className="break-all">
                        {uiText("Piece name: {value1}", { value1: name })}
                      </span>
                      <Input
                        value={nameForPart(name)}
                        onChange={(event) =>
                          setPartNames((current) => ({ ...current, [name]: event.target.value }))
                        }
                        maxLength={128}
                      />
                    </label>
                  ))}
                </div>
              )}
              {invalidIntake && (
                <p role="alert" className="text-sm text-destructive">
                  {uiText(
                    "Enter valid names and select at most 100 pieces for a Multipart and 100 Documents.",
                  )}
                </p>
              )}
            </fieldset>
            {(auxiliary.length > 0 || skippedArchives.length > 0) && (
              <div className="divide-y divide-border rounded-md border border-border">
                {auxiliaryGroups.map(({ kind, label, entries }) => {
                  if (entries.length === 0) return null;
                  const open = openFiles === kind;
                  const selectable = kind === "documents";
                  const panelId = `${filesId}-${kind}`;
                  const Chevron = open ? ChevronDown : ChevronRight;
                  return (
                    <section key={kind} aria-label={label}>
                      <Button
                        type="button"
                        variant="ghost"
                        className="w-full justify-start"
                        aria-controls={panelId}
                        aria-expanded={open}
                        onClick={() => setOpenFiles(open ? null : kind)}
                      >
                        <Chevron className="h-4 w-4 shrink-0" aria-hidden />
                        <span>{label}</span>{" "}
                        <span className="ml-auto text-muted-foreground">
                          {selectable
                            ? uiText("{value1} of {value2} selected", {
                                value1: String(documents.size),
                                value2: String(entries.length),
                              })
                            : entries.length}
                        </span>
                      </Button>
                      <div id={panelId} hidden={!open}>
                        <p className="px-3 pb-2 text-sm text-muted-foreground">
                          {selectable
                            ? uiText("Choose guides or images to import as Documents.")
                            : uiText("Unsupported files will be skipped.")}
                        </p>
                        <ul className="max-h-48 divide-y divide-border overflow-y-auto overscroll-contain border-t border-border px-3">
                          {entries.map((entry) => {
                            const filename = segments(entry).at(-1);
                            const parent = parentOf(entry);
                            const name = (
                              <span className="block min-w-0" title={entry.name}>
                                <span className="block wrap-anywhere font-medium">{filename}</span>
                                {parent && (
                                  <span className="block truncate text-muted-foreground">
                                    {parent}
                                  </span>
                                )}
                              </span>
                            );
                            return (
                              <li
                                key={entry.name}
                                className="flex min-w-0 items-start justify-between gap-3 py-2 text-sm"
                              >
                                {selectable ? (
                                  <label className="flex min-w-0 flex-1 items-start gap-2">
                                    <Checkbox
                                      ariaLabel={entry.name}
                                      checked={documents.has(entry.name)}
                                      className="shrink-0"
                                      disabled={submitting}
                                      onChange={() => toggleDocument(entry.name)}
                                    />
                                    {name}
                                  </label>
                                ) : (
                                  name
                                )}
                                <span className="shrink-0 text-right text-muted-foreground">
                                  {selectable && (
                                    <span className="block">
                                      {entry.is_image ? uiText("Image") : uiText("Document")}
                                    </span>
                                  )}
                                  <span className="block whitespace-nowrap">
                                    {formatBytes(entry.size_bytes)}
                                  </span>
                                </span>
                              </li>
                            );
                          })}
                        </ul>
                      </div>
                    </section>
                  );
                })}
                {skippedArchives.length > 0 && (
                  <section aria-label={uiText("Archives not opened")}>
                    <Button
                      type="button"
                      variant="ghost"
                      className="w-full justify-start"
                      aria-controls={`${filesId}-skipped`}
                      aria-expanded={openFiles === "skipped"}
                      onClick={() => setOpenFiles(openFiles === "skipped" ? null : "skipped")}
                    >
                      {openFiles === "skipped" ? (
                        <ChevronDown className="h-4 w-4 shrink-0" aria-hidden />
                      ) : (
                        <ChevronRight className="h-4 w-4 shrink-0" aria-hidden />
                      )}
                      <span>{uiText("Archives not opened")}</span>{" "}
                      <span className="ml-auto text-muted-foreground">
                        {skippedArchives.length}
                      </span>
                    </Button>
                    <div id={`${filesId}-skipped`} hidden={openFiles !== "skipped"}>
                      <p className="px-3 pb-2 text-sm text-muted-foreground">
                        {uiText("Their files can't be imported from this upload.")}
                      </p>
                      <ul className="max-h-48 divide-y divide-border overflow-y-auto overscroll-contain border-t border-border px-3">
                        {skippedArchives.map((archive) => (
                          <li
                            key={archive.path}
                            className="flex min-w-0 items-start justify-between gap-3 py-2 text-sm"
                          >
                            <span className="block min-w-0" title={fullPath(archive.path)}>
                              <span className="block wrap-anywhere font-medium">
                                {archive.path.split("/").at(-1)}
                              </span>
                              <span className="block text-muted-foreground">
                                {uiText(SKIP_REASONS[archive.reason])}
                              </span>
                            </span>
                            <span className="shrink-0 whitespace-nowrap text-right text-muted-foreground">
                              {formatBytes(archive.size_bytes)}
                            </span>
                          </li>
                        ))}
                      </ul>
                    </div>
                  </section>
                )}
              </div>
            )}
            <SelectionBrowserToolbar
              query={query}
              onQueryChange={setQuery}
              searchLabel={uiText("Search ZIP files")}
              summary={uiText("{value1} importable files in this ZIP", {
                value1: String(importable.length),
              })}
              selectLabel={uiText("Select all {value1} ZIP files", {
                value1: String(importable.length),
              })}
              clearLabel={uiText("Clear selection")}
              selectDisabled={importable.length === 0 || selected.size === importable.length}
              clearDisabled={selected.size === 0}
              onSelectAll={() => setSelected(new Set(importable.map((entry) => entry.name)))}
              onClear={() => setSelected(new Set())}
            />
            <SelectionBrowserBreadcrumbs
              label={uiText("Browse ZIP folders")}
              items={[
                {
                  key: "root",
                  label: uiText("ZIP root"),
                  current: folder === null,
                  onClick: () => setFolder(null),
                },
                ...breadcrumbs.map((path) => ({
                  key: path,
                  label: path.split("/").at(-1) ?? path,
                  current: folder === path,
                  onClick: () => setFolder(path),
                })),
              ]}
            />
            <SelectionBrowserViewport
              path={folder ?? ""}
              pageKey={JSON.stringify([folder, search])}
            >
              {visibleFiles.length === 0 && (search || folders.length === 0) && (
                <p className="py-8 text-sm text-muted-foreground">
                  {importable.length === 0
                    ? uiText("No importable 3D files in this archive.")
                    : uiText("No ZIP files match here.")}
                </p>
              )}
              <ul
                aria-label={uiText("ZIP contents")}
                className="grid grid-cols-1 gap-2 sm:grid-cols-2 md:grid-cols-3"
              >
                {!search &&
                  folders.map((path) => {
                    const children = filesInFolder(path);
                    const selectedCount = children.filter((entry) =>
                      selected.has(entry.name),
                    ).length;
                    const allSelected = selectedCount === children.length;
                    const name = path.slice(path.lastIndexOf("/") + 1);
                    return (
                      <li key={path} className="min-w-0">
                        <SelectionFolderCard
                          name={name}
                          path={fullPath(path)}
                          openLabel={uiText("Open folder {value1}", { value1: name })}
                          onOpen={() => setFolder(path)}
                          icon={
                            archiveFolders.has(path) ? (
                              <FileArchive
                                className="h-5 w-5 shrink-0 text-muted-foreground"
                                aria-hidden
                              />
                            ) : undefined
                          }
                          summary={
                            archiveFolders.has(path)
                              ? uiText("Archive · {value1} of {value2} files selected", {
                                  value1: String(selectedCount),
                                  value2: String(children.length),
                                })
                              : uiText("{value1} of {value2} files selected", {
                                  value1: String(selectedCount),
                                  value2: String(children.length),
                                })
                          }
                          selection={{
                            selected: allSelected,
                            partial: selectedCount > 0,
                            label: uiText(
                              allSelected ? "Deselect folder {value1}" : "Select folder {value1}",
                              { value1: name },
                            ),
                            onToggle: () => toggleFolder(path),
                          }}
                        />
                      </li>
                    );
                  })}
                {visibleFiles.map((entry) => (
                  <li key={entry.name} className="min-w-0">
                    <SelectionItemCard
                      name={
                        search
                          ? archivePath(entry.name, archiveFolders)
                          : (segments(entry).at(-1) ?? entry.name)
                      }
                      label={entry.name}
                      title={fullPath(entry.name)}
                      icon={<File className="h-5 w-5 shrink-0 text-muted-foreground" aria-hidden />}
                      summary={
                        <>
                          {entry.file_type?.toUpperCase()} · {formatBytes(entry.size_bytes)}
                        </>
                      }
                      selected={selected.has(entry.name)}
                      onToggle={() => toggle(entry.name)}
                    />
                  </li>
                ))}
              </ul>
            </SelectionBrowserViewport>
          </>
        )}
      </div>
    </Modal>
  );
}
