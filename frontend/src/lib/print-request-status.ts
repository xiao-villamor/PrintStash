import { uiText, type MessageKey } from "@/lib/locale";
import type { PrintRequestStatus } from "@/types/sharing";

const LABELS = {
  received: "requests.received",
  accepted: "requests.accepted",
  printing: "Printing",
  ready: "Ready",
  declined: "requests.declined",
} as const satisfies Record<PrintRequestStatus, MessageKey>;

export const PRINT_REQUEST_STATUSES = [
  "received",
  "accepted",
  "printing",
  "ready",
  "declined",
] as const satisfies readonly PrintRequestStatus[];

export function printRequestStatusLabel(status: PrintRequestStatus): string {
  return uiText(LABELS[status]);
}
