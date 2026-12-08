/** Settings shows where the sampling choice comes from and saves only a change. */
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { TelemetrySamplingSettingsCard } from "@/components/telemetry-sampling";
import type { TelemetrySampling } from "@/lib/api/analytics";
import { json, renderApp, type RouteTable } from "@/test-support/render";

const SAMPLING: TelemetrySampling = {
  enabled: true,
  interval: "5s",
  source: "environment",
  available: true,
};

function renderCard(routes: RouteTable = {}) {
  return renderApp(<TelemetrySamplingSettingsCard />, {
    routes: { "GET /api/v1/analytics/telemetry/sampling": () => json(SAMPLING), ...routes },
  });
}

describe("TelemetrySamplingSettingsCard", () => {
  it("saves a changed interval and reports the new source", async () => {
    const user = userEvent.setup();
    const card = renderCard({
      "PUT /api/v1/analytics/telemetry/sampling": () =>
        json({ ...SAMPLING, interval: "30s", source: "settings" }),
    });
    expect(await screen.findByRole("radio", { name: /^5 seconds/ })).toBeChecked();
    expect(screen.getByText("Current setting from: Deployment environment")).toBeVisible();
    const save = screen.getByRole("button", { name: "Save" });
    expect(save).toBeDisabled();

    await user.click(screen.getByRole("radio", { name: /^30 seconds/ }));
    await user.click(save);

    expect(await screen.findByText("Current setting from: Settings")).toBeVisible();
    expect(screen.getByRole("radio", { name: /^30 seconds/ })).toBeChecked();
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
    expect(card.requestsWithMethod("PUT")[0]?.body).toBe(
      JSON.stringify({ enabled: true, interval: "30s" }),
    );
  });

  it("keeps the draft and shows the failure when saving fails", async () => {
    const user = userEvent.setup();
    renderCard({
      "PUT /api/v1/analytics/telemetry/sampling": () =>
        json({ detail: "temporarily_unavailable" }, 503),
    });
    await user.click(await screen.findByRole("switch", { name: "Record printer telemetry" }));
    await user.click(screen.getByRole("button", { name: "Save" }));

    const alert = await screen.findByRole("alert");
    expect(within(alert).getByText("Could not save the telemetry setting.")).toBeVisible();
    expect(screen.getByRole("switch", { name: "Record printer telemetry" })).not.toBeChecked();
  });
});
