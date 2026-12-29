/*
 * The line beside a switch that says whether its alert leaves PrintStash.
 *
 * An alert that no channel sends looks switched on and reaches nobody, so the
 * administrator who can change that gets the way to do it on the same line.
 */
import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { AlertReachNote } from "@/components/alert-reach";
import { anEditingBase } from "@/test-support/factories";
import { json, renderApp } from "@/test-support/render";
import type { NotificationChannel } from "@/types";
import type { AlertReach } from "@/types/notifications";

const REACH = "GET /api/v1/notifications/reach?event=print_failure_suspected&printer_id=4";
const SETTINGS = "GET /api/v1/notifications";

function channel(
  id: number,
  overrides: Partial<Extract<NotificationChannel, { telegram_chat: null }>> = {},
): NotificationChannel {
  return {
    ...anEditingBase(),
    id,
    name: `Channel ${id}`,
    target: "ntfy",
    telegram_chat: null,
    enabled: true,
    include_photo: true,
    config: {},
    config_flags: {},
    events: ["print_failed"],
    printer_ids: null,
    last_status: null,
    last_failure: null,
    last_failure_http_status: null,
    last_delivered_at: null,
    consecutive_failures: 0,
    ...overrides,
  };
}

function show(reach: AlertReach, channels: NotificationChannel[] = [], update?: Response) {
  let answered = reach;
  return renderApp(<AlertReachNote event="print_failure_suspected" printer={4} />, {
    routes: {
      [REACH]: () => json({ reach: answered }),
      [SETTINGS]: json({ ...anEditingBase(), enabled: true, channels }),
      "PATCH /api/v1/notifications/channels/1": () => {
        answered = "sent";
        return update ?? json({});
      },
    },
  });
}

describe("AlertReachNote", () => {
  it("adds the alert to the only channel that could send it", async () => {
    const phone = channel(1, { name: "Phone" });
    const events: NotificationChannel["events"] = ["print_failed", "print_failure_suspected"];
    const app = show(
      "not_chosen",
      [phone, channel(2, { enabled: false }), channel(3, { printer_ids: [9] })],
      json({ ...phone, events, edit_version: phone.edit_version + 1 }),
    );

    await userEvent.click(await screen.findByRole("button", { name: "Send it to Phone" }));

    expect(await screen.findByText(/also goes to your notification channels/)).toBeVisible();
    expect(JSON.parse(app.requestsWithMethod("PATCH")[0]!.body)).toEqual({ events });
  });

  it.each([
    ["no channel can send it", "no_channel", []],
    ["several could", "not_chosen", [channel(1), channel(2)]],
  ] as const)("opens the channels when %s", async (_case, reach, channels) => {
    show(reach, [...channels]);

    expect(await screen.findByRole("link", { name: "Set up notifications" })).toHaveAttribute(
      "href",
      "/settings?section=notifications",
    );
    expect(screen.getByText("You will only see this alert in PrintStash.")).toBeVisible();
  });
});
