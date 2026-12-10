/** The telemetry step saves only a changed choice and keeps it when the write fails. */
import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type { TelemetrySampling } from "@/lib/api/analytics";
import { usePathname } from "@/lib/navigation";
import SetupTelemetryPage from "@/pages/setup-telemetry";
import {
  adminSession,
  json,
  memberSession,
  renderApp,
  type RouteTable,
} from "@/test-support/render";

const SAMPLING: TelemetrySampling = {
  enabled: true,
  interval: "30s",
  source: "default",
  available: true,
};

function Path() {
  return <output aria-label="Current path">{usePathname()}</output>;
}

function renderStep(routes: RouteTable = {}, auth = adminSession()) {
  return renderApp(
    <>
      <SetupTelemetryPage />
      <Path />
    </>,
    {
      at: "/setup-telemetry",
      auth,
      routes: { "GET /api/v1/analytics/telemetry/sampling": () => json(SAMPLING), ...routes },
    },
  );
}

describe("SetupTelemetryPage", () => {
  it("returns to getting started with a slower interval saved", async () => {
    const user = userEvent.setup();
    const step = renderStep({
      "PUT /api/v1/analytics/telemetry/sampling": () =>
        json({ ...SAMPLING, interval: "60s", source: "settings" }),
    });
    expect(await screen.findByRole("radio", { name: /^30 seconds/ })).toBeChecked();
    await user.click(screen.getByRole("radio", { name: /^60 seconds/ }));
    await user.click(screen.getByRole("button", { name: "Save telemetry" }));

    expect(await screen.findByText("/getting-started")).toBeVisible();
    expect(step.requestsWithMethod("PUT")).toEqual([
      {
        method: "PUT",
        url: "/api/v1/analytics/telemetry/sampling",
        body: JSON.stringify({ enabled: true, interval: "60s" }),
      },
    ]);
  });

  it("disables the interval choice while telemetry is off", async () => {
    const user = userEvent.setup();
    const step = renderStep({
      "PUT /api/v1/analytics/telemetry/sampling": () =>
        json({ ...SAMPLING, enabled: false, source: "settings" }),
    });
    await user.click(await screen.findByRole("switch", { name: "Record printer telemetry" }));

    expect(screen.getByRole("radio", { name: /^30 seconds/ })).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "Save telemetry" }));
    expect(await screen.findByText("/getting-started")).toBeVisible();
    expect(step.requestsWithMethod("PUT")[0]?.body).toBe(
      JSON.stringify({ enabled: false, interval: "30s" }),
    );
  });

  it("continues without writing an untouched choice", async () => {
    const user = userEvent.setup();
    const step = renderStep();
    await screen.findByRole("radio", { name: /^30 seconds/ });
    await user.click(screen.getByRole("button", { name: "Save telemetry" }));

    expect(await screen.findByText("/getting-started")).toBeVisible();
    expect(step.requestsWithMethod("PUT")).toHaveLength(0);
  });

  it("explains a deployment without an analytics store", async () => {
    renderStep({
      "GET /api/v1/analytics/telemetry/sampling": () => json({ ...SAMPLING, available: false }),
    });

    expect(await screen.findByText(/no analytics store/)).toBeVisible();
  });

  it("keeps the choice on the step after the write fails", async () => {
    const user = userEvent.setup();
    renderStep({
      "PUT /api/v1/analytics/telemetry/sampling": () =>
        json({ detail: "temporarily_unavailable" }, 503),
    });
    await user.click(await screen.findByRole("radio", { name: /^15 seconds/ }));
    await user.click(screen.getByRole("button", { name: "Save telemetry" }));

    expect(await screen.findByRole("alert")).toBeVisible();
    expect(screen.getByRole("radio", { name: /^15 seconds/ })).toBeChecked();
    expect(screen.getByRole("status", { name: "Current path" })).toHaveTextContent(
      "/setup-telemetry",
    );
  });

  it("recovers a failed read through Retry", async () => {
    const user = userEvent.setup();
    const step = renderStep({
      "GET /api/v1/analytics/telemetry/sampling": () =>
        json({ detail: "temporarily_unavailable" }, 503),
    });
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Could not load the telemetry setting.",
    );
    expect(screen.getByRole("button", { name: "Save telemetry" })).toBeDisabled();

    step.route({ "GET /api/v1/analytics/telemetry/sampling": () => json(SAMPLING) });
    await user.click(screen.getByRole("button", { name: "Retry" }));

    expect(await screen.findByRole("radio", { name: /^30 seconds/ })).toBeChecked();
  });

  it.each([
    { kind: "a member", auth: memberSession(), path: "/" },
    { kind: "a signed-out visitor", auth: adminSession({ user: null }), path: "/login" },
  ])("redirects $kind away from the owner step", async ({ auth, path }) => {
    const step = renderStep({}, auth);

    expect(await screen.findByText(path)).toBeVisible();
    expect(step.requestsWithMethod("GET")).toHaveLength(0);
  });
});
