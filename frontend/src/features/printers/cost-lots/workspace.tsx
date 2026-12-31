import { useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, RefreshCw } from "lucide-react";
import { useEffect, useEffectEvent, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Chip } from "@/components/ui/chip";
import { ConfirmModal } from "@/components/ui/confirm-modal";
import {
  previewCostLot,
  writeCostLot,
  type CostLot,
  type CostLotCommand,
  type CostLotIntent,
  type CostLotPreview,
} from "@/lib/api/cost-lots";
import { ApiError } from "@/lib/errors";
import { requestKey } from "@/lib/request-key";
import { DraftEditor, DraftFacts, type DraftExit } from "./draft-editor";
import { date, printNames, quantity, reason } from "./format";
import { Facts, Loading, ReadFailure, RefreshButton } from "./presentation";
import { accessDenied, lotKeys, useCostLot, useLotBuild, type LotAccess } from "./queries";
import { LotReview, OutputForm, type OutputInputs } from "./review";
import { lotText, type LotMessage } from "./text";

type Confirmation = Extract<CostLotIntent, { kind: "archive" | "close" }> | { kind: "discard" };

export function LotWorkspace({
  id,
  access,
  onBack,
  onCreated,
}: {
  id: number | null;
  access: LotAccess;
  onBack: () => void;
  onCreated: (id: number) => void;
}) {
  const client = useQueryClient();
  const detail = useCostLot(access, id);
  const lot = detail.data ?? undefined;
  const build = useLotBuild(access, lot?.build_id ?? null);
  const names = new Map(
    lot?.attempt_labels.map((label) => [label.attempt_id, printNames(label)]) ?? [],
  );
  const [editing, setEditing] = useState(id === null);
  const [confirmation, setConfirmation] = useState<Confirmation | null>(null);
  const [preview, setPreview] = useState<CostLotPreview | null>(null);
  const [inputs, setInputs] = useState<OutputInputs | null>(null);
  const [consent, setConsent] = useState(false);
  const [feedback, setFeedback] = useState<LotMessage | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  const [uncertain, setUncertain] = useState<{
    command: CostLotCommand;
    exit?: DraftExit;
  } | null>(null);
  const [pending, setPending] = useState<"preview" | "write" | null>(null);
  const request = useRef<AbortController | null>(null);

  useEffect(
    () => () => {
      request.current?.abort();
      request.current = null;
    },
    [],
  );

  const busy = pending !== null || uncertain !== null;
  const latest = lot && !detail.error;
  const review =
    latest && lot.state === "draft" && preview?.version === lot.version ? preview : null;
  const values = inputs ?? {
    produced:
      review?.produced_units?.toString() ?? lot?.confirmation?.produced_units.toString() ?? "",
    accepted:
      review?.accepted_units?.toString() ?? lot?.confirmation?.accepted_units.toString() ?? "",
  };
  const alteredOutput = Boolean(
    review?.output_confirmed &&
    inputs &&
    (!/^\d+$/.test(inputs.produced) ||
      !/^\d+$/.test(inputs.accepted) ||
      Number(inputs.produced) !== review.produced_units ||
      Number(inputs.accepted) !== review.accepted_units),
  );

  function clearReview() {
    setPreview(null);
    setConsent(false);
  }

  function begin(operation: "preview" | "write") {
    if (request.current || !access.active()) return null;
    const controller = new AbortController();
    request.current = controller;
    setPending(operation);
    setFailure(null);
    if (operation === "write") setFeedback(null);
    return controller;
  }

  function current(controller: AbortController) {
    return !controller.signal.aborted && access.active();
  }

  function finish() {
    request.current = null;
    setPending(null);
  }

  // A preview reads a snapshot. Start it on entry or return from editing only.
  // A version conflict or failed preview needs explicit review, never a retry loop.
  const enterDraft = useEffectEvent(() => {
    if (lot && !detail.error) void loadPreview(lot);
  });
  const reviewingDraft = !editing && lot?.state === "draft" && lot.attempt_ids.length > 0;
  useEffect(() => {
    if (reviewingDraft) enterDraft();
  }, [reviewingDraft]);

  async function loadPreview(base: CostLot) {
    const controller = begin("preview");
    if (!controller) return;
    clearReview();
    try {
      const result = await previewCostLot(base.id, controller.signal);
      if (!current(controller)) return;
      if (result.version === base.version) setPreview(result);
      else {
        setFailure("cost_lot_preview_changed");
        void detail.refetch();
      }
    } catch (error) {
      if (!current(controller)) return;
      if (error instanceof ApiError && accessDenied(error)) access.onDenied();
      else {
        setFailure(
          error instanceof ApiError && error.status < 500 && error.status !== 422
            ? error.code
            : "preview_failed",
        );
        if (error instanceof ApiError && error.status === 409) void detail.refetch();
      }
    } finally {
      if (current(controller)) finish();
    }
  }

  function saved(value: CostLot, command: CostLotCommand, exit?: DraftExit) {
    exit?.release();
    setUncertain(null);
    clearReview();
    setInputs(null);
    setEditing(false);
    void client.invalidateQueries({ queryKey: lotKeys.list(access.scope) });
    void client.invalidateQueries({ queryKey: lotKeys.candidates(access.scope) });
    if (command.kind === "create") {
      onCreated(value.id);
      return exit?.leave();
    }
    const key = lotKeys.detail(access.scope, value.id);
    client.setQueryData<CostLot>(key, (previous) =>
      previous && previous.version > value.version ? previous : value,
    );
    void client.invalidateQueries({ queryKey: key });
    if (command.kind === "edit" || command.kind === "confirm-output") {
      if (command.kind === "confirm-output") void loadPreview(value);
      setFeedback(command.kind === "edit" ? "saved" : "outputSaved");
    }
    exit?.leave();
  }

  async function send(command: CostLotCommand, exit?: DraftExit) {
    const controller = begin("write");
    if (!controller) return;
    let value: CostLot;
    try {
      value = await writeCostLot(command, controller.signal);
    } catch (error) {
      if (!current(controller)) return;
      exit?.stay();
      if (error instanceof ApiError && accessDenied(error)) {
        exit?.release();
        access.onDenied();
      } else if (!(error instanceof ApiError) || error.status >= 500 || error.status === 408) {
        setUncertain({ command, exit });
      } else {
        setUncertain(null);
        setFailure(error.code);
        if (error.status === 409) {
          clearReview();
          if (id !== null) void detail.refetch();
        }
        if (
          error.code === "cost_lot_attempt_assigned" ||
          error.code === "cost_lot_attempt_not_found"
        ) {
          void client.invalidateQueries({ queryKey: lotKeys.candidates(access.scope) });
        }
      }
      return;
    } finally {
      if (current(controller)) finish();
    }
    if (current(controller)) saved(value, command, exit);
  }

  function submit(intent: CostLotIntent, exit?: DraftExit) {
    if (!busy) void send({ ...intent, key: requestKey() }, exit);
  }

  function cancel(dirty: boolean) {
    if (dirty) setConfirmation({ kind: "discard" });
    else discard();
  }

  function discard() {
    if (id === null) onBack();
    else {
      setEditing(false);
      setFailure(null);
    }
  }

  const modalAction = confirmation?.kind;
  const closingLoss = modalAction === "close" && review?.loss === true;
  const editorConflict = editing && failure === "cost_lot_version_conflict";
  const canClose =
    review?.total != null &&
    review.output_confirmed &&
    !alteredOutput &&
    (!review.estimated || consent);

  return (
    <div className="grid gap-4">
      {!editing && (
        <div className="flex flex-wrap items-center gap-4">
          <Button
            className="shrink-0"
            size="sm"
            variant="ghost"
            disabled={busy && pending !== "preview"}
            onClick={onBack}
          >
            <ArrowLeft className="size-4" aria-hidden />
            {lotText("back")}
          </Button>
          <div className="grid min-w-0 flex-1 gap-0.5 border-l pl-4">
            <div className="flex flex-wrap items-center gap-2">
              <h3 className="text-lg font-semibold wrap-anywhere">
                {lot?.reference ?? lotText("title")}
              </h3>
              {lot && (
                <Chip tone={lot.state === "closed" ? "success" : "neutral"}>
                  {lotText(lot.state)}
                </Chip>
              )}
            </div>
            {lot && (
              <p className="text-sm text-muted-foreground">
                {lot.closed_at
                  ? lotText("receiptDate", { date: date(lot.closed_at) })
                  : lotText("createdDate", { date: date(lot.created_at) })}{" "}
                · {lot.currency}
              </p>
            )}
          </div>
          {latest && lot.state === "draft" && (
            <div className="flex flex-wrap gap-2">
              {reviewingDraft && (
                <Button
                  size="sm"
                  variant="outline"
                  loading={pending === "preview"}
                  disabled={busy || detail.isFetching}
                  onClick={() => void loadPreview(lot)}
                >
                  <RefreshCw className="size-4" aria-hidden />
                  {lotText(review ? "refreshPreview" : "preview")}
                </Button>
              )}
              <Button
                size="sm"
                variant={reviewingDraft ? "outline" : "default"}
                disabled={busy}
                onClick={() => {
                  clearReview();
                  setInputs(null);
                  setFailure(null);
                  setFeedback(null);
                  setEditing(true);
                }}
              >
                {lotText("edit")}
              </Button>
              <Button
                size="sm"
                variant="danger"
                disabled={busy || detail.isFetching}
                onClick={() =>
                  setConfirmation({ kind: "archive", id: lot.id, body: { version: lot.version } })
                }
              >
                {lotText("archive")}
              </Button>
            </div>
          )}
        </div>
      )}
      {detail.isPending && id !== null && <Loading />}
      {detail.error && (
        <ReadFailure
          message="lotFailed"
          retry={() => void detail.refetch()}
          busy={detail.isFetching}
        />
      )}
      {pending === "write" && (
        <p role="status" className="text-sm">
          {lotText("sending")}
        </p>
      )}
      {feedback && (
        <p role="status" className="text-sm">
          {lotText(feedback)}
        </p>
      )}
      {failure && (
        <p role="alert" className="text-sm text-destructive">
          {editorConflict
            ? lotText("staleDraft")
            : reason(failure, failure === "preview_failed" ? "previewFailed" : "writeFailed")}
        </p>
      )}
      {uncertain && (
        <div className="flex flex-wrap items-center gap-2 rounded-md border border-border p-3">
          <p role="alert" className="text-sm">
            {lotText("unknownWrite")}
          </p>
          <RefreshButton
            disabled={pending !== null}
            onClick={() => void send(uncertain.command, uncertain.exit)}
          >
            {lotText("retryWrite")}
          </RefreshButton>
        </div>
      )}
      {editing && (
        <DraftEditor
          access={access}
          lot={lot}
          busy={busy}
          saveUnavailable={id !== null && (!latest || detail.isFetching)}
          onSave={submit}
          onCancel={cancel}
          onReload={() => void detail.refetch()}
          reloading={detail.isFetching}
        />
      )}
      {!editing && latest && (
        <>
          {lot.receipt && (
            <LotReview review={lot.receipt} names={names} available={lot.available_units} />
          )}
          {lot.state === "archived" && (
            <>
              <DraftFacts lot={lot} buildName={build.data?.name} />
              {lot.confirmation && (
                <>
                  <p className="text-sm text-muted-foreground">
                    {lotText("confirmedDate", { date: date(lot.confirmation.confirmed_at) })}
                  </p>
                  <Facts
                    fields={[
                      [lotText("produced"), quantity(lot.confirmation.produced_units)],
                      [lotText("accepted"), quantity(lot.confirmation.accepted_units)],
                      [lotText("rejected"), quantity(lot.confirmation.rejected_units)],
                    ]}
                  />
                </>
              )}
            </>
          )}
          {lot.state === "draft" && (
            <>
              {pending === "preview" ? (
                <Loading />
              ) : (
                !review && (
                  <>
                    {lot.attempt_ids.length === 0 && (
                      <p className="text-sm">{lotText("includePrints")}</p>
                    )}
                    <DraftFacts lot={lot} buildName={build.data?.name} />
                  </>
                )
              )}
              {preview && !review && !failure && (
                <p role="status" className="text-sm">
                  {lotText("stalePreview")}
                </p>
              )}
              {lot.confirmation && (
                <p className="text-sm text-muted-foreground">
                  {lotText("confirmedDate", { date: date(lot.confirmation.confirmed_at) })}
                </p>
              )}
              {review && (
                <>
                  <LotReview review={review} names={names}>
                    <OutputForm
                      review={review}
                      values={values}
                      onChange={setInputs}
                      onConfirm={submit}
                      disabled={busy || detail.isFetching}
                    />
                    {review.total !== null && (
                      <div className="grid justify-items-start gap-2">
                        {alteredOutput && (
                          <p className="text-sm text-muted-foreground">
                            {lotText("outputUnconfirmed")}
                          </p>
                        )}
                        {review.estimated && (
                          <label className="flex items-center gap-2 text-sm">
                            <Checkbox
                              ariaLabel={lotText("estimateConsent")}
                              className="shrink-0"
                              checked={consent}
                              disabled={busy || alteredOutput}
                              onChange={setConsent}
                            />
                            {lotText("estimateConsent")}
                          </label>
                        )}
                        <Button
                          size="sm"
                          variant={alteredOutput ? "outline" : review.loss ? "danger" : "default"}
                          disabled={!canClose || busy || detail.isFetching}
                          onClick={() =>
                            setConfirmation({
                              kind: "close",
                              id: lot.id,
                              body: {
                                version: review.version,
                                preview_hash: review.preview_hash,
                                accept_estimates: review.estimated && consent,
                              },
                            })
                          }
                        >
                          {lotText(review.loss ? "closeLoss" : "close")}
                        </Button>
                      </div>
                    )}
                  </LotReview>
                </>
              )}
            </>
          )}
        </>
      )}
      {confirmation && (
        <ConfirmModal
          open
          title={lotText(
            modalAction === "discard"
              ? "discard"
              : modalAction === "archive"
                ? "archive"
                : closingLoss
                  ? "closeLoss"
                  : "close",
          )}
          description={lotText(
            modalAction === "discard"
              ? "discardDescription"
              : modalAction === "archive"
                ? "archiveDescription"
                : closingLoss
                  ? "closeLossDescription"
                  : "closeDescription",
          )}
          confirmLabel={lotText(
            modalAction === "discard"
              ? "discard"
              : modalAction === "archive"
                ? "archiveConfirm"
                : closingLoss
                  ? "closeLoss"
                  : "close",
          )}
          variant={modalAction === "close" && !closingLoss ? "default" : "destructive"}
          confirmDisabled={
            confirmation.kind !== "discard" &&
            (!latest ||
              confirmation.body.version !== lot.version ||
              (confirmation.kind === "close" &&
                (!canClose || review?.preview_hash !== confirmation.body.preview_hash)))
          }
          onClose={() => setConfirmation(null)}
          onConfirm={() => {
            setConfirmation(null);
            if (confirmation.kind === "discard") discard();
            else submit(confirmation);
          }}
        />
      )}
    </div>
  );
}
