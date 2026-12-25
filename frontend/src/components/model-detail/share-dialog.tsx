"use client";

import { currentLocale, uiText } from "@/lib/locale";
import { useUiLocale } from "@/lib/i18n";

import {
  type Dispatch,
  type SetStateAction,
  useEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import { Check, Copy, Loader2 } from "lucide-react";

import { onAuthChange } from "@/lib/auth-store";
import { userMessage } from "@/lib/errors";
import { useModelShares } from "@/lib/queries/share";
import { getSessionVersion } from "@/lib/session-transport";
import { copyText } from "@/lib/clipboard";
import { toast } from "@/lib/toast";
import type { FileRead, ShareLinkRead } from "@/types";
import { ErrorState } from "@/components/ui/error-state";
import { Modal } from "@/components/ui/modal";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { ChoiceField } from "./choice-field";
import { Localized } from "@/components/ui/localized";

function shareUrl(path: string): string {
  // Server-side rendering has no origin to prefix; the relative path is still usable.
  if (!("window" in globalThis)) return path;
  return `${window.location.origin}${path}`;
}

/** Whether the share link reached the clipboard; the dialog reports either outcome. */
function copyReached(text: string): Promise<boolean> {
  return copyText(text).then(
    () => true,
    () => false,
  );
}

type ShareDialogProps = {
  modelId: number;
  modelName?: string;
  /** The files of the shared Design Version only. */
  files: readonly FileRead[];
  /** The version the link pins; omitted, the server pins the active one. */
  designVersion?: { id: number; name: string };
  open: boolean;
  onClose: () => void;
};

export function ShareDialog(props: ShareDialogProps) {
  const session = useSyncExternalStore(onAuthChange, getSessionVersion, getSessionVersion);
  const [wasOpen, setWasOpen] = useState(props.open);
  const [visit, setVisit] = useState(0);
  if (props.open !== wasOpen) {
    setWasOpen(props.open);
    if (props.open) setVisit(visit + 1);
  }
  return <ShareForm key={`${session}:${props.modelId}:${visit}`} {...props} session={session} />;
}

function ShareForm({
  modelId,
  modelName,
  files,
  designVersion,
  open,
  onClose,
  session,
}: ShareDialogProps & { session: number }) {
  useUiLocale();
  const { list, create, revoke } = useModelShares(modelId, session, open);
  const [creating, setCreating] = useState(false);
  const [expiresInDays, setExpiresInDays] = useState(7);
  const [expiresError, setExpiresError] = useState<string | null>(null);
  const [allowDownload, setAllowDownload] = useState(false);
  const gcodeFiles = useMemo(() => files.filter((f) => f.file_type === "gcode"), [files]);
  const initialRevision = gcodeFiles.find((file) => file.is_recommended) ?? gcodeFiles.at(-1);
  const [revisionScope, setRevisionScope] = useState<"all" | "selected">(
    initialRevision ? "selected" : "all",
  );
  const [selectedRevisionIds, setSelectedRevisionIds] = useState<number[]>(
    initialRevision ? [initialRevision.id] : [],
  );
  const [newLink, setNewLink] = useState<{ id: number; url: string } | null>(null);

  const active = useRef(open);
  useEffect(() => {
    active.current = open;
    return () => {
      active.current = false;
    };
  }, [open]);
  const current = () => active.current && session === getSessionVersion();

  async function doCreate() {
    if (!Number.isInteger(expiresInDays) || expiresInDays < 1 || expiresInDays > 365) {
      setExpiresError(uiText("Enter a whole number of days from 1 to 365."));
      document.getElementById("share-expires-days")?.focus();
      return;
    }
    setExpiresError(null);
    setCreating(true);
    try {
      const created = await create({
        expires_in_days: expiresInDays,
        allow_download: allowDownload,
        revision_file_ids: revisionScope === "selected" ? selectedRevisionIds : null,
        design_version_id: designVersion?.id,
      });
      if (!current()) return;
      const full = shareUrl(created.url);
      setNewLink({ id: created.id, url: full });
      const reached = await copyReached(full);
      if (!current()) return;
      if (reached) toast.success(uiText("Share link created and copied."));
      else
        toast.warning(
          uiText("Share link created."),
          uiText("Copy failed. Select the text and copy it manually."),
        );
    } catch (e) {
      if (current()) toast.error(e);
    } finally {
      setCreating(false);
    }
  }

  async function doRevoke(id: number) {
    try {
      const revoked = await revoke(id);
      if (current()) setNewLink((link) => (link?.id === revoked.id ? null : link));
    } catch (e) {
      if (current()) toast.error(e);
    }
  }

  const createDisabled =
    creating || (revisionScope === "selected" && selectedRevisionIds.length === 0);

  return (
    <Localized>
      <Modal
        open={open}
        onClose={onClose}
        title={modelName ? uiText("Share {value1}", { value1: modelName }) : uiText("Share model")}
        description={uiText(
          "Choose which Revisions the link exposes, whether files can be downloaded, and when access expires.",
        )}
        className="max-w-160"
        footer={
          <>
            <Button variant="outline" onClick={onClose}>
              {uiText("Cancel")}
            </Button>
            <Button type="button" onClick={doCreate} disabled={createDisabled} loading={creating}>
              {uiText("Create link")}
            </Button>
          </>
        }
      >
        {modelName && (
          <div className="mb-5 grid grid-cols-[1fr_2fr] gap-4 bg-plate p-4 text-field">
            <span className="text-muted-foreground">{uiText("Model")}</span>
            <span className="break-words">{modelName}</span>
            {designVersion && (
              <>
                <span className="text-muted-foreground">
                  {uiText("designVersions.designVersion")}
                </span>
                <span className="break-words">{designVersion.name}</span>
              </>
            )}
          </div>
        )}
        <p className="mb-4 text-field text-muted-foreground">
          {uiText("Copy the new link after creating it. You can revoke access at any time.")}
        </p>
        <div className="space-y-5">
          <div className="space-y-4">
            <LinkAccess
              expiresInDays={expiresInDays}
              expiresError={expiresError}
              onExpiryChange={(days) => {
                setExpiresInDays(days);
                setExpiresError(null);
              }}
              allowDownload={allowDownload}
              onDownloadChange={setAllowDownload}
            />
            {gcodeFiles.length > 0 && (
              <SharedRevisions
                gcodeFiles={gcodeFiles}
                revisionScope={revisionScope}
                selectedRevisionIds={selectedRevisionIds}
                setRevisionScope={setRevisionScope}
                setSelectedRevisionIds={setSelectedRevisionIds}
              />
            )}
          </div>
          {newLink && <NewShareLink key={newLink.id} lastToken={newLink.url} current={current} />}
          <ActiveLinks list={list} doRevoke={doRevoke} />
        </div>
      </Modal>
    </Localized>
  );
}

function LinkAccess({
  expiresInDays,
  expiresError,
  onExpiryChange,
  allowDownload,
  onDownloadChange,
}: {
  expiresInDays: number;
  expiresError: string | null;
  onExpiryChange: (days: number) => void;
  allowDownload: boolean;
  onDownloadChange: (value: boolean) => void;
}) {
  return (
    <>
      <h3 className="text-sm font-semibold">{uiText("Link access")}</h3>
      <div className="space-y-4">
        <FormField
          label={uiText("Expires (days)")}
          htmlFor="share-expires-days"
          error={expiresError}
          errorId="share-expires-days-error"
        >
          <Input
            id="share-expires-days"
            type="number"
            min={1}
            max={365}
            value={expiresInDays}
            onChange={(e) => onExpiryChange(Number(e.target.value))}
            aria-invalid={expiresError ? true : undefined}
            aria-describedby={expiresError ? "share-expires-days-error" : undefined}
            className="w-40"
          />
        </FormField>
        <div className="flex items-center justify-between gap-4">
          <span className="text-field font-medium text-foreground">
            {uiText("Allow file download")}
          </span>
          <Switch
            checked={allowDownload}
            onChange={onDownloadChange}
            label={uiText("Allow file download")}
            stateLabels={{ on: uiText("On"), off: uiText("Off") }}
          />
        </div>
      </div>
    </>
  );
}

function SharedRevisions({
  gcodeFiles,
  revisionScope,
  selectedRevisionIds,
  setRevisionScope,
  setSelectedRevisionIds,
}: {
  gcodeFiles: FileRead[];
  revisionScope: "all" | "selected";
  selectedRevisionIds: number[];
  setRevisionScope: (value: "all" | "selected") => void;
  setSelectedRevisionIds: Dispatch<SetStateAction<number[]>>;
}) {
  function toggleRevision(id: number) {
    setSelectedRevisionIds((current) =>
      current.includes(id) ? current.filter((candidate) => candidate !== id) : [...current, id],
    );
  }

  return (
    <div className="space-y-4 border-t border-border pt-5">
      <h3 className="text-sm font-semibold">{uiText("Included Revisions")}</h3>
      <ChoiceField<"all" | "selected" | number>
        label={uiText("Revisions")}
        value={
          revisionScope === "selected" && selectedRevisionIds.length === 1
            ? selectedRevisionIds[0]
            : revisionScope
        }
        onChange={(value) => {
          if (value === "all" || value === "selected") {
            setRevisionScope(value);
          } else {
            setRevisionScope("selected");
            setSelectedRevisionIds([value]);
          }
        }}
        options={[
          { value: "all", label: uiText("Every revision") },
          { value: "selected", label: uiText("Selected revisions") },
          ...gcodeFiles.map((file) => ({
            value: file.id,
            label: `${uiText("Rev ")}${file.gcode_revision_number ?? file.version}`,
          })),
        ]}
        inline
      />
      {revisionScope === "selected" && (
        <div className="max-h-72 overflow-y-auto divide-y divide-border">
          {gcodeFiles.map((f) => (
            <label
              key={f.id}
              className="flex items-start gap-3 py-4 hover:bg-surface-container-low"
            >
              <Checkbox
                checked={selectedRevisionIds.includes(f.id)}
                onChange={() => toggleRevision(f.id)}
                className="mt-0.5 shrink-0"
              />
              <span className="min-w-0">
                <span className="block text-sm font-semibold text-on-surface">
                  {uiText("Rev ")}
                  {f.gcode_revision_number ?? f.version}
                  {f.revision_label ? ` · ${f.revision_label}` : ""}
                  {f.is_recommended ? uiText(" · Recommended") : ""}
                </span>
                <span className="mt-1 block break-all text-field text-on-surface-variant">
                  {f.original_filename}
                </span>
              </span>
            </label>
          ))}
        </div>
      )}
    </div>
  );
}

function NewShareLink({ lastToken, current }: { lastToken: string; current: () => boolean }) {
  const [copied, setCopied] = useState(false);

  async function copyLast() {
    const reached = await copyReached(lastToken);
    if (!current()) return;
    if (!reached) {
      toast.error(uiText("Copy failed. Select the text and copy it manually."));
      return;
    }
    setCopied(true);
    setTimeout(() => setCopied(false), 1500);
  }

  return (
    <div className="rounded-md border border-border bg-muted/30 p-3">
      <p className="font-mono text-3xs uppercase tracking-wider text-on-surface-variant mb-1">
        {uiText("New link (copy it now)")}
      </p>
      <div className="flex items-center gap-2">
        <Input
          readOnly
          value={lastToken}
          aria-label={uiText("New link (copy it now)")}
          className="flex-1 font-mono text-2xs"
        />
        <Button
          type="button"
          variant="outline"
          size="icon-sm"
          aria-label={uiText("Copy link")}
          onClick={copyLast}
        >
          {copied ? (
            <Check className="h-4 w-4 text-success" aria-hidden />
          ) : (
            <Copy className="h-4 w-4" aria-hidden />
          )}
        </Button>
      </div>
    </div>
  );
}

function linkStatus(link: ShareLinkRead) {
  if (link.revoked_at) return uiText("Revoked");
  if (link.revision_file_ids?.length === 0) return uiText("Unavailable");
  return link.is_active ? uiText("Active") : uiText("Expired");
}

function ActiveLinks({
  list,
  doRevoke,
}: {
  list: ReturnType<typeof useModelShares>["list"];
  doRevoke: (id: number) => Promise<void>;
}) {
  const links = list.data;
  return (
    <div>
      <h4 className="mb-2 text-sm font-semibold text-foreground">{uiText("Active links")}</h4>
      {list.isPending && <Loader2 className="h-4 w-4 animate-spin text-on-surface-variant" />}
      {links?.length === 0 && (
        <p className="text-field text-muted-foreground">{uiText("No share links yet.")}</p>
      )}
      {links && links.length > 0 && (
        <div className="divide-y divide-border border-y border-border">
          {links.map((l) => (
            <div key={l.id} className="flex items-center justify-between gap-4 py-4">
              <div className="min-w-0">
                <p className="text-sm font-medium text-on-surface">
                  {linkStatus(l)}
                  {l.revision_file_ids?.length !== 0 && (
                    <>
                      {l.allow_download ? uiText(" · downloadable") : uiText(" · view-only")}
                      {l.revision_file_ids
                        ? uiText(" · {value1} revs", {
                            value1: String(l.revision_file_ids.length),
                          })
                        : uiText(" · all revs")}
                    </>
                  )}
                </p>
                <p className="mt-1 text-xs text-on-surface-variant">
                  {uiText("expires {value1} · {value2} views", {
                    value1: String(
                      new Date(l.expires_at).toLocaleDateString(currentLocale()) ?? "",
                    ),
                    value2: String(l.access_count ?? ""),
                  })}
                </p>
              </div>
              {!l.revoked_at && (l.is_active || l.revision_file_ids?.length === 0) && (
                <Button
                  type="button"
                  variant="danger"
                  size="sm"
                  className="shrink-0"
                  onClick={() => doRevoke(l.id)}
                >
                  {uiText("Revoke")}
                </Button>
              )}
            </div>
          ))}
        </div>
      )}
      {list.error ? (
        <ErrorState
          layout="inline"
          message={userMessage(list.error)}
          retryLabel={uiText("Retry")}
          retrying={list.isFetching}
          onRetry={list.retry}
        />
      ) : list.hasNextPage ? (
        <Button
          type="button"
          className="mt-3"
          variant="outline"
          disabled={list.isFetching}
          loading={list.isFetchingNextPage}
          onClick={() => void list.fetchNextPage()}
        >
          {uiText("Load more")}
        </Button>
      ) : null}
    </div>
  );
}
