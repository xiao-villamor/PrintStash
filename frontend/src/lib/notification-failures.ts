/**
 * Why a notification was not delivered, in words an administrator can act on.
 *
 * The server stores a closed failure code and, for an HTTP answer, its status.
 * It never keeps the receiver's own text, which can echo webhook URLs or tokens.
 */
import { uiText } from "@/lib/locale";
import type { NotificationFailure } from "@/types";

export function notificationFailureMessage(
  failure: NotificationFailure,
  httpStatus: number | null,
): string {
  switch (failure) {
    case "render_failed":
      return uiText("The channel's settings can't build a message. Check its fields.");
    case "blocked_host":
      return uiText("The address points to a private network, so PrintStash won't send to it.");
    case "http":
      return httpStatus === null
        ? uiText("The receiver refused the notification.")
        : uiText("The receiver answered HTTP {value1}.", { value1: String(httpStatus) });
    case "refused":
      return uiText("The receiver refused the notification.");
    case "timeout":
      return uiText("The receiver didn't answer in time.");
    case "unreachable":
      return uiText("Couldn't connect to the receiver.");
    case "transport":
      return uiText("The notification couldn't be sent.");
    case "cancelled":
      return uiText("Cancelled before it was sent.");
    case "insight_subscription_withdrawn":
      return uiText("Not sent: the insight subscription was turned off.");
  }
}

/** The tooltip for a stored outcome: the failure, when there was one. */
export function notificationFailureTitle(row: {
  last_failure: NotificationFailure | null;
  last_failure_http_status: number | null;
}): string | undefined {
  return row.last_failure === null
    ? undefined
    : notificationFailureMessage(row.last_failure, row.last_failure_http_status);
}
