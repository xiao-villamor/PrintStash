/* Manufacturing controls show confirmed output, preserve failed attempts, and reject stale edits. */
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import MultipartBuildsPage from "@/pages/multipart-builds";
import {
  aBuild,
  aBuildPart,
  aBuildAttempt,
  aBuildJob,
  aModel,
  aRevision,
  aMultipartModel,
  aPrinter,
  aFlashforgePrinter,
  printerAccess,
} from "@/test-support/factories";
import {
  adminSession,
  json,
  memberSession,
  renderApp,
  type RouteTable,
} from "@/test-support/render";
import { Link } from "@/lib/link";
import { focusManager } from "@tanstack/react-query";
import { storeLogin } from "@/lib/auth-store";
import type { MultipartBuild } from "@/types/multipart-builds";

function renderBuild(build = aBuild(), extra: RouteTable = {}) {
  return renderApp(<MultipartBuildsPage />, {
    at: "/builds/1",
    routePath: "/builds/:id",
    auth: adminSession(),
    routes: {
      "GET /api/v1/multipart-builds/1": json(build),
      "GET /api/v1/printers": json([]),
      "GET /api/v1/fleet/failed-destination": json(null),
      "GET /api/v1/models/1": json(aModel({ files: [aRevision()] })),
      ...extra,
    },
  });
}
afterEach(() => {
  vi.useRealTimers();
  focusManager.setFocused(undefined);
  vi.unstubAllGlobals();
});

describe("Multipart manufacturing", () => {
  it("recovers an unavailable build on the same route", async () => {
    const app = renderBuild(aBuild(), {
      "GET /api/v1/multipart-builds/1": json({ detail: "unavailable" }, 503),
    });
    await screen.findByRole("alert");
    app.route({ "GET /api/v1/multipart-builds/1": json(aBuild()) });

    await userEvent.click(screen.getByRole("button", { name: "Refresh" }));

    expect(await screen.findByRole("heading", { name: "Kitchen table" })).toBeVisible();
  });

  it("retires an abandoned build read", async () => {
    const pending = Promise.withResolvers<Response>();
    let signal: AbortSignal | null | undefined;
    const app = renderBuild(aBuild(), {
      "GET /api/v1/multipart-builds/1": (_url, init) => {
        signal = init?.signal;
        return pending.promise;
      },
    });
    await waitFor(() =>
      expect(app.requests().some((r) => r.url.endsWith("multipart-builds/1"))).toBe(true),
    );

    app.unmount();

    try {
      expect(signal?.aborted).toBe(true);
    } finally {
      pending.resolve(json(aBuild()));
    }
  });

  it("removes a cached build after access is denied", async () => {
    const app = renderBuild();
    await screen.findByRole("heading", { name: "Kitchen table" });
    app.route({ "GET /api/v1/multipart-builds/1": json({ detail: "permission_denied" }, 403) });

    await userEvent.click(screen.getByRole("button", { name: "Refresh" }));

    await screen.findByRole("alert");
    expect(screen.queryByRole("heading", { name: "Kitchen table" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Queue pieces" })).not.toBeInTheDocument();
  });

  it("preserves a result draft across a changed attempt", async () => {
    const app = renderBuild(aBuild({ parts: [aBuildPart({ attempts: [aBuildAttempt()] })] }));
    const input = await screen.findByLabelText("Confirmed usable");
    fireEvent.change(input, { target: { value: "3" } });
    app.route({
      "GET /api/v1/multipart-builds/1": json(
        aBuild({
          version: 1,
          parts: [aBuildPart({ attempts: [aBuildAttempt({ version: 1, valid_units: 2 })] })],
        }),
      ),
    });

    await userEvent.click(screen.getByRole("button", { name: "Refresh" }));

    await waitFor(() => expect(screen.getByLabelText("Confirmed usable")).toHaveValue(3));
    expect(await screen.findByRole("button", { name: "Review latest version" })).toBeVisible();
    expect(screen.getByRole("button", { name: "Correct result" })).toBeDisabled();
  });

  it("confirms a reviewed result against its new base over plain HTTP", async () => {
    vi.stubGlobal("crypto", { getRandomValues: crypto.getRandomValues.bind(crypto) });
    const app = renderBuild(aBuild({ parts: [aBuildPart({ attempts: [aBuildAttempt()] })] }));
    fireEvent.change(await screen.findByLabelText("Confirmed usable"), { target: { value: "3" } });
    app.route({
      "GET /api/v1/multipart-builds/1": json(
        aBuild({
          version: 1,
          parts: [aBuildPart({ attempts: [aBuildAttempt({ version: 1, valid_units: 2 })] })],
        }),
      ),
      "POST /api/v1/multipart-builds/1/attempts/1/confirm": json(
        aBuild({
          version: 2,
          parts: [
            aBuildPart({
              valid_units: 3,
              missing_units: 1,
              attempts: [aBuildAttempt({ version: 2, valid_units: 3 })],
            }),
          ],
        }),
      ),
    });
    await userEvent.click(screen.getByRole("button", { name: "Refresh" }));

    await userEvent.click(await screen.findByRole("button", { name: "Review latest version" }));
    await userEvent.click(screen.getByRole("button", { name: "Correct result" }));

    expect(await screen.findByText("1 missing")).toBeVisible();
    expect(JSON.parse(app.requestsWithMethod("POST")[0].body)).toMatchObject({
      version: 1,
      valid_units: 3,
      idempotency_key: expect.stringMatching(/^[a-f0-9]{32}$/),
    });
  });

  it("keeps a confirmed build after an obsolete read", async () => {
    const app = renderBuild(aBuild(), {
      "POST /api/v1/multipart-builds/1/parts/1/queue": json(
        aBuild({ version: 1, parts: [aBuildPart({ active_units: 4, unreserved_units: 0 })] }),
      ),
    });
    await screen.findByRole("button", { name: "Queue pieces" });
    const pending = Promise.withResolvers<Response>();
    app.route({ "GET /api/v1/multipart-builds/1": () => pending.promise });
    await userEvent.click(screen.getByRole("button", { name: "Refresh" }));
    await userEvent.click(screen.getByRole("button", { name: "Queue pieces" }));
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Queue pieces" })).toBeDisabled(),
    );

    await act(async () => pending.resolve(json(aBuild())));

    expect(screen.getByRole("button", { name: "Queue pieces" })).toBeDisabled();
    expect(app.requestsWithMethod("POST")).toHaveLength(1);
  });

  it("keeps confirmed progress when a later read is older", async () => {
    const app = renderBuild(aBuild(), {
      "POST /api/v1/multipart-builds/1/parts/1/queue": json(
        aBuild({ version: 2, parts: [aBuildPart({ active_units: 4, unreserved_units: 0 })] }),
      ),
    });
    await userEvent.click(await screen.findByRole("button", { name: "Queue pieces" }));
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Queue pieces" })).toBeDisabled(),
    );
    app.route({ "GET /api/v1/multipart-builds/1": json(aBuild({ version: 1 })) });

    await userEvent.click(screen.getByRole("button", { name: "Refresh" }));

    expect(screen.getByRole("button", { name: "Queue pieces" })).toBeDisabled();
    expect(app.requestsWithMethod("POST")).toHaveLength(1);
  });

  it("rejects a receipt for another build", async () => {
    renderBuild(aBuild(), {
      "POST /api/v1/multipart-builds/1/parts/1/queue": json(
        aBuild({ id: 2, name: "Wrong build", version: 1 }),
      ),
    });

    await userEvent.click(await screen.findByRole("button", { name: "Queue pieces" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("could not be completed");
    expect(screen.getByRole("heading", { name: "Kitchen table" })).toBeVisible();
    expect(screen.queryByRole("heading", { name: "Wrong build" })).not.toBeInTheDocument();
  });

  it("keeps a result receipt key after an uncertain response", async () => {
    const app = renderBuild(aBuild({ parts: [aBuildPart({ attempts: [aBuildAttempt()] })] }), {
      "POST /api/v1/multipart-builds/1/attempts/1/confirm": () =>
        Promise.reject(new TypeError("Failed to fetch")),
    });
    fireEvent.change(await screen.findByLabelText("Confirmed usable"), { target: { value: "3" } });
    await userEvent.click(screen.getByRole("button", { name: "Confirm result" }));
    await screen.findByRole("alert");
    expect(app.requestsWithMethod("POST")).toHaveLength(1);
    app.route({
      "POST /api/v1/multipart-builds/1/attempts/1/confirm": json(
        aBuild({
          version: 1,
          parts: [
            aBuildPart({
              valid_units: 3,
              missing_units: 1,
              attempts: [aBuildAttempt({ version: 1, valid_units: 3 })],
            }),
          ],
        }),
      ),
    });

    await userEvent.click(screen.getByRole("button", { name: "Confirm result" }));

    expect(await screen.findByText("1 missing")).toBeVisible();
    const posts = app.requestsWithMethod("POST");
    expect(posts).toHaveLength(2);
    expect(JSON.parse(posts[1].body)).toEqual(JSON.parse(posts[0].body));
  });

  it("keeps a transiently unavailable build recoverable", async () => {
    const app = renderBuild();
    await screen.findByRole("heading", { name: "Kitchen table" });
    app.route({ "GET /api/v1/multipart-builds/1": json({ detail: "unreachable" }, 503) });
    await userEvent.click(screen.getByRole("button", { name: "Refresh" }));
    await screen.findByRole("alert");
    expect(screen.getByRole("heading", { name: "Kitchen table" })).toBeVisible();
    app.route({
      "GET /api/v1/multipart-builds/1": json(aBuild({ version: 1, name: "Recovered build" })),
    });

    await userEvent.click(screen.getByRole("button", { name: "Refresh" }));

    expect(await screen.findByRole("heading", { name: "Recovered build" })).toBeVisible();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("pauses manufacturing observation while hidden", async () => {
    vi.useFakeTimers();
    const app = renderBuild();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10);
    });
    expect(screen.getByRole("heading", { name: "Kitchen table" })).toBeVisible();
    app.route({
      "GET /api/v1/multipart-builds/1": json(aBuild({ version: 1, name: "Updated build" })),
    });
    const reads = () =>
      app.requestsWithMethod("GET").filter((r) => r.url.endsWith("multipart-builds/1"));
    const before = reads().length;
    act(() => focusManager.setFocused(false));

    await act(async () => {
      await vi.advanceTimersByTimeAsync(10_100);
    });

    expect(reads()).toHaveLength(before);
    act(() => focusManager.setFocused(true));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5_100);
    });
    expect(screen.getByRole("heading", { name: "Updated build" })).toBeVisible();
  });

  it("stops automatic reads after manufacturing access denial", async () => {
    vi.useFakeTimers();
    act(() => focusManager.setFocused(true));
    const app = renderBuild();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10);
    });
    expect(screen.getByRole("heading", { name: "Kitchen table" })).toBeVisible();
    app.route({ "GET /api/v1/multipart-builds/1": json({ detail: "permission_denied" }, 403) });
    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10);
    });
    expect(screen.getByRole("alert")).toBeVisible();
    const reads = () =>
      app.requestsWithMethod("GET").filter((r) => r.url.endsWith("multipart-builds/1"));
    const before = reads().length;

    await act(async () => {
      await vi.advanceTimersByTimeAsync(10_100);
    });

    expect(reads()).toHaveLength(before);
    expect(screen.getByRole("button", { name: "Refresh" })).toBeEnabled();
  });

  it("rejects a retired manufacturing gesture", async () => {
    const app = renderBuild(aBuild(), {
      "POST /api/v1/multipart-builds/1/parts/1/queue": json(aBuild({ version: 1 })),
    });
    const gesture = await screen.findByRole("button", { name: "Queue pieces" });
    act(() => storeLogin("", { id: 90, username: "replacement", email: null, is_superuser: true }));

    await userEvent.click(gesture);

    expect(app.requestsWithMethod("POST")).toEqual([]);
    expect(screen.queryByRole("heading", { name: "Kitchen table" })).not.toBeInTheDocument();
  });

  it("shows one missing piece after three confirmed legs", async () => {
    renderBuild(
      aBuild({ parts: [aBuildPart({ valid_units: 3, missing_units: 1, unreserved_units: 1 })] }),
    );
    expect(await screen.findByText("1 missing")).toBeVisible();
  });
  it("keeps a draft without a revision out of the queue", async () => {
    renderBuild(aBuild({ parts: [aBuildPart({ revision_id: null, queueable: false })] }));
    expect(await screen.findByRole("button", { name: "Queue pieces" })).toBeDisabled();
  });
  it("reserves active units when proposing more work", async () => {
    renderBuild(aBuild({ parts: [aBuildPart({ active_units: 4, unreserved_units: 0 })] }));
    expect(await screen.findByRole("button", { name: "Queue pieces" })).toBeDisabled();
    expect(screen.getByText("4 missing")).toBeVisible();
  });
  it("requires explicit acceptance of extra pieces", async () => {
    renderBuild();
    const user = userEvent.setup();
    const units = await screen.findByLabelText("Pieces produced by this file");
    await user.clear(units);
    await user.type(units, "3");
    expect(screen.getByRole("button", { name: "Queue pieces" })).toBeDisabled();
    await user.click(screen.getByRole("checkbox", { name: /I confirm 2 extra pieces/ }));
    expect(screen.getByRole("button", { name: "Queue pieces" })).toBeEnabled();
  });
  it("proposes zero valid pieces for a failed job", async () => {
    renderBuild(
      aBuild({
        parts: [
          aBuildPart({ attempts: [aBuildAttempt()], unreviewed_units: 4, unreserved_units: 0 }),
        ],
      }),
    );
    expect(await screen.findByLabelText("Confirmed usable")).toHaveValue(0);
    expect(within(screen.getByRole("form", { name: "Job #1" })).getByText("Failed")).toBeVisible();
  });
  it("proposes all planned pieces after a completed job", async () => {
    renderBuild(
      aBuild({
        parts: [
          aBuildPart({
            attempts: [aBuildAttempt({ state: "completed", suggested_valid_units: 4 })],
            unreviewed_units: 4,
            unreserved_units: 0,
          }),
        ],
      }),
    );
    expect(await screen.findByLabelText("Confirmed usable")).toHaveValue(4);
  });
  it("confirms the suggested count over plain HTTP", async () => {
    vi.stubGlobal("crypto", { getRandomValues: crypto.getRandomValues.bind(crypto) });
    const attempt = aBuildAttempt({ state: "completed", suggested_valid_units: 4 });
    const app = renderBuild(aBuild({ parts: [aBuildPart({ attempts: [attempt] })] }), {
      "POST /api/v1/multipart-builds/1/attempts/1/confirm": json(
        aBuild({
          version: 1,
          parts: [
            aBuildPart({
              valid_units: 4,
              missing_units: 0,
              attempts: [{ ...attempt, valid_units: 4, version: 1 }],
            }),
          ],
        }),
      ),
    });

    await userEvent.click(await screen.findByRole("button", { name: "Confirm result" }));

    expect(await screen.findByRole("button", { name: "Correct result" })).toBeVisible();
    expect(JSON.parse(app.requestsWithMethod("POST")[0].body)).toMatchObject({
      valid_units: 4,
      idempotency_key: expect.stringMatching(/^[a-f0-9]{32}$/),
    });
  });
  it("confirms a partial result through the versioned API", async () => {
    const updated: MultipartBuild = aBuild({
      version: 1,
      parts: [
        aBuildPart({
          valid_units: 3,
          missing_units: 1,
          unreserved_units: 1,
          attempts: [aBuildAttempt({ valid_units: 3, version: 1 })],
        }),
      ],
    });
    const app = renderBuild(
      aBuild({
        parts: [
          aBuildPart({ attempts: [aBuildAttempt()], unreviewed_units: 4, unreserved_units: 0 }),
        ],
      }),
      {
        "POST /api/v1/multipart-builds/1/attempts/1/confirm": json(updated),
      },
    );
    const user = userEvent.setup();
    const input = await screen.findByLabelText("Confirmed usable");
    await user.clear(input);
    await user.type(input, "3");
    await user.click(screen.getByRole("button", { name: "Confirm result" }));
    expect(await screen.findByText("1 missing")).toBeVisible();
    const request = app.requests().find((item) => item.method === "POST");
    expect(JSON.parse(request?.body ?? "{}")).toMatchObject({
      version: 0,
      valid_units: 3,
      idempotency_key: expect.any(String),
    });
  });
  it("shows a concurrency conflict without losing the entered result", async () => {
    renderBuild(
      aBuild({
        parts: [
          aBuildPart({ attempts: [aBuildAttempt()], unreviewed_units: 4, unreserved_units: 0 }),
        ],
      }),
      {
        "POST /api/v1/multipart-builds/1/attempts/1/confirm": json(
          { detail: "build_result_version_conflict" },
          409,
        ),
      },
    );
    const user = userEvent.setup();
    const input = await screen.findByLabelText("Confirmed usable");
    await user.clear(input);
    await user.type(input, "3");
    await user.click(screen.getByRole("button", { name: "Confirm result" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("This build changed");
    expect(input).toHaveValue(3);
  });
  it("keeps view-only users from confirming a result", async () => {
    renderBuild(
      aBuild({
        effective_role: "view",
        parts: [
          aBuildPart({ attempts: [aBuildAttempt()], unreviewed_units: 4, unreserved_units: 0 }),
        ],
      }),
    );
    expect(await screen.findByRole("button", { name: "Confirm result" })).toBeDisabled();
  });
  it("keeps archived history read-only", async () => {
    renderBuild(aBuild({ archived_at: "2026-01-01T00:00:00Z" }));
    expect(await screen.findByText("Archived build")).toBeVisible();
    expect(screen.getByRole("button", { name: "Queue pieces" })).toBeDisabled();
  });
  it("lists saved builds", async () => {
    renderApp(<MultipartBuildsPage />, {
      at: "/builds",
      routePath: "/builds",
      auth: adminSession(),
      routes: {
        "GET /api/v1/multipart-builds": json([aBuild()]),
      },
    });
    expect(await screen.findByRole("link", { name: "Kitchen table" })).toHaveAttribute(
      "href",
      "/builds/1",
    );
  });
  it.each([
    {
      label: "empty",
      history: [],
      help: "A build tracks the pieces of a multipart set.",
    },
    {
      label: "populated",
      history: [aBuild()],
      help: "Open a multipart set, then choose Create build to plan its pieces.",
    },
  ])("offers a multipart selection entry from $label build history", async ({ history, help }) => {
    renderApp(<MultipartBuildsPage />, {
      at: "/builds",
      routePath: "/builds",
      auth: adminSession(),
      routes: { "GET /api/v1/multipart-builds": json(history) },
    });

    expect(await screen.findByRole("link", { name: "Choose a multipart set" })).toHaveAttribute(
      "href",
      "/?type=multipart",
    );
    expect(screen.getByText(help)).toBeVisible();
  });

  it("keeps a selected multipart creation flow focused", async () => {
    renderApp(<MultipartBuildsPage />, {
      at: "/builds?multipart=7",
      routePath: "/builds",
      auth: adminSession(),
      routes: {
        "GET /api/v1/multipart-builds": json([]),
        "GET /api/v1/multipart-models/7": json(aMultipartModel({ id: 7 })),
      },
    });

    expect(await screen.findByRole("heading", { name: "Create build" })).toBeVisible();
    expect(screen.queryByRole("link", { name: "Choose a multipart set" })).not.toBeInTheDocument();
  });

  it("explains when no build history exists", async () => {
    renderApp(<MultipartBuildsPage />, {
      at: "/builds",
      routePath: "/builds",
      auth: adminSession(),
      routes: {
        "GET /api/v1/multipart-builds": json([]),
      },
    });
    await waitFor(() => expect(screen.getByText(/No builds yet/)).toBeVisible());
    expect(screen.getAllByRole("link", { name: "Choose a multipart set" })).toHaveLength(1);
  });
  it("queues the proposed physical pieces through the shared routing contract", async () => {
    const app = renderBuild(aBuild(), {
      "POST /api/v1/multipart-builds/1/parts/1/queue": json(
        aBuild({ version: 1, parts: [aBuildPart({ active_units: 4, unreserved_units: 0 })] }),
      ),
    });
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Queue pieces" }));
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Queue pieces" })).toBeDisabled(),
    );
    expect(JSON.parse(app.requestsWithMethod("POST")[0].body)).toMatchObject({
      version: 0,
      units_per_job: 1,
      job_count: 4,
      confirm_excess: false,
      routing: { strategy: "least_busy" },
    });
  });
  it("changes the revision for future jobs", async () => {
    const app = renderBuild(aBuild(), {
      "GET /api/v1/models/1": json(
        aModel({ files: [aRevision(), aRevision({ id: 2, version: 2 })] }),
      ),
      "PATCH /api/v1/multipart-builds/1/parts/1": json(
        aBuild({ version: 1, parts: [aBuildPart({ revision_id: 2 })] }),
      ),
    });
    const user = userEvent.setup();
    await screen.findByRole("option", { name: /v2/ });
    await user.selectOptions(screen.getByLabelText("Revision for the next jobs"), "2");
    await waitFor(() =>
      expect(screen.getByLabelText("Revision for the next jobs")).toHaveValue("2"),
    );
    await waitFor(() => expect(app.requestsWithMethod("PATCH")).toHaveLength(1));
    expect(JSON.parse(app.requestsWithMethod("PATCH")[0].body)).toEqual({
      version: 0,
      revision_id: 2,
    });
  });
  it("archives completed history without deleting its results", async () => {
    renderBuild(aBuild({ completed: true }), {
      "PATCH /api/v1/multipart-builds/1/archive": json(
        aBuild({ version: 1, archived_at: "2026-01-01T00:00:00Z" }),
      ),
    });
    const user = userEvent.setup();
    await screen.findByText("All required pieces confirmed");
    await user.click(screen.getByRole("button", { name: "Archive history" }));
    expect(await screen.findByText("Archived build")).toBeVisible();
  });
  it("restores archived history for another explicit edit", async () => {
    renderBuild(aBuild({ archived_at: "2026-01-01T00:00:00Z" }), {
      "PATCH /api/v1/multipart-builds/1/archive": json(aBuild({ version: 1 })),
    });
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Restore from archive" }));
    await waitFor(() => expect(screen.queryByText("Archived build")).not.toBeInTheDocument());
    expect(screen.getByRole("button", { name: "Queue pieces" })).toBeEnabled();
  });
  it("retains a duplicate's name when saving fails", async () => {
    renderBuild(aBuild(), {
      "POST /api/v1/multipart-builds/1/duplicate": json({ detail: "unavailable" }, 503),
    });
    const user = userEvent.setup();
    const name = await screen.findByLabelText("Name for the new build");
    await user.type(name, "Second table");
    await user.click(screen.getByRole("button", { name: "Duplicate build" }));
    expect(await screen.findByRole("alert")).toBeVisible();
    expect(name).toHaveValue("Second table");
  });
  it.each([
    ["printer_permission_denied", "You do not have permission"],
    ["build_revision_required", "Select an available G-code Revision"],
    ["build_excess_confirmation_required", "Review and confirm the extra pieces"],
    ["batch_quantity_exceeds_limit", "This exceeds the queue limit"],
    ["unexpected_failure", "The action could not be completed"],
  ])("explains a rejected queue operation (%s)", async (detail, copy) => {
    renderBuild(aBuild(), {
      "POST /api/v1/multipart-builds/1/parts/1/queue": json({ detail }, 400),
    });
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Queue pieces" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(copy);
  });
  it.each(["cancelled", "unavailable"] as const)(
    "retains the job identity when its state is %s",
    async (state) => {
      renderBuild(aBuild({ parts: [aBuildPart({ attempts: [aBuildAttempt({ state })] })] }));
      expect(await screen.findByRole("form", { name: "Job #1" })).toBeVisible();
      expect(screen.getByLabelText("Confirmed usable")).toHaveValue(0);
    },
  );
  it("keeps active output unavailable for confirmation", async () => {
    renderBuild(
      aBuild({ parts: [aBuildPart({ attempts: [aBuildAttempt({ state: "printing" })] })] }),
    );
    expect(await screen.findByRole("form", { name: "Job #1" })).toBeVisible();
    expect(screen.queryByLabelText("Confirmed usable")).not.toBeInTheDocument();
  });
  it("offers archived history as an explicit list filter", async () => {
    const app = renderApp(<MultipartBuildsPage />, {
      at: "/builds",
      routePath: "/builds",
      auth: adminSession(),
      routes: { "GET /api/v1/multipart-builds": json([]) },
    });
    const user = userEvent.setup();
    await screen.findByText(/No builds yet/);
    await user.click(screen.getByRole("checkbox"));
    await waitFor(() =>
      expect(app.requests().some((request) => request.url.includes("archived=true"))).toBe(true),
    );
  });
});

describe("Manufacturing discovery", () => {
  function renderList(extra: RouteTable = {}, at = "/builds?multipart=7") {
    return renderApp(<MultipartBuildsPage />, {
      at,
      routePath: "/builds/{-$id}",
      auth: adminSession(),
      routes: {
        "GET /api/v1/multipart-builds": json([]),
        "GET /api/v1/multipart-models/7": json(aMultipartModel()),
        "GET /api/v1/multipart-builds/2": json(aBuild({ id: 2, name: "Second table" })),
        "GET /api/v1/printers": json([]),
        "GET /api/v1/models/1": json(aModel({ files: [aRevision()] })),
        ...extra,
      },
    });
  }

  it("shows source context while planning a build", async () => {
    renderList();
    await screen.findByRole("link", { name: "Table" });
    expect(screen.getByRole("region", { name: "Source multipart set" })).toHaveTextContent("Table");
    expect(screen.getByRole("link", { name: "Back to multipart set" })).toHaveAttribute(
      "href",
      "/multipart-models/7",
    );
    expect(screen.getByRole("link", { name: "Cancel" })).toHaveAttribute(
      "href",
      "/multipart-models/7",
    );
  });
  it("omits pagination for empty build history", async () => {
    renderList({}, "/builds");
    await screen.findByText(/No builds yet/);
    expect(screen.queryByRole("button", { name: "Previous" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Next" })).not.toBeInTheDocument();
  });
  it("disables build creation while its composition is loading", async () => {
    const pending = Promise.withResolvers<Response>();
    renderList({ "GET /api/v1/multipart-models/7": () => pending.promise });
    expect(screen.getByRole("button", { name: "Create build" })).toBeDisabled();
    await act(async () => pending.resolve(json(aMultipartModel())));
    await waitFor(() => expect(screen.getByRole("button", { name: "Create build" })).toBeEnabled());
  });
  it("disables build creation for a read-only composition", async () => {
    renderList({
      "GET /api/v1/multipart-models/7": json(aMultipartModel({ effective_role: "view" })),
    });
    await screen.findByDisplayValue("Table");
    expect(screen.getByRole("button", { name: "Create build" })).toBeDisabled();
  });
  it("keeps the selected build history after an older page resolves", async () => {
    const pending = Promise.withResolvers<Response>();
    renderList(
      {
        "GET /api/v1/multipart-builds?include_archived=false&offset=0&limit=50": () =>
          pending.promise,
        "GET /api/v1/multipart-builds?include_archived=true&offset=0&limit=50": json([
          aBuild({ id: 2, name: "Archived table", archived_at: "2026-01-01T00:00:00Z" }),
        ]),
      },
      "/builds",
    );
    await userEvent.click(screen.getByRole("checkbox"));
    await screen.findByRole("link", { name: "Archived table" });

    await act(async () => pending.resolve(json([aBuild({ name: "Obsolete table" })])));

    expect(screen.getByRole("link", { name: "Archived table" })).toBeVisible();
    expect(screen.queryByRole("link", { name: "Obsolete table" })).not.toBeInTheDocument();
  });

  it("removes denied build history from the current view", async () => {
    const app = renderList({ "GET /api/v1/multipart-builds": json([aBuild()]) }, "/builds");
    await screen.findByRole("link", { name: "Kitchen table" });
    app.route({ "GET /api/v1/multipart-builds": json({ detail: "permission_denied" }, 403) });

    await userEvent.click(screen.getByRole("button", { name: "Refresh" }));

    await screen.findByRole("alert");
    expect(screen.queryByRole("link", { name: "Kitchen table" })).not.toBeInTheDocument();
    expect(screen.queryByText(/No builds yet/)).not.toBeInTheDocument();
  });

  it("distinguishes failed build history from empty history", async () => {
    renderList({ "GET /api/v1/multipart-builds": json({ detail: "unavailable" }, 503) }, "/builds");

    await screen.findByRole("alert");

    expect(screen.queryByText(/No builds yet/)).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Refresh" })).toBeEnabled();
  });

  it("preserves a creation name while composition arrives", async () => {
    const pending = Promise.withResolvers<Response>();
    renderList({ "GET /api/v1/multipart-models/7": () => pending.promise });
    fireEvent.change(screen.getByLabelText("Build name"), { target: { value: "My chosen build" } });

    await act(async () => pending.resolve(json(aMultipartModel({ name: "Remote default" }))));

    expect(screen.getByLabelText("Build name")).toHaveValue("My chosen build");
  });

  it("retires creation feedback with its composition route", async () => {
    const pending = Promise.withResolvers<Response>();
    const app = renderApp(
      <>
        <Link href="/builds?multipart=8">Other composition</Link>
        <MultipartBuildsPage />
      </>,
      {
        at: "/builds?multipart=7",
        routePath: "/builds/{-$id}",
        auth: adminSession(),
        routes: {
          "GET /api/v1/multipart-builds": json([]),
          "GET /api/v1/multipart-models/7": json(aMultipartModel()),
          "GET /api/v1/multipart-models/8": json(aMultipartModel({ id: 8, name: "Chair" })),
          "POST /api/v1/multipart-builds": () => pending.promise,
          "GET /api/v1/multipart-builds/2": json(aBuild({ id: 2, name: "Obsolete creation" })),
          "GET /api/v1/printers": json([]),
          "GET /api/v1/models/1": json(aModel({ files: [aRevision()] })),
        },
      },
    );
    await screen.findByDisplayValue("Table");
    await userEvent.click(screen.getByRole("button", { name: "Create build" }));
    await waitFor(() => expect(app.requestsWithMethod("POST")).toHaveLength(1));
    await userEvent.click(screen.getByRole("link", { name: "Other composition" }));
    fireEvent.change(screen.getByLabelText("Build name"), { target: { value: "New chair draft" } });

    await act(async () => pending.resolve(json(aBuild({ id: 2, name: "Obsolete creation" }))));

    expect(screen.getByLabelText("Build name")).toHaveValue("New chair draft");
    expect(screen.queryByRole("heading", { name: "Obsolete creation" })).not.toBeInTheDocument();
  });

  it("hides a denied creation composition", async () => {
    const app = renderList();
    await screen.findByDisplayValue("Table");
    app.route({ "GET /api/v1/multipart-models/7": json({ detail: "permission_denied" }, 403) });

    await userEvent.click(screen.getByRole("button", { name: "Refresh" }));

    await screen.findByRole("alert");
    expect(screen.queryByLabelText("Build name")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Create build" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Refresh" })).toBeEnabled();
  });

  it("creates a named manufacturing run with the requested object count", async () => {
    const app = renderList({ "POST /api/v1/multipart-builds": json(aBuild({ id: 2 })) });
    const user = userEvent.setup();
    const name = await screen.findByDisplayValue("Table");
    await user.clear(name);
    await user.type(name, "Second table");
    fireEvent.change(screen.getByLabelText("Number of objects"), { target: { value: "2" } });
    await user.click(screen.getByRole("button", { name: "Create build" }));
    expect(await screen.findByRole("heading", { name: "Second table" })).toBeVisible();
    expect(JSON.parse(app.requestsWithMethod("POST")[0].body ?? "{}")).toEqual({
      name: "Second table",
      object_quantity: 2,
      multipart_model_id: 7,
    });
  });
  it("retains the creation draft after the API refuses it", async () => {
    renderList({ "POST /api/v1/multipart-builds": json({ detail: "permission_denied" }, 403) });
    const user = userEvent.setup();
    await screen.findByDisplayValue("Table");
    await user.click(screen.getByRole("button", { name: "Create build" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("You do not have permission");
    expect(screen.getByLabelText("Build name")).toHaveValue("Table");
  });
  it("explains an inaccessible composition", async () => {
    renderList({ "GET /api/v1/multipart-models/7": json({ detail: "permission_denied" }, 403) });
    expect(await screen.findByRole("alert")).toHaveTextContent("You do not have permission");
  });
  it("reports failure when refreshing the history list", async () => {
    const app = renderList({}, "/builds");
    await screen.findByText(/No builds yet/);
    app.route({ "GET /api/v1/multipart-builds": json({ detail: "unreachable" }, 503) });
    await userEvent.setup().click(screen.getByRole("button", { name: "Refresh" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("could not be completed");
  });
  it("pages through history without dropping the archive filter", async () => {
    const app = renderList(
      {
        "GET /api/v1/multipart-builds": json(
          Array.from({ length: 50 }, (_, id) =>
            aBuild({ id: id + 1, name: `Table ${id + 1}`, completed: id === 0 }),
          ),
        ),
      },
      "/builds",
    );
    const user = userEvent.setup();
    expect(await screen.findByRole("link", { name: "Table 1" })).toHaveAttribute(
      "href",
      "/builds/1",
    );
    expect(screen.getByText(/All required pieces confirmed/)).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Next" }));
    await waitFor(() => expect(app.requests().at(-1)?.url).toContain("offset=50"));
    await user.click(screen.getByRole("button", { name: "Previous" }));
    await waitFor(() => expect(app.requests().at(-1)?.url).toContain("offset=0"));
  });
  it("reports the initial list failure", async () => {
    renderList({ "GET /api/v1/multipart-builds": json({ detail: "unreachable" }, 503) }, "/builds");
    expect(await screen.findByRole("alert")).toHaveTextContent("could not be completed");
  });
  it("reports the initial detail failure", async () => {
    renderBuild(aBuild(), {
      "GET /api/v1/multipart-builds/1": json({ detail: "permission_denied" }, 403),
    });
    expect(await screen.findByRole("alert")).toHaveTextContent("You do not have permission");
  });
  it("refuses to expose revisions when their Model is inaccessible", async () => {
    renderBuild(aBuild(), { "GET /api/v1/models/1": json({ detail: "permission_denied" }, 403) });
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Select an available G-code Revision",
    );
    expect(screen.getByLabelText("Revision for the next jobs")).toBeDisabled();
  });
  it("offers only permitted dispatch destinations for build parts", async () => {
    const access = printerAccess({
      role: "view",
      can_print: false,
      can_control: false,
      can_admin: false,
    });
    renderBuild(aBuild(), {
      "GET /api/v1/printers": json([
        aPrinter(),
        aFlashforgePrinter({ id: 2 }),
        aPrinter({ id: 3, name: "Restricted", access }),
      ]),
    });

    expect(await screen.findByRole("option", { name: "Voron" })).toBeVisible();
    expect(screen.queryByRole("option", { name: "AD5X" })).toBeNull();
    expect(screen.queryByRole("option", { name: "Restricted" })).toBeNull();
  });

  it("blocks a build destination that became a monitor during editing", async () => {
    const app = renderBuild(aBuild(), {
      "GET /api/v1/printers": json([aPrinter(), aPrinter({ id: 2, name: "Spare" })]),
    });
    const user = userEvent.setup();
    await user.selectOptions(
      await screen.findByLabelText("Printer"),
      await screen.findByRole("option", { name: "Voron" }),
    );
    app.route({
      "GET /api/v1/printers": json([aFlashforgePrinter(), aPrinter({ id: 2, name: "Spare" })]),
    });

    await user.click(screen.getByRole("button", { name: "Refresh" }));

    await waitFor(() => expect(screen.queryByRole("option", { name: "Voron" })).toBeNull());
    expect(screen.getByRole("button", { name: "Queue pieces" })).toBeDisabled();
    await user.selectOptions(screen.getByLabelText("Printer"), "2");
    expect(screen.getByRole("button", { name: "Queue pieces" })).toBeEnabled();
  });

  it.each([
    ["the queue's choice", ""],
    ["a chosen printer", "5"],
  ])("asks before %s takes a file that failed on another printer", async (_what, chosen) => {
    const app = renderBuild(aBuild(), {
      "GET /api/v1/printers": json([aPrinter({ id: 5, name: "Workshop" })]),
      "GET /api/v1/fleet/failed-destination": json({ printer: { id: 7, name: "Neptune 4" } }),
      "POST /api/v1/multipart-builds/1/parts/1/queue": json(aBuild({ version: 1 })),
    });
    const user = userEvent.setup();
    await screen.findByText("The last print of this file failed on Neptune 4.");
    await screen.findByRole("option", { name: "Workshop" });
    await user.selectOptions(screen.getByLabelText("Printer"), chosen);
    await user.click(screen.getByRole("button", { name: "Queue pieces" }));

    const review = within(await screen.findByRole("dialog", { name: "Use another printer?" }));
    expect(app.requestsWithMethod("POST")).toHaveLength(0);
    await user.click(review.getByRole("button", { name: "Use this printer" }));

    await waitFor(() => expect(app.requestsWithMethod("POST")).toHaveLength(1));
  });

  it("queues a manual printer with an explicit job count", async () => {
    const app = renderBuild(aBuild(), {
      "GET /api/v1/printers": json([aPrinter({ id: 5, name: "Workshop" })]),
      "POST /api/v1/multipart-builds/1/parts/1/queue": json(aBuild({ version: 1 })),
    });
    const user = userEvent.setup();
    await screen.findByRole("option", { name: "Workshop" });
    await user.selectOptions(screen.getByLabelText("Printer"), "5");
    fireEvent.change(screen.getByLabelText("Print jobs to queue"), { target: { value: "2" } });
    await user.click(screen.getByRole("button", { name: "Queue pieces" }));
    await waitFor(() => expect(app.requestsWithMethod("POST")).toHaveLength(1));
    expect(JSON.parse(app.requestsWithMethod("POST")[0].body ?? "{}")).toMatchObject({
      job_count: 2,
      routing: { strategy: "manual", printer_id: 5 },
    });
  });
});

describe("Manufacturing plan", () => {
  const neptune = aPrinter({ id: 7, name: "Neptune 4" });
  const plan = {
    units_per_job: 4,
    job_count: 2,
    remaining_units: 6,
    revision_id: 1,
    strategy: "manual" as const,
    printer_id: 7,
    target_group: null,
    changes: [],
  };
  const sixPieces = (override = {}) =>
    aBuildPart({
      required_units: 6,
      missing_units: 6,
      unreserved_units: 6,
      plan,
      ...override,
    });

  it("reopens a saved plan as it was left", async () => {
    renderBuild(aBuild({ parts: [sixPieces()] }), { "GET /api/v1/printers": json([neptune]) });

    await screen.findByRole("option", { name: "Neptune 4" });

    expect(screen.getByLabelText("Pieces produced by this file")).toHaveValue(4);
    expect(screen.getByLabelText("Print jobs to queue")).toHaveValue(2);
    expect(screen.getByLabelText("Printer")).toHaveValue("7");
    expect(screen.getByRole("checkbox", { name: /I confirm 2 extra pieces/ })).not.toBeChecked();
  });

  it("saves the plan without queueing it", async () => {
    const app = renderBuild(aBuild({ parts: [sixPieces({ plan: null })] }), {
      "GET /api/v1/printers": json([neptune]),
      "PUT /api/v1/multipart-builds/1/parts/1/plan": json(
        aBuild({ version: 1, parts: [sixPieces()] }),
      ),
    });
    const user = userEvent.setup();
    await screen.findByRole("option", { name: "Neptune 4" });
    fireEvent.change(screen.getByLabelText("Pieces produced by this file"), {
      target: { value: "4" },
    });
    await user.selectOptions(screen.getByLabelText("Printer"), "7");

    await user.click(screen.getByRole("button", { name: "Save plan" }));

    await waitFor(() => expect(screen.getByRole("button", { name: "Save plan" })).toBeDisabled());
    expect(JSON.parse(app.requestsWithMethod("PUT")[0].body)).toEqual({
      version: 0,
      units_per_job: 4,
      job_count: 2,
      strategy: "manual",
      printer_id: 7,
    });
    expect(app.requestsWithMethod("POST")).toHaveLength(0);
  });

  it("recalculates the runs once the pieces left have changed", async () => {
    renderBuild(
      aBuild({
        parts: [
          sixPieces({
            active_units: 4,
            unreserved_units: 2,
            plan: { ...plan, changes: ["remaining"] },
          }),
        ],
      }),
    );

    expect(await screen.findByLabelText("Print jobs to queue")).toHaveValue(1);
    expect(screen.getByText(/saved with 6 pieces left to queue/)).toBeVisible();
  });

  describe("with every piece already in a job", () => {
    const renderQueued = () =>
      renderBuild(
        aBuild({
          parts: [
            sixPieces({
              active_units: 6,
              unreserved_units: 0,
              plan: {
                ...plan,
                units_per_job: 1,
                job_count: 6,
                remaining_units: 0,
                strategy: "least_busy",
                printer_id: null,
                target_group: "F31-B",
              },
            }),
          ],
        }),
        { "GET /api/v1/printers": json([aPrinter({ id: 7, name: "Neptune 4", group: "F31-B" })]) },
      );

    it("asks for no extra pieces", async () => {
      renderQueued();

      await screen.findByRole("option", { name: "F31-B" });

      expect(screen.queryByRole("checkbox", { name: /extra piece/ })).not.toBeInTheDocument();
      expect(screen.getByLabelText("Printer")).toHaveDisplayValue("F31-B");
      expect(screen.getByRole("button", { name: "Queue pieces" })).toBeDisabled();
      expect(screen.getByRole("button", { name: "Save plan" })).toBeDisabled();
    });

    it("sends nothing when the form is submitted", async () => {
      const app = renderQueued();
      const group = await screen.findByRole("option", { name: "F31-B" });

      fireEvent.submit(group.closest("form")!);
      await act(async () => {});

      expect(app.requestsWithMethod("POST")).toHaveLength(0);
      expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    });
  });

  it("asks to check the pieces per file after the revision changes", async () => {
    renderBuild(aBuild({ parts: [sixPieces({ plan: { ...plan, changes: ["revision"] } })] }), {
      "GET /api/v1/printers": json([neptune]),
    });

    expect(await screen.findByText(/revision changed since this plan was saved/i)).toBeVisible();
    await waitFor(() => expect(screen.getByLabelText("Printer")).toHaveValue("7"));
  });

  it("never falls back to automatic routing when the chosen printer is gone", async () => {
    renderBuild(
      aBuild({
        parts: [
          aBuildPart({
            plan: {
              ...plan,
              units_per_job: 1,
              job_count: 4,
              remaining_units: 4,
              printer_id: null,
              changes: ["printer"],
            },
          }),
        ],
      }),
      { "GET /api/v1/printers": json([aPrinter({ id: 8, name: "Neptune 4 Plus" })]) },
    );

    await screen.findByRole("option", { name: "Neptune 4 Plus" });

    expect(screen.getByLabelText("Printer")).toHaveDisplayValue("Select a printer");
    expect(screen.getByRole("button", { name: "Queue pieces" })).toBeDisabled();
  });

  it("queues against the balance on screen", async () => {
    const app = renderBuild(aBuild(), {
      "POST /api/v1/multipart-builds/1/parts/1/queue": json(
        { detail: "build_balance_changed" },
        409,
      ),
    });

    await userEvent.click(await screen.findByRole("button", { name: "Queue pieces" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "The pieces left to queue changed. Review the updated numbers.",
    );
    expect(JSON.parse(app.requestsWithMethod("POST")[0].body)).toMatchObject({
      expected_remaining_units: 4,
    });
  });

  it.each(["7", "1.5", "-1"])(
    "explains the limit when %s of 6 pieces are usable",
    async (typed) => {
      const app = renderBuild(
        aBuild({ parts: [sixPieces({ attempts: [aBuildAttempt({ planned_units: 6 })] })] }),
      );
      fireEvent.change(await screen.findByLabelText("Confirmed usable"), {
        target: { value: typed },
      });

      await userEvent.click(screen.getByRole("button", { name: "Confirm result" }));

      expect(screen.getByRole("alert")).toHaveTextContent("Enter a whole number from 0 to 6.");
      expect(screen.getByLabelText("Confirmed usable")).toHaveFocus();
      expect(app.requestsWithMethod("POST")).toHaveLength(0);
    },
  );
});

describe("Attempt history", () => {
  const p2s = aPrinter({ id: 7, name: "P2S", status: "offline" });
  const renderAttempt = (attempt: Parameters<typeof aBuildAttempt>[0]) =>
    renderBuild(aBuild({ parts: [aBuildPart({ attempts: [aBuildAttempt(attempt)] })] }), {
      "GET /api/v1/printers": json([p2s]),
    });

  it("explains a queued attempt that waits for its printer", async () => {
    renderAttempt({
      job_id: 428,
      historical_job_id: 428,
      state: "queued",
      job: aBuildJob({ blocked_reason: "printer_unavailable" }),
    });

    const attempt = await screen.findByRole("form", { name: "Job #428" });
    expect(await within(attempt).findByText("Waiting for P2S")).toBeVisible();
    expect(within(attempt).getByText("P2S")).toBeVisible();
    expect(within(attempt).queryByText("Active")).not.toBeInTheDocument();
    expect(within(attempt).getByRole("link", { name: "Job #428" })).toHaveAttribute(
      "href",
      "/printers?tab=queue&job=428",
    );
  });

  it("shows an attempt that is printing on its current printer", async () => {
    renderAttempt({ state: "printing", job: aBuildJob({ printer_id: 8, printer_name: "K1" }) });

    const attempt = await screen.findByRole("form", { name: "Job #1" });
    expect(within(attempt).getByText("Printing")).toBeVisible();
    expect(within(attempt).getByText("K1")).toBeVisible();
  });

  it("names the group while no printer has taken the attempt", async () => {
    renderAttempt({
      state: "queued",
      job: aBuildJob({
        printer_id: null,
        printer_name: null,
        target_group: "F31-B",
        blocked_reason: "no_eligible_printer",
      }),
    });

    const attempt = await screen.findByRole("form", { name: "Job #1" });
    expect(within(attempt).getByText("Unassigned · F31-B")).toBeVisible();
    expect(within(attempt).getByText("Waiting for an available printer")).toBeVisible();
  });

  it("explains a failed attempt beside a link to its printer's jobs", async () => {
    renderAttempt({
      job_id: 442,
      historical_job_id: 442,
      state: "failed",
      job: aBuildJob({ error: "Lost communication with MCU 'mcu'" }),
    });

    const attempt = await screen.findByRole("form", { name: "Job #442" });
    expect(within(attempt).getByText("Lost communication with MCU 'mcu'")).toBeVisible();
    expect(await within(attempt).findByRole("link", { name: "Job #442" })).toHaveAttribute(
      "href",
      "/printers/7?tab=jobs&job=442",
    );
  });

  describe("without a recorded reason", () => {
    const missing = "The reason was not received. Check the printer's screen and log.";

    it.each([null, ""])("says that the reason of a failure is missing: %j", async (error) => {
      renderAttempt({ state: "failed", job: aBuildJob({ error }) });

      const attempt = await screen.findByRole("form", { name: "Job #1" });
      expect(within(attempt).getByText("Failed")).toBeVisible();
      expect(within(attempt).getByText(missing)).toBeVisible();
      expect(await within(attempt).findByRole("link", { name: "Job #1" })).toHaveAttribute(
        "href",
        "/printers/7?tab=jobs&job=1",
      );
    });

    it("adds nothing to a failure that has its reason", async () => {
      renderAttempt({ state: "failed", job: aBuildJob({ error: "Nozzle clogged" }) });

      const attempt = await screen.findByRole("form", { name: "Job #1" });
      expect(within(attempt).getByText("Nozzle clogged")).toBeVisible();
      expect(within(attempt).queryByText(missing)).toBeNull();
    });

    it("says nothing about a failure hidden from the reader", async () => {
      renderAttempt({ state: "failed", job: null });

      const attempt = await screen.findByRole("form", { name: "Job #1" });
      expect(within(attempt).getByText("Failed")).toBeVisible();
      expect(within(attempt).queryByText(missing)).toBeNull();
      expect(within(attempt).queryByRole("link")).not.toBeInTheDocument();
    });

    it("says nothing about a print that was cancelled", async () => {
      renderAttempt({ state: "cancelled", job: aBuildJob() });

      const attempt = await screen.findByRole("form", { name: "Job #1" });
      expect(within(attempt).queryByText(missing)).toBeNull();
    });
  });

  it("keeps the phase of an attempt whose printer is hidden from the reader", async () => {
    renderAttempt({ state: "queued", job: null });

    const attempt = await screen.findByRole("form", { name: "Job #1" });
    expect(within(attempt).getByText("Queued")).toBeVisible();
    expect(within(attempt).queryByRole("link")).not.toBeInTheDocument();
  });
});

describe("History of one multipart set", () => {
  const renderHistory = (at: string, extra: RouteTable = {}) =>
    renderApp(<MultipartBuildsPage />, {
      at,
      routePath: "/builds",
      auth: adminSession(),
      routes: {
        "GET /api/v1/multipart-builds": json([aBuild()]),
        "GET /api/v1/multipart-models/7": json(aMultipartModel({ name: "F31 frame" })),
        ...extra,
      },
    });
  const listRequests = (app: ReturnType<typeof renderHistory>) =>
    app
      .requests()
      .map(({ url }) => new URL(url, "http://localhost"))
      .filter(({ pathname }) => pathname === "/api/v1/multipart-builds");

  it.each(["/builds?set=7", "/builds?multipart=7"])("reads only that set from %s", async (at) => {
    const app = renderHistory(at);

    await screen.findByRole("link", { name: "Kitchen table" });

    expect(listRequests(app).map((url) => url.searchParams.get("multipart_model_id"))).toEqual([
      "7",
    ]);
  });

  it("shows which set limits the history", async () => {
    renderHistory("/builds?set=7");

    expect(await screen.findByText("Source multipart set: F31 frame")).toBeVisible();
    expect(screen.getByRole("link", { name: "Clear filters" })).toHaveAttribute("href", "/builds");
    expect(screen.queryByLabelText("Build name")).not.toBeInTheDocument();
  });

  it("omits the advice to open a set from a set's own history", async () => {
    renderHistory("/builds?set=7");

    await screen.findByRole("link", { name: "Kitchen table" });

    expect(screen.queryByText(/^Open a multipart set/)).not.toBeInTheDocument();
  });

  it("shows archived builds beside the active ones", async () => {
    const active = aBuild({ id: 6, name: "Original" });
    const archived = aBuild({ id: 7, name: "Copy", archived_at: "2026-01-01T00:00:00Z" });
    renderHistory("/builds", {
      "GET /api/v1/multipart-builds?include_archived=false&offset=0&limit=50": json([active]),
      "GET /api/v1/multipart-builds?include_archived=true&offset=0&limit=50": json([
        archived,
        active,
      ]),
    });
    await screen.findByRole("link", { name: "Original" });

    await userEvent.click(screen.getByRole("checkbox", { name: "Show archived builds" }));

    expect(await screen.findByRole("link", { name: "Copy" })).toBeVisible();
    expect(screen.getByRole("link", { name: "Original" })).toBeVisible();
  });
});

describe("Saving feedback", () => {
  const confirmPath = "POST /api/v1/multipart-builds/1/attempts/1/confirm";
  const buttonsWithSpinner = () =>
    screen
      .getAllByRole("button")
      .filter((button) => button.textContent !== "Refresh" && button.querySelector("svg"))
      .map((button) => button.textContent);

  it.each([
    {
      label: "confirming a result",
      button: "Confirm result",
      route: confirmPath,
    },
    {
      label: "archiving",
      button: "Archive history",
      route: "PATCH /api/v1/multipart-builds/1/archive",
    },
    {
      label: "duplicating",
      button: "Duplicate build",
      route: "POST /api/v1/multipart-builds/1/duplicate",
    },
    {
      label: "queueing pieces",
      button: "Queue pieces",
      route: "POST /api/v1/multipart-builds/1/parts/1/queue",
    },
    {
      label: "saving the plan",
      button: "Save plan",
      route: "PUT /api/v1/multipart-builds/1/parts/1/plan",
    },
  ])("shows progress only on the action when $label", async ({ button, route }) => {
    const pending = Promise.withResolvers<Response>();
    renderBuild(aBuild({ parts: [aBuildPart({ attempts: [aBuildAttempt()] })] }), {
      [route]: () => pending.promise,
      "GET /api/v1/multipart-builds/2": json(aBuild({ id: 2 })),
    });
    const user = userEvent.setup();
    fireEvent.change(await screen.findByLabelText("Name for the new build"), {
      target: { value: "Copy" },
    });
    await waitFor(() => expect(screen.getByRole("button", { name: button })).toBeEnabled());

    await user.click(screen.getByRole("button", { name: button }));

    await waitFor(() => expect(buttonsWithSpinner()).toEqual([button]));
    await act(async () => pending.resolve(json({ detail: "unavailable" }, 503)));
    await waitFor(() => expect(buttonsWithSpinner()).toEqual([]));
  });

  it("never reports a conflict with the result it is saving", async () => {
    const pending = Promise.withResolvers<Response>();
    const saved = aBuild({
      version: 1,
      parts: [aBuildPart({ attempts: [aBuildAttempt({ version: 1, valid_units: 0 })] })],
    });
    const app = renderBuild(aBuild({ parts: [aBuildPart({ attempts: [aBuildAttempt()] })] }), {
      [confirmPath]: () => pending.promise,
    });
    await userEvent.click(await screen.findByRole("button", { name: "Confirm result" }));
    await waitFor(() => expect(app.requestsWithMethod("POST")).toHaveLength(1));
    app.route({ "GET /api/v1/multipart-builds/1": json(saved) });

    await userEvent.click(screen.getByRole("button", { name: "Refresh" }));

    expect(await screen.findByRole("button", { name: "Correct result" })).toBeDisabled();
    expect(screen.queryByText(/This build changed/)).not.toBeInTheDocument();
    expect(buttonsWithSpinner()).toEqual(["Correct result"]);
    await act(async () => pending.resolve(json(saved)));
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Correct result" })).toBeEnabled(),
    );
    expect(screen.queryByText(/This build changed/)).not.toBeInTheDocument();
  });

  it("reports a real conflict once the save is refused", async () => {
    const app = renderBuild(aBuild({ parts: [aBuildPart({ attempts: [aBuildAttempt()] })] }), {
      [confirmPath]: json({ detail: "build_result_version_conflict" }, 409),
    });
    fireEvent.change(await screen.findByLabelText("Confirmed usable"), { target: { value: "3" } });
    app.route({
      "GET /api/v1/multipart-builds/1": json(
        aBuild({
          version: 1,
          parts: [aBuildPart({ attempts: [aBuildAttempt({ version: 1, valid_units: 2 })] })],
        }),
      ),
    });

    await userEvent.click(screen.getByRole("button", { name: "Confirm result" }));

    expect(await screen.findByRole("button", { name: "Review latest version" })).toBeEnabled();
    expect(screen.getByLabelText("Confirmed usable")).toHaveValue(3);
  });
});

describe("Printer group", () => {
  const printers = json([
    aPrinter({ id: 7, name: "Neptune 4", group: "F31-B" }),
    aPrinter({ id: 8, name: "K1", group: "F31-A" }),
    aPrinter({ id: 9, name: "Loose" }),
  ]);
  const groupPlan = {
    units_per_job: 1,
    job_count: 4,
    remaining_units: 4,
    revision_id: 1,
    strategy: "least_busy" as const,
    printer_id: null,
    target_group: "F31-B",
    changes: [],
  };

  it.each([
    {
      label: "queues",
      button: "Queue pieces",
      method: "POST",
      route: "POST /api/v1/multipart-builds/1/parts/1/queue",
      sent: { routing: { strategy: "least_busy", target_group: "F31-B" } },
    },
    {
      label: "saves the plan for",
      button: "Save plan",
      method: "PUT",
      route: "PUT /api/v1/multipart-builds/1/parts/1/plan",
      sent: { strategy: "least_busy", target_group: "F31-B" },
    },
  ])("$label the chosen group only", async ({ button, method, route, sent }) => {
    const app = renderBuild(aBuild(), {
      "GET /api/v1/printers": printers,
      [route]: json(aBuild({ version: 1, parts: [aBuildPart({ plan: groupPlan })] })),
    });
    const user = userEvent.setup();
    await user.selectOptions(
      await screen.findByLabelText("Printer"),
      await screen.findByRole("option", { name: "F31-B" }),
    );

    await user.click(screen.getByRole("button", { name: button }));

    await waitFor(() => expect(app.requestsWithMethod(method)).toHaveLength(1));
    expect(JSON.parse(app.requestsWithMethod(method)[0].body)).toMatchObject(sent);
    expect(screen.getByLabelText("Printer")).toHaveDisplayValue("F31-B");
  });

  it("reopens a plan limited to a group", async () => {
    renderBuild(aBuild({ parts: [aBuildPart({ plan: groupPlan })] }), {
      "GET /api/v1/printers": printers,
    });

    await screen.findByRole("option", { name: "F31-B" });

    expect(screen.getByLabelText("Printer")).toHaveDisplayValue("F31-B");
    await waitFor(() => expect(screen.getByRole("button", { name: "Queue pieces" })).toBeEnabled());
    expect(screen.getByRole("button", { name: "Save plan" })).toBeDisabled();
  });

  it("never falls back to every printer when the planned group is gone", async () => {
    renderBuild(
      aBuild({ parts: [aBuildPart({ plan: { ...groupPlan, changes: ["group" as const] } })] }),
      { "GET /api/v1/printers": json([aPrinter({ id: 8, name: "K1", group: "F31-A" })]) },
    );

    await screen.findByRole("option", { name: "F31-A" });

    expect(screen.getByLabelText("Printer")).toHaveDisplayValue("F31-B");
    expect(screen.getByText(/^Group F31-B has no printer/)).toBeVisible();
    expect(screen.getByRole("button", { name: "Queue pieces" })).toBeDisabled();
  });

  describe("whose printers only report", () => {
    const notice = /^Group F31-B has no printer/;
    const monitor = aFlashforgePrinter({ id: 7, name: "AD5X", group: "F31-B" });
    const other = aPrinter({ id: 8, name: "K1", group: "F31-A" });
    const planned = (changes: Array<"group" | "remaining"> = []) =>
      aBuild({ parts: [aBuildPart({ plan: { ...groupPlan, changes } })] });

    it.each([
      { label: "no recorded change", changes: [] },
      { label: "the server's own report", changes: ["group" as const] },
      { label: "another change", changes: ["remaining" as const] },
    ])("explains the unusable group once with $label", async ({ changes }) => {
      renderBuild(planned(changes), { "GET /api/v1/printers": json([monitor, other]) });

      expect(await screen.findAllByText(notice)).toHaveLength(1);
      await screen.findByRole("option", { name: "K1" });
      expect(screen.getAllByText(notice)).toHaveLength(1);
      expect(screen.getByLabelText("Printer")).toHaveDisplayValue("F31-B");
      expect(screen.getByRole("button", { name: "Queue pieces" })).toBeDisabled();
    });

    it("stays quiet until the printers are known", async () => {
      const pending = Promise.withResolvers<Response>();
      renderBuild(planned(), { "GET /api/v1/printers": () => pending.promise });

      await screen.findByLabelText("Printer");
      expect(screen.queryByText(notice)).not.toBeInTheDocument();

      await act(async () => pending.resolve(json([monitor, other])));
      expect(await screen.findByText(notice)).toBeVisible();
    });

    it("explains a group that becomes monitor-only while planning", async () => {
      const app = renderBuild(planned(), { "GET /api/v1/printers": printers });
      await screen.findByRole("option", { name: "F31-B" });
      await waitFor(() =>
        expect(screen.getByRole("button", { name: "Queue pieces" })).toBeEnabled(),
      );
      expect(screen.queryByText(notice)).not.toBeInTheDocument();
      app.route({ "GET /api/v1/printers": json([monitor, other]) });

      await userEvent.click(screen.getByRole("button", { name: "Refresh" }));

      expect(await screen.findByText(notice)).toBeVisible();
      expect(screen.getByLabelText("Printer")).toHaveDisplayValue("F31-B");
      expect(screen.getByRole("button", { name: "Queue pieces" })).toBeDisabled();
    });

    it("accepts another destination in its place", async () => {
      const app = renderBuild(planned(), {
        "GET /api/v1/printers": json([monitor, other]),
        "POST /api/v1/multipart-builds/1/parts/1/queue": json(aBuild({ version: 1 })),
      });
      const user = userEvent.setup();
      await screen.findByText(notice);

      await user.selectOptions(screen.getByLabelText("Printer"), "F31-A");

      expect(screen.queryByText(notice)).not.toBeInTheDocument();
      await user.click(screen.getByRole("button", { name: "Queue pieces" }));
      await waitFor(() => expect(app.requestsWithMethod("POST")).toHaveLength(1));
      expect(JSON.parse(app.requestsWithMethod("POST")[0].body)).toMatchObject({
        routing: { strategy: "least_busy", target_group: "F31-A" },
      });
    });
  });

  it("offers members only the printers they may use", async () => {
    renderApp(<MultipartBuildsPage />, {
      at: "/builds/1",
      routePath: "/builds/:id",
      auth: memberSession(),
      routes: {
        "GET /api/v1/multipart-builds/1": json(aBuild({ effective_role: "edit" })),
        "GET /api/v1/printers": printers,
        "GET /api/v1/fleet/failed-destination": json(null),
        "GET /api/v1/models/1": json(aModel({ files: [aRevision()] })),
      },
    });

    await screen.findByRole("option", { name: "Neptune 4" });

    expect(screen.queryByRole("option", { name: "F31-B" })).not.toBeInTheDocument();
    expect(screen.queryByRole("option", { name: "Automatic routing" })).not.toBeInTheDocument();
  });
});

describe("Manufacturing access", () => {
  it.each([true, false])("keeps the page private before authentication (loading=%s)", (loading) => {
    const app = renderApp(<MultipartBuildsPage />, {
      at: "/builds/1",
      routePath: "/builds/:id",
      auth: adminSession({ user: null, loading }),
    });
    expect(screen.queryByRole("heading")).not.toBeInTheDocument();
    expect(app.requests()).toEqual([]);
  });
  it("shows missing historical choices without enabling printing", async () => {
    renderBuild(
      aBuild({
        parts: [
          aBuildPart({
            selected_model_id: null,
            selected_choice_id: null,
            revision_id: null,
            queueable: false,
            choices: [{ choice_id: null, model_id: 99, name: null, available: false }],
          }),
        ],
      }),
    );
    expect(await screen.findByRole("button", { name: "Queue pieces" })).toBeDisabled();
    expect(screen.getByLabelText("Revision for the next jobs")).toHaveValue("");
  });
  it("keeps history readable when printer discovery fails", async () => {
    renderBuild(aBuild(), { "GET /api/v1/printers": json({ detail: "permission_denied" }, 403) });
    expect(await screen.findByRole("alert")).toHaveTextContent("You do not have permission");
    expect(screen.getByText("4 missing")).toBeVisible();
  });
  it("opens a duplicate with its own result history", async () => {
    renderBuild(aBuild(), {
      "POST /api/v1/multipart-builds/1/duplicate": json(aBuild({ id: 2 })),
      "GET /api/v1/multipart-builds/2": json(aBuild({ id: 2, name: "Fresh copy", parts: [] })),
    });
    const user = userEvent.setup();
    await user.type(await screen.findByLabelText("Name for the new build"), "Fresh copy");
    await user.click(screen.getByRole("button", { name: "Duplicate build" }));
    expect(await screen.findByRole("heading", { name: "Fresh copy" })).toBeVisible();
    expect(screen.queryByRole("form", { name: "Job #1" })).not.toBeInTheDocument();
  });
});
