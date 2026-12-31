import { FileBox, Upload, X } from "lucide-react";
import { useId, useRef, useState, type FormEvent } from "react";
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
  ["empty_file", "uploads.error.empty"],
]);

function ParentFields({
  open,
  parentId,
  mergeId,
  submitting,
  onChange,
}: {
  open: DesignVersionRead[];
  parentId: number;
  mergeId: number | null;
  submitting: boolean;
  onChange: (parentId: number, mergeId: number | null) => void;
}) {
  return (
    <>
      <label className="field-label">
        {uiText("designVersions.basedOn")}
        <select
          value={parentId}
          disabled={submitting}
          onChange={(event) => {
            const next = Number(event.target.value);
            onChange(next, mergeId === next ? null : mergeId);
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
        <label className="field-label">
          <span>
            {uiText("designVersions.mergeFrom")}{" "}
            <span className="font-normal text-muted-foreground">{uiText("Optional")}</span>
          </span>
          <select
            value={mergeId ?? ""}
            disabled={submitting}
            onChange={(event) => {
              onChange(parentId, event.target.value === "" ? null : Number(event.target.value));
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
    </>
  );
}

function GeometryDrop({
  file,
  submitting,
  onSelect,
}: {
  file: File | null;
  submitting: boolean;
  onSelect: (file: File | null) => void;
}) {
  const [dragActive, setDragActive] = useState(false);
  const input = useRef<HTMLInputElement>(null);
  return (
    <>
      <input
        ref={input}
        type="file"
        accept={MESH_ACCEPT}
        onChange={(event) => onSelect(event.target.files?.[0] ?? null)}
        className="sr-only"
        aria-label={uiText("designVersions.sourceFile")}
      />
      <div
        onDragEnter={(event) => {
          event.preventDefault();
          setDragActive(true);
        }}
        onDragOver={(event) => event.preventDefault()}
        onDragLeave={() => setDragActive(false)}
        onDrop={(event) => {
          event.preventDefault();
          setDragActive(false);
          onSelect(event.dataTransfer.files[0] ?? null);
        }}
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
                onSelect(null);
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
            <span className="text-xs text-muted-foreground">{uiText("or drop files here")}</span>
          </>
        )}
      </div>
    </>
  );
}

function PreflightNotice({
  review,
  onOpenVersion,
}: {
  review: Review;
  onOpenVersion: (number: number) => void;
}) {
  return (
    <>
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
        <p role="alert" className="rounded-md border border-warning/40 bg-warning/10 p-3 text-sm">
          {review.result.model_name
            ? uiText("designVersions.conflictNamed", { model: review.result.model_name })
            : uiText("designVersions.conflict")}
        </p>
      )}
    </>
  );
}

function DescriptionFields({
  label,
  notes,
  submitting,
  onLabel,
  onNotes,
}: {
  label: string;
  notes: string;
  submitting: boolean;
  onLabel: (label: string) => void;
  onNotes: (notes: string) => void;
}) {
  return (
    <>
      <label className="field-label">
        <span>
          {uiText("designVersions.versionName")}{" "}
          <span className="font-normal text-muted-foreground">{uiText("Optional")}</span>
        </span>
        <Input
          value={label}
          maxLength={128}
          disabled={submitting}
          onChange={(event) => onLabel(event.target.value)}
          placeholder={uiText("designVersions.versionNamePlaceholder")}
        />
      </label>
      <label className="field-label">
        <span>
          {uiText("designVersions.whatChanged")}{" "}
          <span className="font-normal text-muted-foreground">{uiText("Optional")}</span>
        </span>
        <textarea
          value={notes}
          maxLength={4096}
          rows={3}
          disabled={submitting}
          onChange={(event) => onNotes(event.target.value)}
          placeholder={uiText("designVersions.whatChangedPlaceholder")}
          className={cn(inputClasses, "h-auto resize-none")}
        />
      </label>
    </>
  );
}

function usePreflight(modelId: number) {
  const [review, setReview] = useState<Review>({ state: "idle" });
  const digest = useRef<{ file: File; hash: string } | null>(null);
  const checkToken = useRef(0);
  async function check(file: File, parents: number[]) {
    const token = ++checkToken.current;
    setReview({ state: "checking" });
    try {
      const hash = digest.current?.file === file ? digest.current.hash : await sha256Blob(file);
      if (token !== checkToken.current) return;
      digest.current = { file, hash };
      const result = await preflightDesignVersion(modelId, hash, parents);
      if (token === checkToken.current) setReview({ state: "done", result });
    } catch {
      if (token === checkToken.current) setReview({ state: "unavailable" });
    }
  }
  function reset() {
    checkToken.current += 1;
    digest.current = null;
    setReview({ state: "idle" });
  }
  return { review, check, reset };
}

function refusalOf(file: File): MessageKey | null {
  if (!isGeometry(file.name)) return "designVersions.geometryOnly";
  return file.size === 0 ? "uploads.error.empty" : null;
}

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
  const preflight = usePreflight(modelId);
  const review = preflight.review;
  const [label, setLabel] = useState("");
  const [notes, setNotes] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [progress, setProgress] = useState<number | null>(null);
  const parents = mergeId === null ? [parentId] : [parentId, mergeId];
  const parent = versions.find((version) => version.id === parentId) ?? basedOn;
  const open = versions.filter((version) => !version.archived_at);
  const submitting = progress !== null;
  const inFlight = useRef(false);

  function selectFile(next: File | null) {
    setError(null);
    preflight.reset();
    const refusal = next && refusalOf(next);
    if (refusal) {
      setFile(null);
      setError(uiText(refusal));
      return;
    }
    setFile(next);
    if (next) void preflight.check(next, parents);
  }

  const blocked =
    review.state === "checking" ||
    (review.state === "done" && review.result.status !== "available");

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (inFlight.current || blocked) return;
    if (!file) {
      setError(uiText("designVersions.chooseFile"));
      return;
    }
    inFlight.current = true;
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
      inFlight.current = false;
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
          <ParentFields
            open={open}
            parentId={parentId}
            mergeId={mergeId}
            submitting={submitting}
            onChange={(nextParent, nextMerge) => {
              setParentId(nextParent);
              setMergeId(nextMerge);
              if (file)
                void preflight.check(
                  file,
                  nextMerge === null ? [nextParent] : [nextParent, nextMerge],
                );
            }}
          />

          <div className="space-y-1.5">
            <span className="block text-field font-medium text-foreground">
              {uiText("designVersions.sourceFile")}
            </span>
            <GeometryDrop file={file} submitting={submitting} onSelect={selectFile} />
            <PreflightNotice review={review} onOpenVersion={onOpenVersion} />
          </div>

          <DescriptionFields
            label={label}
            notes={notes}
            submitting={submitting}
            onLabel={setLabel}
            onNotes={setNotes}
          />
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
