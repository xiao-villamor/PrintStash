/**
 * What the printer page says about the current print: the alert with its photo and what
 * may be done about it, or whether anything is watching at all.
 */
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { FailureWatchStatus, PrinterFailureAlerts } from "@/lib/api/failure-alerts";
import { json, renderApp, type RouteTable } from "@/test-support/render";
import { PrintFailureNotice } from "..";

const PATH = "/api/v1/printers/4/failure-alerts";
const PHOTO = "GET /api/v1/printers/4/jobs/12/photos/30";
const watching: PrinterFailureAlerts = {
  enabled: true,
  sensitivity: "normal",
  status: "watching",
  checked_at: "2026-03-11T12:23:00Z",
  alert: null,
};
const alerting: PrinterFailureAlerts = {
  ...watching,
  alert: { id: 7, job_id: 12, raised_at: "2026-03-11T12:23:00Z", photo_id: 30 },
};

function show(
  alerts: PrinterFailureAlerts,
  {
    routes = {},
    printing = true,
    canDismiss = true,
    onOpenCamera,
  }: {
    routes?: RouteTable;
    printing?: boolean;
    canDismiss?: boolean;
    onOpenCamera?: () => void;
  } = {},
) {
  return renderApp(
    <PrintFailureNotice
      printer={{ id: 4, name: "Voron" }}
      printing={printing}
      canDismiss={canDismiss}
      onOpenCamera={onOpenCamera}
    />,
    { routes: { [`GET ${PATH}`]: () => json(alerts), ...routes } },
  );
}

describe("PrintFailureNotice", () => {
  beforeEach(() => {
    vi.stubGlobal("URL", Object.assign(URL, { createObjectURL: () => "blob:alert" }));
    URL.revokeObjectURL = () => {};
  });

  it("shows the alert with its photo and opens the camera", async () => {
    const onOpenCamera = vi.fn<() => void>();
    show(alerting, {
      routes: { [PHOTO]: new Response("jpeg", { headers: { "content-type": "image/jpeg" } }) },
      onOpenCamera,
    });

    expect(await screen.findByText("This print may be failing")).toBeVisible();
    expect(
      await screen.findByRole("img", { name: "Voron when the alert was raised" }),
    ).toHaveAttribute("src", "blob:alert");
    await userEvent.click(screen.getByRole("button", { name: "Open camera" }));
    expect(onOpenCamera).toHaveBeenCalledOnce();
  });

  it("closes the alert as not a failure", async () => {
    const app = show(
      { ...alerting, alert: { ...alerting.alert!, photo_id: null } },
      { routes: { [`POST ${PATH}/7/dismiss`]: json(watching) } },
    );

    await userEvent.click(await screen.findByRole("button", { name: "Not a failure" }));

    expect(await screen.findByText("Watching for failures.")).toBeVisible();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(app.requestsWithMethod("POST")).toHaveLength(1);
  });

  it("keeps the alert when it could not be closed", async () => {
    show(
      { ...alerting, alert: { ...alerting.alert!, photo_id: null } },
      { routes: { [`POST ${PATH}/7/dismiss`]: json({ detail: "boom" }, 500) } },
    );

    await userEvent.click(await screen.findByRole("button", { name: "Not a failure" }));

    await waitFor(() => expect(screen.getAllByRole("alert")).toHaveLength(2));
    expect(screen.getByText("This print may be failing")).toBeVisible();
  });

  it("shows an alert without actions to someone who may only look", async () => {
    show({ ...alerting, alert: { ...alerting.alert!, photo_id: null } }, { canDismiss: false });

    expect(await screen.findByText("This print may be failing")).toBeVisible();
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
    expect(screen.queryByRole("img")).not.toBeInTheDocument();
  });

  it("says when the photo is gone", async () => {
    show(alerting, { routes: { [PHOTO]: json({ detail: "not_found" }, 404) } });

    expect(await screen.findByText("Photo unavailable", {}, { timeout: 5000 })).toBeVisible();
  });

  it.each<[FailureWatchStatus, string]>([
    ["idle", "Waiting to check this print."],
    ["starting", "Watching for failures. Alerts start after five minutes."],
    ["watching", "Watching for failures."],
    ["paused", "Not watching for failures while paused."],
    ["no_camera", "Not watching for failures: no camera."],
    ["camera_unavailable", "Not watching for failures: camera unavailable."],
    ["detector_unavailable", "Not watching for failures: detector unavailable."],
    ["delayed", "Not watching for failures: photos are delayed."],
  ])("says how a %s print is watched", async (status, message) => {
    show({ ...watching, status });

    expect(await screen.findByRole("status")).toHaveTextContent(message);
  });

  it.each<FailureWatchStatus>(["off", "not_configured"])(
    "reads once and stays quiet when alerts are %s",
    async (status) => {
      const app = show({ ...watching, status });

      await waitFor(() => expect(app.requests()).toHaveLength(1));
      await waitFor(() => expect(app.client.isFetching()).toBe(0));
      expect(screen.queryByRole("status")).not.toBeInTheDocument();
    },
  );

  it("asks nothing about a printer that is not printing", async () => {
    const app = show(alerting, { printing: false });

    await waitFor(() => expect(app.client.isFetching()).toBe(0));
    expect(app.requests()).toEqual([]);
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });
});
