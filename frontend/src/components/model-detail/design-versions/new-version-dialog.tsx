import { FileBox, Upload, X } from "lucide-react";
import { useId, useRef, useState, type DragEvent as ReactDragEvent, type FormEvent } from "react";
import { Button } from "@/components/ui/button";
import { Input, inputClasses } from "@/components/ui/input";
import { Localized } from "@/components/ui/localized";
import { Modal } from "@/components/ui/modal";
import { publishDesignVersion } from "@/features/library/publish-design-version";
import { preflightDesignVersion } from "@/lib/api/design-versions";
import { sha256Blob } from "@/lib/artifact-upload";
import { MESH_ACCEPT } from "@/lib/bulk-upload";
import { parseApiError } from "@/lib/errors";
import { formatBytes } from "@/lib/format";
import { uiText, type MessageKey } from "@/lib/locale";
import { cn } from "@/lib/utils";
import type { DesignVersionPreflightRead, DesignVersionRead } from "@/types";
import { versionName, versionTag } from "./version-format";

const GEOMETRY = new Set(MESH_ACCEPT.split(","));

function isGeometry(name: string) {
  const lower = name.toLowerCase();
  if (lower.endsWith(".gcode.3mf")) return false;
  const dot = lower.lastIndexOf(".");
  return dot > 0 && GEOMETRY.has(lower.slice(dot));
}

type Review =
  | { state: "idle" }
  | { state: "checking" }
  | { state: "done"; result: DesignVersionPreflightRead }
  | { state: "unavailable" };

const FAILURES = new Map<string, MessageKey>([
  ["design_version_duplicate", "designVersions.duplicate"],
  ["design_source_conflict", "designVersions.conflict"],
  ["design_version_parent_not_found", "designVersions.parentMissing"],
  ["design_version_parent_duplicate", "designVersions.parentMissing"],
  ["design_version_archived", "designVersions.archivedRefused"],
  ["forbidden", "designVersions.forbidden"],
  ["unsupported_file_type", "designVersions.geometryOnly"],
]);

/**
 * Create a version from uploaded geometry. The active version stays where it
 * is: only an explicit activation changes what prints by default.
 */
export function NewVersionDialog({
  modelId,
  versions,
  basedOn,
  active,
  onClose,
  onCreated,
  onOpenVersion,
}: {
  modelId: number;
  versions: DesignVersionRead[];
  basedOn: DesignVersionRead;
  active: DesignVersionRead | null;
  onClose: () => void;
  onCreated: () => Promise<void>;
  onOpenVersion: (number: number) => void;
}) {
  const formId = useId();
  const [parentId, setParentId] = useState(basedOn.id);
  const [mergeId, setMergeId] = useState<number | null>(null);
  const [file, setFile] = useState<File | null>(null);
  const [digest, setDigest] = useState<string | null>(null);
  const [review, setReview] = useState<Review>({ state: "idle" });
  const [label, setLabel] = useState("");
  const [notes, setNotes] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [progress, setProgress] = useState<number | null>(null);
  const [dragActive, setDragActive] = useState(false);
  const input = useRef<HTMLInputElement>(null);
  const checkToken = useRef(0);
  const parents = mergeId === null ? [parentId] : [parentId, mergeId];
  const parent = versions.find((version) => version.id === parentId) ?? basedOn;
  const open = versions.filter((version) => !version.archived_at);
  const submitting = progress !== null;

  async function check(nextFile: File, nextParents: number[]) {
    const token = ++checkToken.current;
    setReview({ state: "checking" });
    try {
      const hash = digest && file === nextFile ? digest : await sha256Blob(nextFile);
      if (token !== checkToken.current) return;
      setDigest(hash);
      const result = await preflightDesignVersion(modelId, hash, nextParents);
      if (token === checkToken.current) setReview({ state: "done", result });
    } catch {
      // The server checks again when the upload is applied.
      if (token === checkToken.current) setReview({ state: "unavailable" });
    }
  }

  function selectFile(next: File | null) {
    setError(null);
    setDigest(null);
    checkToken.current += 1;
    if (next && !isGeometry(next.name)) {
      setFile(null);
      setReview({ state: "idle" });
      setError(uiText("designVersions.geometryOnly"));
      return;
    }
    setFile(next);
    if (next) void check(next, parents);
    else setReview({ state: "idle" });
  }

  function onDrop(event: ReactDragEvent<HTMLElement>) {
    event.preventDefault();
    setDragActive(false);
    selectFile(event.dataTransfer.files[0] ?? null);
  }

  const blocked =
    review.state === "checking" ||
    (review.state === "done" && review.result.status !== "available");

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (submitting || blocked) return;
    if (!file) {
      setError(uiText("designVersions.chooseFile"));
      return;
    }
    setError(null);
    setProgress(0);
    try {
      await publishDesignVersion(modelId, { file, parentIds: parents, label, notes }, (step) =>
        setProgress(
          step.totalBytes ? Math.round((step.transferredBytes / step.totalBytes) * 100) : 0,
        ),
      );
      await onCreated();
    } catch (cause) {
      const code = parseApiError(cause).code;
      const key = FAILURES.get(code) ?? FAILURES.get(cause instanceof Error ? cause.message : "");
      setError(uiText(key ?? "designVersions.createFailed"));
      setProgress(null);
    }
  }

  return (
    <Localized>
      <Modal
        open
        onClose={() => {
          if (!submitting) onClose();
        }}
        title={uiText("designVersions.newTitle")}
        description={
          active
            ? uiText("designVersions.newDescription", {
                parent: versionTag(parent),
                active: versionTag(active),
              })
            : undefined
        }
        footer={
          <>
            <Button type="button" variant="outline" onClick={onClose} disabled={submitting}>
              {uiText("Cancel")}
            </Button>
            <Button type="submit" form={formId} loading={submitting} disabled={blocked}>
              {submitting
                ? uiText("designVersions.creating", { progress })
                : uiText("designVersions.create")}
            </Button>
          </>
        }
      >
        <form id={formId} noValidate onSubmit={submit} className="space-y-4">
          <label className="block space-y-1.5 text-sm font-medium text-foreground">
            {uiText("designVersions.basedOn")}
            <select
              value={parentId}
              disabled={submitting}
              onChange={(event) => {
                const next = Number(event.target.value);
                setParentId(next);
                const nextMerge = mergeId === next ? null : mergeId;
                setMergeId(nextMerge);
                if (file) void check(file, nextMerge === null ? [next] : [next, nextMerge]);
              }}
              className={inputClasses}
            >
              {open.map((version) => (
                <option key={version.id} value={version.id}>
                  {versionName(version)}
                </option>
              ))}
            </select>
          </label>
          {open.length > 1 && (
            <label className="block space-y-1.5 text-sm font-medium text-foreground">
              {uiText("designVersions.mergeFrom")}{" "}
              <span className="font-normal text-muted-foreground">{uiText("Optional")}</span>
              <select
                value={mergeId ?? ""}
                disabled={submitting}
                onChange={(event) => {
                  const next = event.target.value === "" ? null : Number(event.target.value);
                  setMergeId(next);
                  if (file) void check(file, next === null ? [parentId] : [parentId, next]);
                }}
                className={inputClasses}
              >
                <option value="">{uiText("designVersions.noMerge")}</option>
                {open
                  .filter((version) => version.id !== parentId)
                  .map((version) => (
                    <option key={version.id} value={version.id}>
                      {versionName(version)}
                    </option>
                  ))}
              </select>
            </label>
          )}

          <input
            ref={input}
            type="file"
            accept={MESH_ACCEPT}
            onChange={(event) => selectFile(event.target.files?.[0] ?? null)}
            className="sr-only"
            aria-label={uiText("designVersions.sourceFile")}
          />
          <div className="space-y-1.5">
            <span className="text-sm font-medium text-foreground">
              {uiText("designVersions.sourceFile")}
            </span>
            <div
              onDragEnter={(event) => {
                event.preventDefault();
                setDragActive(true);
              }}
              onDragOver={(event) => event.preventDefault()}
              onDragLeave={() => setDragActive(false)}
              onDrop={onDrop}
              className={cn(
                "flex items-center gap-3 rounded-lg border border-dashed border-input bg-plate p-3 transition-[background-color,border-color] duration-press",
                dragActive && "border-primary bg-primary-soft",
              )}
            >
              {file ? (
                <>
                  <FileBox className="size-5 shrink-0 text-muted-foreground" aria-hidden />
                  <div className="min-w-0 flex-1">
                    <p className="wrap-anywhere text-sm font-medium text-foreground">{file.name}</p>
                    <p className="text-xs text-muted-foreground">{formatBytes(file.size)}</p>
                  </div>
                  <Button
                    type="button"
                    variant="ghost"
                    size="icon-sm"
                    disabled={submitting}
                    onClick={() => {
                      selectFile(null);
                      if (input.current) input.current.value = "";
                    }}
                    aria-label={uiText("Remove selected file")}
                  >
                    <X className="size-4" aria-hidden />
                  </Button>
                </>
              ) : (
                <>
                  <Upload className="size-5 shrink-0 text-muted-foreground" aria-hidden />
                  <Button type="button" variant="outline" onClick={() => input.current?.click()}>
                    {uiText("Choose file")}
                  </Button>
                  <span className="text-xs text-muted-foreground">
                    {uiText("or drop files here")}
                  </span>
                </>
              )}
            </div>
            {review.state === "checking" && (
              <p role="status" className="text-xs text-muted-foreground">
                {uiText("designVersions.checking")}
              </p>
            )}
            {review.state === "done" && review.result.status === "duplicate" && (
              <div
                role="alert"
                className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-warning/40 bg-warning/10 p-3 text-sm"
              >
                <span>
                  {uiText("designVersions.duplicateOf", {
                    version: versionTag({ number: review.result.design_version_number }),
                  })}
                </span>
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  onClick={() =>
                    review.result.status === "duplicate" &&
                    onOpenVersion(review.result.design_version_number)
                  }
                >
                  {uiText("designVersions.openVersion", {
                    version: versionTag({ number: review.result.design_version_number }),
                  })}
                </Button>
              </div>
            )}
            {review.state === "done" && review.result.status === "conflict" && (
              <p
                role="alert"
                className="rounded-md border border-warning/40 bg-warning/10 p-3 text-sm"
              >
                {review.result.model_name
                  ? uiText("designVersions.conflictNamed", { model: review.result.model_name })
                  : uiText("designVersions.conflict")}
              </p>
            )}
          </div>

          <label className="block space-y-1.5 text-sm font-medium text-foreground">
            {uiText("designVersions.versionName")}{" "}
            <span className="font-normal text-muted-foreground">{uiText("Optional")}</span>
            <Input
              value={label}
              maxLength={128}
              disabled={submitting}
              onChange={(event) => setLabel(event.target.value)}
              placeholder={uiText("designVersions.versionNamePlaceholder")}
            />
          </label>
          <label className="block space-y-1.5 text-sm font-medium text-foreground">
            {uiText("designVersions.whatChanged")}{" "}
            <span className="font-normal text-muted-foreground">{uiText("Optional")}</span>
            <textarea
              value={notes}
              maxLength={4096}
              rows={3}
              disabled={submitting}
              onChange={(event) => setNotes(event.target.value)}
              placeholder={uiText("designVersions.whatChangedPlaceholder")}
              className={cn(inputClasses, "h-auto resize-none")}
            />
          </label>
          {error && (
            <p
              role="alert"
              className="rounded-md border border-destructive/30 bg-destructive/10 p-3 text-sm text-destructive"
            >
              {error}
            </p>
          )}
        </form>
      </Modal>
    </Localized>
  );
}
