"use client";

import { SettingsSwitch } from "@/components/settings-card";
import { ConfirmModal } from "@/components/ui/confirm-modal";
import { SETTINGS_FIELD } from "@/components/settings-controls";
import { uiText } from "@/lib/locale";
import { useUiLocale } from "@/lib/i18n";

import { useEffect, useId, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { CheckCircle2, Plug, Save, RefreshCw } from "lucide-react";

import { useSpoolmanCommands } from "@/lib/queries/settings-spoolman";
import { captureEditingBase } from "@/lib/api/editing";
import { onAuthChange } from "@/lib/auth-store";
import type { EditingBase } from "@/types/editing";
import { useSpoolmanStatus, useSpools } from "@/lib/queries";
import { getSessionVersion } from "@/lib/session-transport";
import { formatGrams } from "@/lib/format";
import { parseApiError, userMessage } from "@/lib/errors";
import { spoolmanErrorMessage, spoolmanFailureMessage } from "@/lib/spoolman-failures";
import { ErrorState } from "@/components/ui/error-state";
import type { SpoolmanStatus } from "@/types";
import { Localized } from "@/components/ui/localized";
import { Button } from "@/components/ui/button";

const INPUT_CLASS = SETTINGS_FIELD;

const SECRET_MASK = "********";

function isHttpUrl(value: string): boolean {
  return URL.canParse(value) && /^https?:$/.test(new URL(value).protocol);
}

export function SpoolmanConnectCard({
  canEdit,
  actionHost,
}: {
  canEdit: boolean;
  actionHost?: HTMLElement | null;
}) {
  useUiLocale();
  const formId = useId();
  const commands = useSpoolmanCommands(canEdit);
  const query = useSpoolmanStatus({ enabled: canEdit });
  const denied = [401, 403].includes(parseApiError(query.error).status);
  const status = denied ? undefined : query.data;
  const isLoading = query.isLoading;
  const enabled = !!status?.enabled;
  const spoolsQuery = useSpools({ enabled: enabled && canEdit });
  const inventoryDenied = [401, 403].includes(parseApiError(spoolsQuery.error).status);
  const spools = inventoryDenied ? undefined : spoolsQuery.data;

  const [baseUrl, setBaseUrl] = useState("");
  const [apiKey, setApiKey] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const [draftBase, setDraftBase] = useState<EditingBase | null>(null);
  const [hydratedFrom, setHydratedFrom] = useState<SpoolmanStatus | undefined>(undefined);
  const [review, setReview] = useState<
    { phase: "idle" } | { phase: "required" } | { phase: "ready"; snapshot: SpoolmanStatus }
  >({ phase: "idle" });
  const [failedToggle, setFailedToggle] = useState<Parameters<typeof commands.save>[0] | null>(
    null,
  );
  const [writeConsent, setWriteConsent] = useState<{
    base: EditingBase;
    savedUrl: string;
    revised?: SpoolmanStatus;
  } | null>(null);
  const live = useRef(true);
  const connectionForm = useRef<HTMLFormElement>(null);
  useEffect(() => {
    live.current = true;
    const retire = () => {
      setBaseUrl("");
      setApiKey("");
      setDraftBase(null);
      setHydratedFrom(undefined);
      setReview({ phase: "idle" });
      setFailedToggle(null);
      setWriteConsent(null);
      setError("");
      setNotice("");
      setBusy(false);
    };
    const release = onAuthChange(retire);
    if (!canEdit || denied) retire();
    return () => {
      live.current = false;
      release();
    };
  }, [canEdit, denied]);
  if (status && status !== hydratedFrom) {
    setHydratedFrom(status);
    if (!draftBase) {
      setBaseUrl(status.base_url ?? "");
      setApiKey(status.has_api_key ? SECRET_MASK : "");
    }
  }
  const urlInvalid = baseUrl.trim() !== "" && !isHttpUrl(baseUrl.trim());
  const connected = !!status?.connected;
  const historyChanged =
    review.phase === "ready" && review.snapshot.edit_epoch !== (draftBase ?? status)?.edit_epoch;

  const beginDraft = () => {
    if (status && !draftBase) setDraftBase(captureEditingBase(status));
  };
  const current = (session: number) => live.current && session === getSessionVersion();
  async function mutate(
    body: Parameters<typeof commands.save>[0],
    ok?: string,
    revised?: SpoolmanStatus,
    consentBase?: EditingBase,
  ) {
    if (
      !canEdit ||
      !status ||
      busy ||
      (review.phase !== "idle" && !revised) ||
      (revised && historyChanged)
    )
      return;
    const session = getSessionVersion();
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const base = revised ?? consentBase ?? draftBase ?? status;
      const updated = await commands.save(body, base, session);
      if (!current(session)) return;
      if (ok) {
        setDraftBase(null);
        setBaseUrl(updated.base_url ?? "");
        setApiKey(updated.has_api_key ? SECRET_MASK : "");
        setNotice(ok);
      }
      if (consentBase) {
        // This receipt only changed the opt-in. A draft based on that exact
        // snapshot can keep its unsaved fields against the acknowledged version.
        setDraftBase((previous) =>
          previous?.edit_epoch === consentBase.edit_epoch &&
          previous.edit_version === consentBase.edit_version
            ? captureEditingBase(updated)
            : previous,
        );
      }
      setReview({ phase: "idle" });
    } catch (e) {
      if (!current(session)) return;
      setError(userMessage(e));
      const code = parseApiError(e).status;
      if ([412, 428].includes(code) || code === 0 || code >= 500) {
        setDraftBase((base) => base ?? consentBase ?? captureEditingBase(status));
        setFailedToggle(ok ? null : body);
        setReview({ phase: "required" });
      }
    } finally {
      if (current(session)) setBusy(false);
    }
  }
  const saveConnection = (revised?: SpoolmanStatus) => {
    if (!baseUrl.trim() || !isHttpUrl(baseUrl.trim())) return;
    return mutate(
      { base_url: baseUrl.trim(), api_key: apiKey === SECRET_MASK ? undefined : apiKey },
      uiText("Saved."),
      revised,
    );
  };
  const toggleEnabled = (next: boolean) => mutate({ enabled: next });
  function toggleWrite(next: boolean) {
    if (!next) return void mutate({ write_enabled: false });
    if (status?.base_url)
      setWriteConsent({ base: captureEditingBase(status), savedUrl: status.base_url });
  }
  async function confirmWriteBack() {
    if (!writeConsent) return;
    const session = getSessionVersion();
    await mutate({ write_enabled: true }, undefined, writeConsent.revised, writeConsent.base);
    if (current(session)) setWriteConsent(null);
  }
  async function reviewLatest() {
    const session = getSessionVersion();
    setBusy(true);
    setError("");
    try {
      const snapshot = await commands.review(session);
      if (current(session)) setReview({ phase: "ready", snapshot });
    } catch (e) {
      if (current(session)) setError(userMessage(e));
    } finally {
      if (current(session)) setBusy(false);
    }
  }
  function retryDraft(snapshot: SpoolmanStatus) {
    if (!failedToggle) return void saveConnection(snapshot);
    if (!failedToggle.write_enabled) return void mutate(failedToggle, undefined, snapshot);
    if (snapshot.base_url)
      setWriteConsent({
        base: captureEditingBase(snapshot),
        savedUrl: snapshot.base_url,
        revised: snapshot,
      });
  }
  async function adoptLatest() {
    const session = getSessionVersion();
    setBusy(true);
    setError("");
    try {
      const snapshot = await commands.adopt(session);
      if (!current(session)) return;
      setBaseUrl(snapshot.base_url ?? "");
      setApiKey(snapshot.has_api_key ? SECRET_MASK : "");
      setDraftBase(null);
      setHydratedFrom(snapshot);
      setReview({ phase: "idle" });
      setFailedToggle(null);
    } catch (error) {
      if (current(session)) setError(userMessage(error));
    } finally {
      if (current(session)) setBusy(false);
    }
  }
  async function runTest() {
    if (!canEdit || !status || busy) return;
    const session = getSessionVersion();
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const res = await commands.test(
        { base_url: baseUrl.trim(), api_key: apiKey === SECRET_MASK ? undefined : apiKey },
        session,
      );
      if (!current(session)) return;
      if (res.connected)
        setNotice(
          uiText("Connected{value1}.", {
            value1: String(res.version ? ` — Spoolman v${res.version}` : ""),
          }),
        );
      else
        setError(
          res.error
            ? spoolmanFailureMessage(res.error, res.http_status)
            : uiText("Spoolman did not respond."),
        );
    } catch (e) {
      if (current(session)) setError(userMessage(e));
    } finally {
      if (current(session)) setBusy(false);
    }
  }

  const actions =
    canEdit && status ? (
      <>
        <Button
          type="button"
          variant="outline"
          size="sm"
          onClick={runTest}
          disabled={busy || !baseUrl.trim() || review.phase !== "idle"}
        >
          <Plug className="h-4 w-4" aria-hidden />
          {uiText("Test connection")}
        </Button>
        <Button
          type="submit"
          form={formId + "-connection"}
          size="sm"
          loading={busy}
          disabled={busy || !baseUrl.trim() || review.phase !== "idle"}
        >
          {!busy && <Save className="h-4 w-4" aria-hidden />}
          {uiText("Save")}
        </Button>
      </>
    ) : null;

  return (
    <Localized>
      <div className="overflow-hidden rounded-lg border border-border bg-card">
        {actionHost && actions ? createPortal(actions, actionHost) : null}
        <div className="space-y-1 p-4 sm:p-5">
          {!canEdit ? (
            <p className="text-xs text-muted-foreground italic">
              {uiText("Only an administrator can configure Spoolman.")}
            </p>
          ) : isLoading ? (
            <p className="text-sm text-muted-foreground">{uiText("Loading…")}</p>
          ) : !status ? (
            <div role="alert">
              <p>{userMessage(query.error)}</p>
              <button type="button" onClick={() => void query.refetch()}>
                <RefreshCw className="h-4 w-4" aria-hidden />
                {uiText("Retry")}
              </button>
            </div>
          ) : (
            <>
              {review.phase !== "idle" && (
                <div role="alert" className="space-y-2">
                  <p>{uiText("library.editConflict")}</p>
                  <button type="button" disabled={busy} onClick={() => void reviewLatest()}>
                    {uiText("library.reviewLatest")}
                  </button>
                  {review.phase === "ready" && (
                    <>
                      <p>{uiText("library.latestVersion")}</p>
                      {historyChanged && (
                        <p>
                          {uiText(
                            "The database history changed. Use current values before trying again.",
                          )}
                        </p>
                      )}

                      <p>{review.snapshot.base_url}</p>
                      <dl>
                        <dt>{uiText("Enable Spoolman integration")}</dt>
                        <dd>{uiText(review.snapshot.enabled ? "Enabled" : "Disabled")}</dd>
                        <dt>{uiText("Write consumption back to Spoolman")}</dt>
                        <dd>{uiText(review.snapshot.write_enabled ? "Enabled" : "Disabled")}</dd>
                      </dl>
                      <button
                        type="button"
                        disabled={
                          busy ||
                          historyChanged ||
                          (!!failedToggle?.write_enabled && !review.snapshot.base_url)
                        }
                        onClick={() => retryDraft(review.snapshot)}
                      >
                        {uiText("library.retryDraft")}
                      </button>
                      <button type="button" disabled={busy} onClick={() => void adoptLatest()}>
                        {uiText("library.useLatest")}
                      </button>
                    </>
                  )}
                </div>
              )}
              {/* Master switch */}
              <div className="settings-preference-row">
                <span className="font-medium text-foreground">
                  {uiText("Enable Spoolman integration")}
                </span>
                <span>
                  <SettingsSwitch
                    checked={enabled}
                    disabled={busy || review.phase !== "idle"}
                    onChange={toggleEnabled}
                    label={uiText("Enable Spoolman integration")}
                  />
                  {enabled && (
                    <span className="mt-1 block text-xs text-muted-foreground">
                      {uiText(connected ? "Connected" : "Not connected")}
                      {!connected && status.error
                        ? ` · ${spoolmanFailureMessage(status.error, status.http_status)}`
                        : null}
                    </span>
                  )}
                </span>
              </div>

              {/* Connection */}
              <form
                ref={connectionForm}
                id={formId + "-connection"}
                onSubmit={(e) => {
                  e.preventDefault();
                  saveConnection();
                }}
              >
                <div className="settings-preference-row">
                  <label className="text-sm font-medium" htmlFor={formId + "-base-url"}>
                    {uiText("Base URL")}
                  </label>
                  <input
                    id={formId + "-base-url"}
                    type="url"
                    value={baseUrl}
                    disabled={busy}
                    onChange={(e) => {
                      beginDraft();
                      setBaseUrl(e.target.value);
                    }}
                    placeholder="http://spoolman.local:7912"
                    aria-invalid={urlInvalid || undefined}
                    aria-describedby={urlInvalid ? formId + "-base-url-error" : undefined}
                    className={INPUT_CLASS}
                  />
                  {baseUrl.trim() === "" && (
                    <p className="text-xs text-muted-foreground">
                      {uiText("Enter the Spoolman URL to test or save the connection.")}
                    </p>
                  )}
                  {urlInvalid && (
                    <p
                      id={formId + "-base-url-error"}
                      role="alert"
                      className="text-xs text-destructive"
                    >
                      {uiText("Enter a full URL such as http://spoolman.local:7912.")}
                    </p>
                  )}
                </div>
                <div className="settings-preference-row">
                  <label className="text-sm font-medium" htmlFor={formId + "-api-key"}>
                    {uiText("API key ")}
                    <span className="settings-row-hint">{uiText("(optional)")}</span>
                  </label>
                  <input
                    id={formId + "-api-key"}
                    type="password"
                    autoComplete="off"
                    value={apiKey}
                    disabled={busy}
                    onChange={(e) => {
                      beginDraft();
                      setApiKey(e.target.value);
                    }}
                    placeholder={uiText("Only if Spoolman sits behind an authenticating proxy")}
                    className={INPUT_CLASS}
                  />
                </div>
                {!actionHost && (
                  <div className="flex flex-wrap justify-end gap-2 pt-3">{actions}</div>
                )}
              </form>

              {/* Write-back is an explicit opt-in for the saved connection. */}
              {enabled && (
                <div className="space-y-2">
                  <div className="settings-preference-row">
                    <span className="text-sm text-foreground">
                      {uiText("Write consumption back to Spoolman")}
                      <span
                        id={formId + "-write-back-help"}
                        className="block text-2xs text-muted-foreground"
                      >
                        {uiText("spoolman.write.help")}
                        {!status.base_url && ` ${uiText("spoolman.write.requiresSaved")}`}
                      </span>
                    </span>
                    <SettingsSwitch
                      checked={!!status?.write_enabled}
                      disabled={
                        busy ||
                        review.phase !== "idle" ||
                        (!status.write_enabled && !status.base_url)
                      }
                      onChange={toggleWrite}
                      label={uiText("Write consumption back to Spoolman")}
                      descriptionId={formId + "-write-back-help"}
                    />
                  </div>
                </div>
              )}
              <ConfirmModal
                open={writeConsent !== null}
                onClose={() => setWriteConsent(null)}
                onConfirm={() => void confirmWriteBack()}
                title={uiText("spoolman.write.confirmTitle")}
                description={uiText("spoolman.write.confirmDescription")}
                confirmLabel={uiText("spoolman.write.confirmAction")}
                busy={busy}
                variant="default"
              >
                {writeConsent && (
                  <div className="space-y-2 text-sm">
                    <p className="wrap-anywhere">
                      {uiText("spoolman.write.savedTarget", { target: writeConsent.savedUrl })}
                    </p>
                    {draftBase && (
                      <p className="text-muted-foreground">{uiText("spoolman.write.unsaved")}</p>
                    )}
                  </div>
                )}
              </ConfirmModal>

              {/* Inventory */}
              {enabled && connected && spoolsQuery.isError && (
                <div className="pt-3 border-t border-border">
                  <ErrorState
                    title={uiText("Couldn't load the Spoolman inventory.")}
                    message={spoolmanErrorMessage(spoolsQuery.error)}
                    retryLabel={uiText("Retry")}
                    onRetry={() => void spoolsQuery.refetch()}
                    retrying={spoolsQuery.isFetching}
                  />
                </div>
              )}
              {enabled && connected && spools && spools.length > 0 && (
                <div className="pt-1 border-t border-border">
                  <h4
                    id={formId + "-inventory"}
                    className="pb-2 pt-3 text-field font-medium text-foreground"
                  >
                    {uiText("Inventory")}
                  </h4>
                  <ul
                    aria-labelledby={formId + "-inventory"}
                    tabIndex={spools.length > 6 ? 0 : undefined}
                    className="max-h-48 space-y-1 overflow-y-auto pe-1 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
                  >
                    {spools.map((s) => (
                      <li
                        key={s.id}
                        className="flex items-center justify-between gap-3 text-sm py-1"
                      >
                        <span className="flex items-center gap-2 min-w-0">
                          <span
                            className="h-2.5 w-2.5 rounded-full flex-shrink-0 border border-border"
                            style={{
                              backgroundColor: s.color_hex
                                ? `#${s.color_hex.replace(/^#/, "")}`
                                : "transparent",
                            }}
                          />
                          <span className="truncate text-foreground">
                            {s.filament_name ||
                              s.name ||
                              uiText("Spool {value1}", { value1: String(s.id) })}
                            {s.vendor_name ? (
                              <span className="text-muted-foreground"> · {s.vendor_name}</span>
                            ) : null}
                          </span>
                        </span>
                        <span className="font-mono text-xs text-muted-foreground flex-shrink-0">
                          {uiText("{value1} left", {
                            value1: String(formatGrams(s.remaining_weight) ?? ""),
                          })}
                        </span>
                      </li>
                    ))}
                  </ul>
                </div>
              )}

              {error && <p className="text-xs text-destructive">{error}</p>}
              {notice && !error && (
                <p className="flex items-center gap-1.5 text-xs text-foreground">
                  <CheckCircle2 className="h-3.5 w-3.5" />
                  {notice}
                </p>
              )}
            </>
          )}
        </div>
      </div>
    </Localized>
  );
}
