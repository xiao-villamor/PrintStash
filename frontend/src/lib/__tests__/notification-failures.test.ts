/*
 * Notification failures arrive as a closed reason plus an optional HTTP status,
 * never the receiver's own text, which could echo a token or webhook URL. Each
 * reason must read as a sentence an administrator can act on, and an outcome
 * that did not fail must say nothing.
 */
// @vitest-environment node
import { describe, expect, it } from "vitest";

import { notificationFailureMessage, notificationFailureTitle } from "@/lib/notification-failures";

describe("notificationFailureMessage", () => {
  it.each([
    ["render_failed", null, "The channel's settings can't build a message. Check its fields."],
    [
      "blocked_host",
      null,
      "The address points to a private network, so PrintStash won't send to it.",
    ],
    ["http", 429, "The receiver answered HTTP 429."],
    ["http", null, "The receiver refused the notification."],
    ["refused", null, "The receiver refused the notification."],
    ["timeout", null, "The receiver didn't answer in time."],
    ["unreachable", null, "Couldn't connect to the receiver."],
    ["transport", null, "The notification couldn't be sent."],
    ["cancelled", null, "Cancelled before it was sent."],
    ["insight_subscription_withdrawn", null, "Not sent: the insight subscription was turned off."],
  ] as const)("explains %s (%s)", (failure, status, message) => {
    expect(notificationFailureMessage(failure, status)).toBe(message);
  });
});

describe("notificationFailureTitle", () => {
  it("has nothing to say about an outcome that did not fail", () => {
    expect(
      notificationFailureTitle({ last_failure: null, last_failure_http_status: null }),
    ).toBeUndefined();
  });
});
