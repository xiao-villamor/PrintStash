import { getJson, jsonHeaders, requestApi, type GetJsonOptions } from "@/lib/api/request";
import type {
  ReservationAccountingInput,
  ReservationAccountingReceipt,
  ReservationGrams,
  ReservationJobReceipt,
  ReservationMargin,
  ReservationPreview,
  ReservationPreviewInput,
  ReservationQueueDecision,
  ReservationQueueFilter,
  ReservationQueueReview,
} from "@/types/spool-reservations";

const path = "/api/v1/spoolman/reservations";
type ConditionalWrite = GetJsonOptions & { etag: string };

export function previewReservation(input: ReservationPreviewInput, options: GetJsonOptions = {}) {
  return requestApi<ReservationPreview>(`${path}/preview`, {
    method: "POST",
    headers: jsonHeaders(),
    body: JSON.stringify(input),
    cache: "no-store",
    signal: options.signal,
  });
}

export function getReservationQueue(filter: ReservationQueueFilter = {}, options?: GetJsonOptions) {
  const params = new URLSearchParams();
  if (filter.job_id !== undefined) params.set("job_id", String(filter.job_id));
  if (filter.printer_id !== undefined) params.set("printer_id", String(filter.printer_id));
  if (filter.limit !== undefined) params.set("limit", String(filter.limit));
  if (filter.offset !== undefined) params.set("offset", String(filter.offset));
  const query = params.size ? `?${params}` : "";
  return getJson<ReservationQueueReview>(`${path}/queue${query}`, options);
}

export function updateReservationMargin(
  marginG: ReservationGrams | number,
  options: ConditionalWrite,
) {
  return writeReservation<ReservationMargin>("/margin", "PUT", { margin_g: marginG }, options);
}

export function decideReservationJob(
  jobId: number,
  decision: ReservationQueueDecision,
  options: ConditionalWrite,
) {
  return writeReservation<ReservationJobReceipt>(
    `/queue/${jobId}/decision`,
    "POST",
    decision,
    options,
  );
}

export function resolveReservationAccounting(
  attemptId: number,
  input: ReservationAccountingInput,
  options: ConditionalWrite,
) {
  return writeReservation<ReservationAccountingReceipt>(
    `/attempts/${attemptId}/accounting`,
    "POST",
    input,
    options,
  );
}

function writeReservation<T>(
  resource: string,
  method: "POST" | "PUT",
  input:
    | ReservationQueueDecision
    | ReservationAccountingInput
    | { margin_g: ReservationGrams | number },
  { etag, signal }: ConditionalWrite,
) {
  return requestApi<T>(`${path}${resource}`, {
    method,
    headers: { ...jsonHeaders(), "If-Match": etag },
    body: JSON.stringify(input),
    cache: "no-store",
    signal,
  });
}
