import { useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { SettingsCard, SettingsEmptyRow, SettingsStatus } from "@/components/settings-card";
import { SETTINGS_FIELD } from "@/components/settings-controls";
import { Button } from "@/components/ui/button";
import { ErrorState } from "@/components/ui/error-state";
import { Modal } from "@/components/ui/modal";
import { RadioOption } from "@/components/ui/radio-option";
import { parseApiError } from "@/lib/errors";
import { formatNumber, parseApiInstant } from "@/lib/format";
import { useUiLocale } from "@/lib/i18n";
import { uiText, type MessageKey } from "@/lib/locale";
import { cn } from "@/lib/utils";
import {
  spoolmanConsumptionReceiptOptions,
  useSpoolmanAdministrator,
  useSpoolmanConsumption,
  useSpoolmanReceiptResolution,
} from "@/lib/queries/settings-spoolman";
import { getSessionVersion } from "@/lib/session-transport";
import { spoolmanConsumptionReason } from "@/lib/spoolman-failures";
import type { EditingBase } from "@/types/editing";
import type {
  SpoolmanConsumptionFilter,
  SpoolmanConsumptionReceipt,
  SpoolmanConsumptionResolution,
} from "@/types/spoolman";

const resolutionLabels = {
  already_accounted: "spoolman.review.alreadyAccounted",
  adjusted_externally: "spoolman.review.adjustedExternally",
  no_adjustment_needed: "spoolman.review.noAdjustment",
} satisfies Record<SpoolmanConsumptionResolution, MessageKey>;

const resolutionChoices: readonly SpoolmanConsumptionResolution[] = [
  "already_accounted",
  "adjusted_externally",
  "no_adjustment_needed",
];

const effectInstructions = {
  none: "spoolman.review.held",
  possible: "spoolman.review.possible",
  native_tracking: "spoolman.review.native",
  confirmed: "spoolman.review.confirmed",
} satisfies Record<SpoolmanConsumptionReceipt["effect"], MessageKey>;

const receiptAmounts = {
  measured: "spoolman.review.spool",
  estimated: "spoolman.review.estimatedSpool",
} satisfies Record<SpoolmanConsumptionReceipt["basis"], MessageKey>;

const receiptStateLabels = {
  applied: "spoolman.review.applied",
  needs_review: "spoolman.review.pending",
  reconciled: "spoolman.review.resolved",
} satisfies Record<SpoolmanConsumptionReceipt["state"], MessageKey>;

function isDenied(status: number): boolean {
  return status === 401 || status === 403;
}

function ReceiptFacts({ receipt }: { receipt: SpoolmanConsumptionReceipt }) {
  const locale = useUiLocale();
  const date = parseApiInstant(receipt.finished_at);
  return (
    <div className="min-w-0 space-y-0.5">
      <p className="font-medium">
        {uiText("spoolman.review.print", {
          printer: receipt.printer_name,
          job: formatNumber(receipt.print_job_id, { useGrouping: false }),
        })}
      </p>
      <p className="text-xs text-muted-foreground">
        {uiText(receiptAmounts[receipt.basis], {
          spool: formatNumber(receipt.spool_id, { useGrouping: false }),
          grams: formatNumber(receipt.grams, {
            style: "unit",
            unit: "gram",
            unitDisplay: "short",
            maximumFractionDigits: 2,
          }),
        })}
        {date && (
          <>
            {" · "}
            <time dateTime={receipt.finished_at}>
              {new Intl.DateTimeFormat(locale, { dateStyle: "medium", timeStyle: "short" }).format(
                date,
              )}
            </time>
          </>
        )}
      </p>
      <p className="text-xs text-muted-foreground">{spoolmanConsumptionReason(receipt.reason)}</p>
    </div>
  );
}

function ReceiptReviewDialog({
  receiptId,
  session,
  onClose,
  onDenied,
  onResolved,
  onHistoryChanged,
}: {
  receiptId: number;
  session: number;
  onClose: () => void;
  onDenied: () => void;
  onResolved: (receipt: SpoolmanConsumptionReceipt) => void;
  onHistoryChanged: () => void;
}) {
  const choiceName = useId();
  const query = useQuery(spoolmanConsumptionReceiptOptions(session, receiptId));
  const command = useSpoolmanReceiptResolution(session);
  const [resolution, setResolution] = useState<SpoolmanConsumptionResolution | null>(null);
  const [busy, setBusy] = useState(false);
  const [needsLatest, setNeedsLatest] = useState(false);
  const [notice, setNotice] = useState<"checked" | "failed" | "historyChanged" | null>(null);
  const pendingCommand = useRef(false);
  const attempted = useRef<EditingBase | null>(null);
  const latestNotice = useRef<HTMLParagraphElement>(null);
  const queryStatus = parseApiError(query.error).status;
  const denied = isDenied(queryStatus);
  const receipt = query.isError || notice === "historyChanged" ? undefined : query.data;
  const canSubmit = receipt?.can_reconcile && !needsLatest && !query.isFetching && !busy;

  useEffect(() => {
    if (denied) onDenied();
  }, [denied, onDenied]);

  useEffect(() => {
    if (notice === "checked") latestNotice.current?.focus({ preventScroll: true });
  }, [notice]);

  async function checkLatest() {
    const previous = attempted.current ?? query.data;
    const latest = await query.refetch({ cancelRefetch: false });
    if (session !== getSessionVersion() || latest.isError) return;
    const row = latest.data;
    if (!row) return;
    if (previous && row.edit_epoch !== previous.edit_epoch) {
      // The same numeric ID may refer to a different attempt after restoration.
      // Make the operator reopen it from a freshly read list before editing.
      setResolution(null);
      setNotice("historyChanged");
      onHistoryChanged();
      return;
    }
    if (
      previous &&
      (row.edit_version < previous.edit_version ||
        (attempted.current &&
          row.state === "reconciled" &&
          row.edit_version === previous.edit_version))
    ) {
      setNotice("failed");
      return;
    }
    if (row.state === "reconciled") {
      try {
        await command.publish(row);
        if (session === getSessionVersion()) onResolved(row);
      } catch {
        if (session === getSessionVersion()) setNotice("failed");
      }
      return;
    }
    attempted.current = null;
    setNeedsLatest(false);
    setNotice("checked");
  }

  async function submit() {
    if (!receipt || !resolution || !canSubmit || pendingCommand.current) return;
    pendingCommand.current = true;
    attempted.current = { edit_epoch: receipt.edit_epoch, edit_version: receipt.edit_version };
    setBusy(true);
    setNotice(null);
    try {
      const saved = await command.resolve(receipt, resolution);
      if (session === getSessionVersion()) onResolved(saved);
    } catch (error) {
      if (session !== getSessionVersion()) return;
      const status = parseApiError(error).status;
      if (isDenied(status)) {
        onDenied();
        return;
      }
      if (status === 0 || status >= 500 || [404, 409, 412, 428].includes(status)) {
        setNeedsLatest(true);
      } else {
        setNotice("failed");
      }
    } finally {
      if (session === getSessionVersion()) {
        setBusy(false);
        pendingCommand.current = false;
      }
    }
  }

  if (denied) return null;
  return (
    <Modal
      open
      onClose={onClose}
      dismissible={!busy}
      variant="confirmation"
      title={uiText("spoolman.review.dialog")}
      description={uiText("spoolman.review.localOnly")}
      footer={
        <>
          <Button variant="outline" disabled={busy} onClick={onClose} data-autofocus="">
            {uiText("Cancel")}
          </Button>
          {receipt?.can_reconcile && (
            <Button
              disabled={!resolution || !canSubmit}
              loading={busy}
              onClick={() => void submit()}
            >
              {uiText("spoolman.review.record")}
            </Button>
          )}
        </>
      }
    >
      <div className="space-y-3">
        {query.isPending && <p role="status">{uiText("Loading…")}</p>}
        {query.isError && (
          <ErrorState
            message={uiText("spoolman.review.detailError")}
            retryLabel={uiText("Retry")}
            retrying={query.isFetching}
            onRetry={() => void checkLatest()}
          />
        )}
        {receipt && (
          <>
            <ReceiptFacts receipt={receipt} />
            {receipt.resolution ? (
              <p>{uiText(resolutionLabels[receipt.resolution])}</p>
            ) : (
              <>
                <p className="text-sm">{uiText(effectInstructions[receipt.effect])}</p>
                {!receipt.target_matches_current && (
                  <p className="text-sm">{uiText("spoolman.review.originalTarget")}</p>
                )}
              </>
            )}
            {needsLatest || (!receipt.can_reconcile && receipt.state === "needs_review") ? (
              <div className="space-y-2">
                <p role="status" className="text-sm text-muted-foreground">
                  {uiText(
                    needsLatest ? "spoolman.review.checkBeforeRetry" : "spoolman.review.inFlight",
                  )}
                </p>
                <Button
                  variant="outline"
                  size="sm"
                  loading={query.isFetching}
                  onClick={() => void checkLatest()}
                >
                  {uiText("spoolman.review.checkLatest")}
                </Button>
              </div>
            ) : null}
            {receipt.can_reconcile && (
              <fieldset disabled={!canSubmit} className="space-y-0.5">
                <legend className="mb-1 text-sm font-medium">
                  {uiText("spoolman.review.choice")}
                </legend>
                {resolutionChoices.map((choice) => (
                  <RadioOption
                    key={choice}
                    name={choiceName}
                    checked={resolution === choice}
                    onChange={() => setResolution(choice)}
                  >
                    {uiText(resolutionLabels[choice])}
                  </RadioOption>
                ))}
              </fieldset>
            )}
          </>
        )}
        {notice === "checked" && (
          <p
            ref={latestNotice}
            tabIndex={-1}
            role="status"
            className="text-sm text-muted-foreground"
          >
            {uiText("spoolman.review.latestLoaded")}
          </p>
        )}
        {notice === "historyChanged" && (
          <p role="alert" className="text-sm text-destructive">
            {uiText("spoolman.review.historyChanged")}
          </p>
        )}
        {notice === "failed" && (
          <p role="alert" className="text-sm text-destructive">
            {uiText("spoolman.review.saveError")}
          </p>
        )}
      </div>
    </Modal>
  );
}

function ReceiptList({
  receipts,
  onReview,
}: {
  receipts: readonly SpoolmanConsumptionReceipt[];
  onReview: (id: number) => void;
}) {
  const viewport = useRef<HTMLDivElement>(null);
  const list = useRef<HTMLUListElement>(null);
  const [overflows, setOverflows] = useState(false);

  useLayoutEffect(() => {
    const element = viewport.current;
    const items = list.current;
    if (!element || !items) return;
    const measure = () => setOverflows(element.scrollHeight > element.clientHeight);
    measure();
    if (!("ResizeObserver" in window)) return;
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    observer.observe(items);
    return () => observer.disconnect();
  }, []);

  return (
    <div
      ref={viewport}
      role={overflows ? "region" : undefined}
      aria-label={overflows ? uiText("spoolman.review.list") : undefined}
      tabIndex={overflows ? 0 : undefined}
      className="-mx-1 max-h-80 overflow-y-auto p-1 focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-ring"
    >
      <ul ref={list}>
        {receipts.map((receipt) => (
          <li key={receipt.id} className="settings-list-row">
            <ReceiptFacts receipt={receipt} />
            <div>
              <SettingsStatus tone={receipt.state === "needs_review" ? "warning" : undefined}>
                {uiText(
                  receipt.resolution
                    ? resolutionLabels[receipt.resolution]
                    : receiptStateLabels[receipt.state],
                )}
              </SettingsStatus>
              {receipt.state === "needs_review" && (
                <Button
                  size="sm"
                  variant="outline"
                  aria-label={uiText("spoolman.review.reviewPrint", {
                    job: formatNumber(receipt.print_job_id, { useGrouping: false }),
                  })}
                  onClick={() => onReview(receipt.id)}
                >
                  {uiText("spoolman.review.review")}
                </Button>
              )}
            </div>
          </li>
        ))}
      </ul>
    </div>
  );
}

function ConsumptionReview({ session }: { session: number }) {
  const [filter, setFilter] = useState<SpoolmanConsumptionFilter>("needs_review");
  const [selected, setSelected] = useState<number | null>(null);
  const [settled, setSettled] = useState<SpoolmanConsumptionReceipt | null>(null);
  const [refused, setRefused] = useState(false);
  const focusStatus = useRef<HTMLParagraphElement>(null);
  const query = useSpoolmanConsumption(session, filter);
  const denied = refused || isDenied(parseApiError(query.error).status);
  const receipts = denied ? undefined : query.data?.pages.flatMap((page) => page.items);
  const resolution = settled?.resolution;

  useEffect(() => {
    if (settled && !denied) focusStatus.current?.focus({ preventScroll: true });
  }, [denied, settled]);

  return (
    <SettingsCard
      title={uiText("spoolman.review.title")}
      description={uiText("spoolman.review.path", { tab: uiText("Materials & maintenance") })}
      action={
        !denied && (
          <>
            <select
              aria-label={uiText("spoolman.review.filter")}
              className={cn(SETTINGS_FIELD, "w-auto")}
              value={filter}
              onChange={(event) => setFilter(event.target.value === "all" ? "all" : "needs_review")}
            >
              <option value="needs_review">{uiText("spoolman.review.pending")}</option>
              <option value="all">{uiText("spoolman.review.all")}</option>
            </select>
            <Button
              type="button"
              size="sm"
              variant="outline"
              aria-label={uiText("spoolman.review.refresh")}
              aria-disabled={query.isFetching}
              className="aria-disabled:cursor-disabled aria-disabled:opacity-65"
              onClick={() => {
                if (!query.isFetching) void query.refetch({ cancelRefetch: false });
              }}
            >
              {uiText("Refresh")}
            </Button>
          </>
        )
      }
    >
      <div className="space-y-2" aria-busy={query.isFetching}>
        {!denied && resolution && (
          <p ref={focusStatus} tabIndex={-1} role="status" className="py-2 text-sm text-foreground">
            {uiText("spoolman.review.saved", { resolution: uiText(resolutionLabels[resolution]) })}
          </p>
        )}
        {query.isPending && !denied && (
          <p role="status" className="py-3 text-sm text-muted-foreground">
            {uiText("Loading…")}
          </p>
        )}
        {(query.isError || denied) && (
          <ErrorState
            className="my-2"
            message={uiText(denied ? "spoolman.review.denied" : "spoolman.review.listError")}
            onRetry={
              denied
                ? undefined
                : () => {
                    if (query.isFetchNextPageError)
                      void query.fetchNextPage({ cancelRefetch: false });
                    else void query.refetch({ cancelRefetch: false });
                  }
            }
            retryLabel={uiText("Retry")}
            retrying={query.isFetching}
          />
        )}
        {receipts?.length === 0 && !query.isError && (
          <SettingsEmptyRow>
            {uiText(filter === "all" ? "spoolman.review.empty" : "spoolman.review.emptyPending")}
          </SettingsEmptyRow>
        )}
        {!!receipts?.length && <ReceiptList receipts={receipts} onReview={setSelected} />}
        {!denied && query.hasNextPage && !query.isFetchNextPageError && (
          <Button
            variant="outline"
            size="sm"
            className="mb-2"
            aria-disabled={query.isFetching}
            loading={query.isFetchingNextPage}
            onClick={() => {
              if (!query.isFetching) void query.fetchNextPage({ cancelRefetch: false });
            }}
          >
            {uiText("spoolman.review.more")}
          </Button>
        )}
        {selected !== null && !denied && (
          <ReceiptReviewDialog
            receiptId={selected}
            session={session}
            onClose={() => setSelected(null)}
            onDenied={() => {
              setRefused(true);
              setSelected(null);
              setSettled(null);
            }}
            onResolved={(receipt) => {
              setSettled(receipt);
              setSelected(null);
            }}
            onHistoryChanged={() => void query.refetch()}
          />
        )}
      </div>
    </SettingsCard>
  );
}

export function SpoolmanConsumptionReview() {
  const session = useSpoolmanAdministrator();
  return session === null ? null : <ConsumptionReview key={session} session={session} />;
}
