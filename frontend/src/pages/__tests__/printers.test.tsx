/** The focused Printers route exposes only the selected job and verified actions. */
import { act, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { queryKeys } from "@/lib/query-client";
import PrintersRoute from "@/pages/printers";
import userEvent from "@testing-library/user-event";
import { aPrinter, aPrintJob } from "@/test-support/factories";
import { adminSession, json, renderApp } from "@/test-support/render";

describe("Focused fleet queue", () => {
  it("loads only the requested job in its own queue view", async () => {
    const { requests } = renderApp(<PrintersRoute />, {
      at: "/printers?tab=queue&job=91",
      auth: adminSession({ verified: true }),
      routes: {
        "GET /api/v1/printers": json([]),
        "GET /api/v1/fleet/queue?focus_job_id=91": json([
          aPrintJob({ id: 91, remote_filename: "Target-job.gcode", blocked_reason: "maintenance" }),
          aPrintJob({ id: 92, remote_filename: "Unrelated-job.gcode" }),
        ]),
      },
    });

    expect(await screen.findByText("Target-job.gcode")).toBeInTheDocument();
    expect(screen.queryByText("Unrelated-job.gcode")).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Normal queue" })).toHaveAttribute(
      "href",
      "/printers?tab=queue",
    );
    expect(requests().filter(({ url }) => url.startsWith("/api/v1/fleet"))).toEqual([
      { method: "GET", url: "/api/v1/fleet/queue?focus_job_id=91", body: "" },
    ]);
  });

  it("keeps the focused job readable when printer options fail", async () => {
    const { route } = renderApp(<PrintersRoute />, {
      at: "/printers?tab=queue&job=91",
      auth: adminSession({ verified: true }),
      routes: {
        "GET /api/v1/printers": json({}, 503),
        "GET /api/v1/fleet/queue?focus_job_id=91": json([
          aPrintJob({
            id: 91,
            printer_id: 1,
            remote_filename: "Target-job.gcode",
            blocked_reason: "maintenance",
          }),
        ]),
      },
    });
    expect(await screen.findByText("Target-job.gcode")).toBeVisible();
    const error = await screen.findByRole("alert");
    expect(error).toHaveTextContent("Couldn’t load printers.");
    expect(screen.queryByRole("button", { name: "Edit" })).toBeNull();
    route({ "GET /api/v1/printers": json([aPrinter({ id: 1 })]) });
    await userEvent.click(within(error).getByRole("button", { name: "Retry" }));
    expect(await screen.findByRole("button", { name: "Edit" })).toBeVisible();
  });

  it("retires an open focused decision when printer control is revoked", async () => {
    const printer = aPrinter({ id: 1 });
    const { client, route, requestsWithMethod } = renderApp(<PrintersRoute />, {
      at: "/printers?tab=queue&job=91",
      auth: adminSession({ verified: true }),
      routes: {
        "GET /api/v1/printers": json([printer]),
        "GET /api/v1/fleet/queue?focus_job_id=91": json([
          aPrintJob({ id: 91, printer_id: 1, state: "failed", error: "dispatch_outcome_unknown" }),
        ]),
      },
    });
    await userEvent.click(await screen.findByRole("button", { name: "Resolve print outcome" }));
    expect(await screen.findByRole("dialog", { name: "Resolve print outcome" })).toBeVisible();
    route({
      "GET /api/v1/printers": json([
        { ...printer, access: { ...printer.access, can_control: false } },
      ]),
    });
    await act(async () => client.invalidateQueries({ queryKey: queryKeys.printers }));
    await waitFor(() =>
      expect(screen.queryByRole("dialog", { name: "Resolve print outcome" })).toBeNull(),
    );
    expect(screen.queryByRole("button", { name: "Resolve print outcome" })).toBeNull();
    expect(requestsWithMethod("POST")).toHaveLength(0);
  });

  it("keeps an unassigned queued job editable for a verified admin", async () => {
    renderApp(<PrintersRoute />, {
      at: "/printers?tab=queue&job=91",
      auth: adminSession({ verified: true }),
      routes: {
        "GET /api/v1/printers": json([]),
        "GET /api/v1/fleet/queue?focus_job_id=91": json([
          aPrintJob({ id: 91, printer_id: null, blocked_reason: "maintenance" }),
        ]),
      },
    });
    expect(await screen.findByRole("button", { name: "Edit" })).toBeVisible();
  });

  it("releases the focused job a restore left on hold", async () => {
    const job = aPrintJob({ id: 91, printer_id: 1, hold_reason: "restored_from_backup" });
    const { route, requestsWithMethod } = renderApp(<PrintersRoute />, {
      at: "/printers?tab=queue&job=91",
      auth: adminSession({ verified: true }),
      routes: {
        "GET /api/v1/printers": json([aPrinter({ id: 1 })]),
        "GET /api/v1/fleet/queue?focus_job_id=91": json([job]),
        "POST /api/v1/fleet/queue/91/operator-decision": json({ ...job, hold_reason: null }),
      },
    });
    const release = await screen.findByRole("button", { name: /^Release / });
    route({ "GET /api/v1/fleet/queue?focus_job_id=91": json([{ ...job, hold_reason: null }]) });
    await userEvent.click(release);

    await waitFor(() => expect(screen.queryByRole("button", { name: /^Release / })).toBeNull());
    expect(requestsWithMethod("POST")).toEqual([
      {
        method: "POST",
        url: "/api/v1/fleet/queue/91/operator-decision",
        body: JSON.stringify({ action: "release" }),
      },
    ]);
  });

  it("offers the normal queue when the target is no longer available", async () => {
    renderApp(<PrintersRoute />, {
      at: "/printers?tab=queue&job=91",
      auth: adminSession({ verified: true }),
      routes: {
        "GET /api/v1/printers": json([]),
        "GET /api/v1/fleet/queue?focus_job_id=91": json([]),
      },
    });
    expect(await screen.findByText("This job is no longer available.")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Normal queue" })).toBeVisible();
  });
});
