/** Insight notification choices live in a dialog, loaded only when it opens. */
import "@testing-library/jest-dom/vitest";
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { InsightNotificationSettings } from "@/components/insight-notification-settings";
import { json, renderApp } from "@/test-support/render";

describe("InsightNotificationSettings", () => {
  it("opens the channel's insight choices in a dialog", async () => {
    const { requests } = renderApp(<InsightNotificationSettings userId={1} />, {
      routes: {
        "GET /api/v1/notifications": json({ channels: [{ id: 4, name: "Workshop" }] }),
        "GET /api/v1/analytics/insight-subscriptions/4": json(["segment_failure"]),
      },
    });
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(requests()).toEqual([]);

    await userEvent.click(screen.getByRole("button", { name: "Insight notifications" }));

    const dialog = within(await screen.findByRole("dialog", { name: "Insight notifications" }));
    expect(
      await dialog.findByRole("checkbox", { name: "Elevated failure rate in a segment" }),
    ).toBeChecked();
    expect(dialog.getByRole("checkbox", { name: "Assigned spool may run out" })).not.toBeChecked();
    expect(dialog.getByRole("combobox", { name: "Notification channel" })).toHaveValue("4");
  });
});
