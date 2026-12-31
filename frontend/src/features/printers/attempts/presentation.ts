import type { AttemptReceipt } from "@/lib/api/attempt-receipts";
import { parseApiError } from "@/lib/errors";
import { parseApiInstant } from "@/lib/format";
import { currentLocale, uiText } from "@/lib/locale";
import { expenseText as text } from "../expense-lines/text";

export function recordedDate(value: string | null) {
  const instant = parseApiInstant(value);
  return instant
    ? new Intl.DateTimeFormat(currentLocale(), { dateStyle: "medium", timeStyle: "short" }).format(
        instant,
      )
    : uiText("Not recorded");
}

export function receiptState(state: AttemptReceipt["state"]) {
  switch (state) {
    case "provisional":
      return text("Provisional");
    case "closed":
      return text("Closed receipt");
    case "incomplete":
      return text("Archived incomplete");
  }
}

export function receiptReadError(error: Error) {
  const { status } = parseApiError(error);
  if (status === 401 || status === 403) return text("Access to this print record was denied.");
  if (status === 404) return text("This print record is no longer available.");
  return text("Could not load this print record.");
}
