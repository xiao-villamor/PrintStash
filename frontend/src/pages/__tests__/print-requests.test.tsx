/*
 * Where the owner answers print requests.
 *
 * Nothing prints by itself: accepting only opens Prepare print with the asked
 * quantity, and the jobs made there are linked so the requester sees progress.
 */

import "@testing-library/jest-dom/vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import PrintRequestsPage from "@/pages/print-requests";
import { aModel, aPrinter, aRevision, printerAccess } from "@/test-support/factories";
import {
  json,
  memberSession,
  renderApp,
  type RenderAppOptions,
  type RouteTable,
} from "@/test-support/render";
import { aPrintRequest } from "@/test-support/sharing";
import type { PrintRequestRead } from "@/types/sharing";

const API = "/api/v1/print-requests";

const slicedModel = aModel({
  id: 7,
  name: "Wall hook",
  files: [aRevision({ id: 42, model_id: 7, original_filename: "hook.gcode" })],
});

function renderRequests(
  request: Partial<PrintRequestRead> = {},
  { routes = {}, ...options }: RenderAppOptions & { routes?: RouteTable } = {},
) {
  const row = aPrintRequest(request);
  return renderApp(<PrintRequestsPage />, {
    at: "/requests",
    routes: {
      [`GET ${API}`]: json({ items: [row], next_before_id: null }),
      [`GET ${API}/5`]: json(row),
      "GET /api/v1/models/7": json(aModel({ id: 7, name: "Wall hook", files: [] })),
      "GET /api/v1/printers": json([aPrinter({ id: 3 })]),
      ...routes,
    },
    ...options,
  });
}

async function openRequest() {
  await userEvent.click(await screen.findByRole("button", { name: /Wall hook/ }));
  return screen.findByRole("dialog", { name: "Wall hook" });
}

beforeEach(() => {
  window.localStorage.clear();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("the list of requests", () => {
  it("says how to receive the first one", async () => {
    renderRequests({}, { routes: { [`GET ${API}`]: json({ items: [], next_before_id: null }) } });
    expect(await screen.findByText("No requests yet")).toBeVisible();
  });

  it("asks the server for one status", async () => {
    const { requests } = renderRequests();
    await screen.findByRole("button", { name: /Wall hook/ });
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Status" }), "Declined");
    await waitFor(() =>
      expect(requests().map((call) => call.url)).toContain(`${API}?status=declined`),
    );
  });

  it("reads older requests on demand", async () => {
    renderRequests(
      {},
      {
        routes: {
          [`GET ${API}`]: json({ items: [aPrintRequest()], next_before_id: 5 }),
          [`GET ${API}?before_id=5`]: json({
            items: [aPrintRequest({ id: 4, model_name: "Lamp" })],
            next_before_id: null,
          }),
        },
      },
    );
    await userEvent.click(await screen.findByRole("button", { name: "Load more" }));
    expect(await screen.findByRole("button", { name: /Lamp/ })).toBeVisible();
  });

  it("offers a retry when the list cannot be read", async () => {
    const { route } = renderRequests(
      {},
      { routes: { [`GET ${API}`]: json({ detail: "unavailable" }, 503) } },
    );
    const retry = await screen.findByRole("button", { name: "Retry" });
    route({ [`GET ${API}`]: json({ items: [aPrintRequest()], next_before_id: null }) });
    await userEvent.click(retry);
    expect(await screen.findByRole("button", { name: /Wall hook/ })).toBeVisible();
  });
});

describe("answering a request", () => {
  it("shows what was asked", async () => {
    renderRequests({ contact: "noa@example.com", material_wish: "Black", message: "No hurry" });
    const detail = await openRequest();
    expect(within(detail).getByText("noa@example.com")).toBeVisible();
    expect(within(detail).getByText("Black")).toBeVisible();
    expect(within(detail).getByText("No hurry")).toBeVisible();
    expect(within(detail).getByRole("link", { name: "Open Model" })).toHaveAttribute(
      "href",
      "/models/7",
    );
  });

  it("declines with the message the requester will read", async () => {
    const { requestsWithMethod } = renderRequests(
      {},
      { routes: { [`POST ${API}/5/decline`]: json(aPrintRequest({ status: "declined" })) } },
    );
    await userEvent.click(within(await openRequest()).getByRole("button", { name: "Decline" }));
    const form = screen.getByRole("dialog", { name: "Decline the request from Noa?" });
    await userEvent.type(within(form).getByLabelText(/Message/), "Too big");
    await userEvent.click(within(form).getByRole("button", { name: "Decline" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(requestsWithMethod("POST")).toEqual([
      { method: "POST", url: `${API}/5/decline`, body: JSON.stringify({ message: "Too big" }) },
    ]);
  });

  it("opens Prepare print with the asked copies once accepted", async () => {
    const accepted = aPrintRequest({ status: "accepted" });
    renderRequests(
      {},
      {
        routes: {
          "GET /api/v1/models/7": json(slicedModel),
          "GET /api/v1/models/7/printer-files": json([]),
          "GET /api/v1/printers": json([aPrinter({ id: 3 })]),
          [`POST ${API}/5/accept`]: json(accepted),
        },
      },
    );
    await userEvent.click(within(await openRequest()).getByRole("button", { name: "Accept" }));
    const prepare = await screen.findByRole("dialog", { name: "Prepare print" });
    expect(within(prepare).getByRole("spinbutton", { name: "Copies" })).toHaveValue(3);
  });

  it("accepts without a print dialog when nothing is sliced", async () => {
    const { route } = renderRequests();
    const detail = await openRequest();
    expect(await within(detail).findByText("This Model has no sliced file yet.")).toBeVisible();
    const accepted = json(aPrintRequest({ status: "accepted" }));
    route({ [`POST ${API}/5/accept`]: accepted, [`GET ${API}/5`]: accepted });
    await userEvent.click(within(detail).getByRole("button", { name: "Accept" }));
    expect(await screen.findByRole("button", { name: "Mark ready" })).toBeVisible();
    expect(screen.queryByRole("dialog", { name: "Prepare print" })).toBeNull();
  });

  it("lets a member who may print prepare it without the administrator's reads", async () => {
    const { requests } = renderRequests(
      { status: "accepted" },
      {
        auth: memberSession(),
        routes: {
          "GET /api/v1/models/7": json({ ...slicedModel, effective_role: "edit" }),
          "GET /api/v1/printers": json([aPrinter({ id: 3 })]),
        },
      },
    );
    const detail = await openRequest();
    await userEvent.click(await within(detail).findByRole("button", { name: "Prepare print" }));
    const prepare = await screen.findByRole("dialog", { name: "Prepare print" });
    expect(within(prepare).getByRole("spinbutton", { name: "Copies" })).toHaveValue(3);
    expect(requests().filter(({ url }) => url.endsWith("/printer-files"))).toEqual([]);
  });

  it.each([
    ["only views the collection", "view" as const, true],
    ["may print on no printer", "edit" as const, false],
  ])("keeps printing away from a member who %s", async (_, effective_role, can_print) => {
    renderRequests(
      { status: "accepted" },
      {
        auth: memberSession(),
        routes: {
          "GET /api/v1/models/7": json({ ...slicedModel, effective_role }),
          "GET /api/v1/printers": json([aPrinter({ access: printerAccess({ can_print }) })]),
        },
      },
    );
    const detail = await openRequest();
    await waitFor(() =>
      expect(within(detail).getByRole("button", { name: "Mark ready" })).toBeEnabled(),
    );
    expect(within(detail).queryByRole("button", { name: "Prepare print" })).toBeNull();
  });

  it("marks an accepted request ready", async () => {
    const { route, requestsWithMethod } = renderRequests({ status: "accepted" });
    const detail = await openRequest();
    const ready = json(aPrintRequest({ status: "ready" }));
    route({ [`POST ${API}/5/ready`]: ready, [`GET ${API}/5`]: ready });
    await userEvent.click(within(detail).getByRole("button", { name: "Mark ready" }));
    await waitFor(() => expect(screen.queryByRole("button", { name: "Mark ready" })).toBeNull());
    expect(requestsWithMethod("POST").map(({ url }) => url)).toEqual([`${API}/5/ready`]);
  });

  it("counts the linked prints by their state", async () => {
    renderRequests({
      status: "printing",
      jobs: [
        { id: 1, state: "printing" },
        { id: 2, state: "queued" },
        { id: 3, state: "queued" },
      ],
    });
    expect(within(await openRequest()).getByText("1 Printing · 2 Queued")).toBeVisible();
  });

  it("offers no answer on a closed request", async () => {
    renderRequests({ status: "declined", decline_message: "Too big" });
    const detail = await openRequest();
    expect(within(detail).getByText("Too big")).toBeVisible();
    expect(within(detail).queryByRole("button", { name: "Decline" })).toBeNull();
  });

  it("says when the Model is gone", async () => {
    renderRequests({ model_id: null });
    const detail = await openRequest();
    expect(within(detail).getByText(/This Model is no longer available/)).toBeVisible();
    expect(within(detail).queryByRole("link", { name: "Open Model" })).toBeNull();
  });

  it("explains a request somebody else answered first", async () => {
    renderRequests(
      {},
      {
        routes: {
          [`POST ${API}/5/accept`]: json({ detail: "print_request_already_decided" }, 409),
        },
      },
    );
    await userEvent.click(within(await openRequest()).getByRole("button", { name: "Accept" }));
    expect(await screen.findByText("This request was already decided.")).toBeVisible();
  });
});
