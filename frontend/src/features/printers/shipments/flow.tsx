import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Modal } from "@/components/ui/modal";
import {
  previewShipment,
  writeShipment,
  type ShipmentCommand,
  type ShipmentCorrection,
  type ShipmentIntent,
  type ShipmentPreview,
  type ShipmentRead,
} from "@/lib/api/shipments";
import { type ApiError, parseApiError } from "@/lib/errors";
import { uiText } from "@/lib/locale";
import { CreditFields, ReturnFields } from "./adjustments";
import { DraftFields } from "./draft";
import { requestKey } from "@/lib/request-key";
import { changedFields, useDraft } from "./draft-state";
import { shipmentError, shipmentText as text } from "./presentation";
import { isDenied, useShipmentAccess } from "./queries";
import { Review } from "./receipt";

export type ShipmentTask =
  | { kind: "create" }
  | {
      kind: "edit" | "replace" | "reserve" | "dispatch" | "cancel" | "return" | "credit";
      shipment: ShipmentRead;
    };

function confirmIntent(
  task: ShipmentTask,
  review: ShipmentPreview,
  correction: ShipmentCorrection | null,
): ShipmentIntent {
  const { id, version, preview_hash } = review;
  const confirmation = { version, preview_hash };
  if (correction?.kind === "return")
    return { kind: "return", id, body: { ...correction, ...confirmation } };
  if (correction) return { kind: "corrections", id, body: { ...correction, ...confirmation } };
  if (task.kind === "reserve" || task.kind === "dispatch")
    return { kind: task.kind, id, body: confirmation };
  throw new Error("Missing shipment confirmation intent");
}

export function ShipmentFlow({
  task,
  current,
  onClose,
  onSaved,
}: {
  task: ShipmentTask;
  current?: ShipmentRead;
  onClose: () => void;
  onSaved: (shipment: ShipmentRead) => void;
}) {
  const access = useShipmentAccess();
  const client = useQueryClient();
  const [base, setBase] = useState(task.kind === "create" ? undefined : task.shipment);
  const draft = useDraft(base);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<ApiError | "invalid" | "stale" | null>(null);
  const [retry, setRetry] = useState<ShipmentCommand | null>(null);
  const [review, setReview] = useState<{
    value: ShipmentPreview;
    correction: ShipmentCorrection | null;
  } | null>(null);
  const request = useRef<AbortController | null>(null);
  useEffect(() => () => request.current?.abort(), []);
  const changed = Boolean(current && base && current.version !== base.version);
  const canRebase =
    changed &&
    (task.kind === "edit" ||
      task.kind === "replace" ||
      task.kind === "return" ||
      task.kind === "credit") &&
    current?.state === base?.state;
  const original = base?.receipt?.allocation;
  const locked = busy || retry !== null;

  function begin() {
    if (request.current) return null;
    const controller = new AbortController();
    request.current = controller;
    setBusy(true);
    setFailure(null);
    return controller;
  }

  function end(controller: AbortController) {
    if (controller.signal.aborted) return;
    request.current = null;
    setBusy(false);
  }

  function reject(error: ApiError) {
    if (isDenied(error)) {
      access.onDenied();
      return;
    }
    setFailure(error);
    const { status } = parseApiError(error);
    if (status === 409 || status === 412 || status === 404) {
      setReview(null);
      void client.invalidateQueries({ queryKey: access.key });
    }
  }

  async function submit(command: ShipmentCommand) {
    const controller = begin();
    if (!controller) return;
    try {
      const saved = await writeShipment(command, controller.signal);
      if (!controller.signal.aborted) onSaved(saved);
    } catch (cause) {
      if (controller.signal.aborted) return;
      const error = parseApiError(cause);
      // A retry after a lost response must replay the original payload, even
      // if the list already shows a later revision.
      setRetry(error.status === 0 || error.status === 408 || error.status >= 500 ? command : null);
      reject(error);
    } finally {
      end(controller);
    }
  }

  function write(intent: ShipmentIntent) {
    void submit({ ...intent, key: requestKey() });
  }

  async function preview(correction: ShipmentCorrection | null) {
    if (!base || changed) return;
    const controller = begin();
    if (!controller) return;
    try {
      const result = await previewShipment(base.id, correction, controller.signal);
      if (controller.signal.aborted) return;
      if (result.version !== base.version) {
        setFailure("stale");
        void client.invalidateQueries({ queryKey: access.key });
        return;
      }
      setReview({ value: result, correction });
    } catch (error) {
      if (!controller.signal.aborted) reject(parseApiError(error));
    } finally {
      end(controller);
    }
  }

  function validate(event: FormEvent<HTMLFormElement>, valid: boolean) {
    event.preventDefault();
    if (locked || changed) return false;
    if (valid && event.currentTarget.checkValidity()) return true;
    setFailure("invalid");
    event.currentTarget.querySelector<HTMLElement>(":invalid")?.focus();
    return false;
  }

  const reasonField = (
    <label className="grid gap-1 text-sm">
      {text("reason")}
      <Input
        value={reason}
        onChange={(event) => setReason(event.target.value)}
        required
        maxLength={200}
        pattern=".*\S.*"
      />
    </label>
  );

  function reviewAdjustment(
    event: FormEvent<HTMLFormElement>,
    correction: ShipmentCorrection | null,
  ) {
    if (validate(event, !!correction) && correction) void preview(correction);
  }

  return (
    <Modal
      open
      onClose={onClose}
      dismissible={!locked}
      title={text(task.kind)}
      description={
        base ? `${base.reference ?? text("noReference")} · ${base.currency}` : text("draftHint")
      }
      variant={task.kind === "cancel" ? "confirmation" : "default"}
      className={
        task.kind === "cancel"
          ? undefined
          : review?.value.effect.kind === "allocation"
            ? "max-w-5xl"
            : "max-w-3xl"
      }
    >
      <div className="grid min-w-0 gap-4">
        {(failure || changed || retry) && (
          <p role="alert" className="text-sm text-destructive">
            {retry
              ? text("unknown")
              : changed
                ? text(current?.state === base?.state ? "stale" : "reopen")
                : failure === "invalid" || failure === "stale"
                  ? text(failure)
                  : shipmentError(failure)}
          </p>
        )}
        {canRebase && current && base && !locked && (
          <Button
            variant="outline"
            className="justify-self-start"
            onClick={() => {
              if (task.kind === "edit" || task.kind === "replace") draft.rebase(base, current);
              setBase(current);
              setFailure(null);
              setReview(null);
            }}
          >
            {text("useLatest", { version: current.version })}
          </Button>
        )}
        <fieldset
          disabled={locked || changed || !!review}
          hidden={!!review}
          className={review ? "hidden" : "grid min-w-0 gap-4"}
        >
          {(task.kind === "create" || task.kind === "edit" || task.kind === "replace") && (
            <form
              className="grid min-w-0 gap-4"
              noValidate
              onSubmit={(event) => {
                if (!validate(event, draft.rows.length > 0)) return;
                if (task.kind === "create") write({ kind: "create", body: draft.value });
                if (task.kind === "edit" && base)
                  write({
                    kind: "edit",
                    id: base.id,
                    body: { ...changedFields(base, draft.value), version: base.version },
                  });
                if (task.kind === "replace")
                  void preview({ kind: "replace", reason: reason.trim(), draft: draft.value });
              }}
            >
              <DraftFields
                draft={draft}
                reserved={task.kind === "replace" ? (base?.items ?? []) : []}
                disabled={locked || changed}
              />
              {task.kind === "replace" && reasonField}
              <Button disabled={!draft.rows.length} className="justify-self-end" type="submit">
                {task.kind === "replace" ? text("reviewChanges") : text("saveDraft")}
              </Button>
            </form>
          )}
          {task.kind === "return" && base && original && (
            <ReturnFields
              shipment={base}
              allocation={original}
              reason={reason.trim()}
              reasonField={reasonField}
              onReview={reviewAdjustment}
            />
          )}
          {task.kind === "credit" && original && (
            <CreditFields
              allocation={original}
              reason={reason.trim()}
              reasonField={reasonField}
              onReview={reviewAdjustment}
            />
          )}
          {(task.kind === "reserve" || task.kind === "dispatch") && (
            <Button className="justify-self-start" onClick={() => void preview(null)}>
              {text("review")}
            </Button>
          )}
          {task.kind === "cancel" && base && (
            <>
              <p className="text-sm">{text("cancelHint")}</p>
              <div className="flex flex-wrap justify-end gap-2">
                <Button variant="outline" onClick={onClose}>
                  {uiText("Back")}
                </Button>
                <Button
                  variant="destructive"
                  onClick={() =>
                    write({ kind: "cancel", id: base.id, body: { version: base.version } })
                  }
                >
                  {text("cancel")}
                </Button>
              </div>
            </>
          )}
        </fieldset>
        {review && (
          <Review
            value={review.value}
            original={original}
            items={
              review.correction?.kind === "replace"
                ? review.correction.draft.items
                : (base?.items ?? [])
            }
          />
        )}
        {review && !retry && (
          <div className="flex flex-wrap justify-end gap-2">
            <Button variant="outline" disabled={busy} onClick={() => setReview(null)}>
              {uiText("Back")}
            </Button>
            <Button
              loading={busy}
              disabled={changed}
              onClick={() => write(confirmIntent(task, review.value, review.correction))}
            >
              {text(task.kind)}
            </Button>
          </div>
        )}
        {busy && !review && (
          <p role="status" className="text-sm">
            {uiText("Loading...")}
          </p>
        )}
        {retry && (
          <Button
            className="justify-self-start"
            variant="outline"
            loading={busy}
            onClick={() => void submit(retry)}
          >
            {text("retrySubmission")}
          </Button>
        )}
      </div>
    </Modal>
  );
}
