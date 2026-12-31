/*
 * A shared Collection, as somebody without an account sees it.
 *
 * The token in the address is the whole authorisation. A dead link reads the same
 * whatever killed it, the page offers only what the link allows, and one click on
 * "Send request" makes one request, however often the reply is lost.
 */

import "@testing-library/jest-dom/vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import SharedCollectionPage from "@/pages/shared-collection";
import { json, renderApp, type RouteTable } from "@/test-support/render";
import { aSharedCollection, aSharedModel, aSharedModelSummary } from "@/test-support/sharing";
import type { SharedCollectionRead, SharedFileRead, SharedModelRead } from "@/types/sharing";

const API = "/api/v1/shared-collections/tok";

const guide: SharedFileRead = {
  ref: "file-1",
  original_filename: "hook.step",
  file_type: "step",
  size_bytes: 2048,
  bbox_x_mm: null,
  bbox_y_mm: null,
  bbox_z_mm: null,
  triangle_count: null,
  viewer_mesh_version: null,
};

function renderList(
  collection: Partial<SharedCollectionRead> = {},
  routes: RouteTable = {},
  at = "/share/collection/tok",
) {
  return renderApp(<SharedCollectionPage />, {
    at,
    routePath: "/share/collection/:token",
    routes: {
      [`GET ${API}`]: json(aSharedCollection(collection)),
      [`GET ${API}/models`]: json({ items: [aSharedModelSummary()], next_cursor: null }),
      ...routes,
    },
  });
}

function renderModel(
  collection: Partial<SharedCollectionRead> = {},
  model: Partial<SharedModelRead> = {},
  routes: RouteTable = {},
) {
  return renderApp(<SharedCollectionPage />, {
    at: "/share/collection/tok/ref-hook",
    routePath: "/share/collection/:token/:model",
    routes: {
      [`GET ${API}`]: json(aSharedCollection(collection)),
      [`GET ${API}/models/ref-hook`]: json(aSharedModel(model)),
      ...routes,
    },
  });
}

async function openForm() {
  await userEvent.click(await screen.findByRole("button", { name: "Ask for a print" }));
  return screen.getByRole("dialog", { name: "Ask for a print" });
}

beforeEach(() => {
  window.localStorage.clear();
  vi.stubGlobal("scrollTo", () => {});
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("the shared collection", () => {
  it("leaves the collection when the browser scrolls asynchronously", async () => {
    const scroll = vi.fn<(x: number, y: number) => Promise<void>>().mockResolvedValue();
    vi.stubGlobal("scrollTo", scroll);
    const view = renderList();
    await screen.findByRole("link", { name: "Wall hook" });
    expect(scroll).toHaveBeenCalledWith(0, 0);
    view.unmount();
  });

  it("links each Model by its reference in this link", async () => {
    renderList();
    expect(await screen.findByRole("heading", { name: "Workshop gifts" })).toBeVisible();
    expect(await screen.findByRole("link", { name: "Wall hook" })).toHaveAttribute(
      "href",
      "/share/collection/tok/ref-hook",
    );
  });

  it("answers a dead link without saying why it died", async () => {
    renderList({}, { [`GET ${API}`]: json({ detail: "share_not_found" }, 404) });
    expect(await screen.findByText("Share unavailable")).toBeVisible();
    expect(screen.getByText("This share link is invalid, expired, or revoked.")).toBeVisible();
    expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
  });

  it("says when the collection holds nothing", async () => {
    renderList({}, { [`GET ${API}/models`]: json({ items: [], next_cursor: null }) });
    expect(await screen.findByText("This collection has no Models.")).toBeVisible();
  });

  it("searches inside the link", async () => {
    const { requests } = renderList();
    await screen.findByRole("link", { name: "Wall hook" });
    await userEvent.type(screen.getByRole("searchbox", { name: "Search Models" }), "lamp{Enter}");
    await waitFor(() =>
      expect(requests().map((call) => call.url)).toContain(`${API}/models?limit=48&q=lamp`),
    );
  });

  it("offers a way back from a search without results", async () => {
    renderList(
      {},
      { [`GET ${API}/models?limit=48&q=zzz`]: json({ items: [], next_cursor: null }) },
      "/share/collection/tok?q=zzz",
    );
    expect(await screen.findByText("No Models match your search.")).toBeVisible();
    await userEvent.click(screen.getByRole("button", { name: "Clear search" }));
    expect(await screen.findByRole("link", { name: "Wall hook" })).toBeVisible();
  });

  it("adds the next page to the list", async () => {
    renderList(
      {},
      {
        [`GET ${API}/models`]: json({ items: [aSharedModelSummary()], next_cursor: "c1" }),
        [`GET ${API}/models?limit=48&cursor=c1`]: json({
          items: [aSharedModelSummary({ ref: "ref-lamp", name: "Lamp" })],
          next_cursor: null,
        }),
      },
    );
    const more = await screen.findByRole("button", { name: "Load more" });
    expect(screen.queryByText("1 model")).toBeNull();
    await userEvent.click(more);
    expect(await screen.findByText("2 models")).toBeVisible();
    expect(await screen.findByRole("link", { name: "Lamp" })).toBeVisible();
    expect(screen.getByRole("link", { name: "Wall hook" })).toBeVisible();
    expect(screen.queryByRole("button", { name: "Load more" })).toBeNull();
  });

  it("mentions requests only when the link accepts them", async () => {
    renderList({ allow_requests: true });
    expect(await screen.findByText("Open a Model to ask for a print.")).toBeVisible();
  });
});

describe("a Model of the shared collection", () => {
  it("offers its files when the link allows downloads", async () => {
    renderModel({ allow_download: true }, { files: [guide] });
    expect(await screen.findByRole("link", { name: /Download/ })).toHaveAttribute(
      "href",
      `${API}/files/file-1/download`,
    );
  });

  it("offers neither downloads nor requests on a view-only link", async () => {
    renderModel({}, { files: [guide] });
    expect(
      await screen.findByText("Downloads are disabled for this link — view only."),
    ).toBeVisible();
    expect(screen.queryByLabelText("Dimensions")).toBeNull();
    expect(screen.queryByRole("link", { name: /Download/ })).toBeNull();
    expect(screen.queryByRole("button", { name: "Ask for a print" })).toBeNull();
  });

  it("explains a Model that left the collection", async () => {
    renderModel(
      {},
      {},
      { [`GET ${API}/models/ref-hook`]: json({ detail: "shared_model_not_found" }, 404) },
    );
    expect(
      await screen.findByText("This Model is no longer part of the shared collection."),
    ).toBeVisible();
  });
});

describe("asking for a print", () => {
  const sent = `POST ${API}/models/ref-hook/requests`;

  it("answers the sent wish with its status link", async () => {
    const { requestsWithMethod } = renderModel(
      { allow_requests: true },
      {},
      { [sent]: json({ token: "st", url: "/share/request/st" }, 201) },
    );
    const form = await openForm();
    await userEvent.type(within(form).getByLabelText("Your name"), " Noa ");
    await userEvent.clear(within(form).getByLabelText("Quantity"));
    await userEvent.type(within(form).getByLabelText("Quantity"), "3");
    await userEvent.type(within(form).getByLabelText(/Color or material/), "Orange PLA");
    await userEvent.click(within(form).getByRole("button", { name: "Send request" }));
    const receipt = await screen.findByRole("dialog", { name: "Request sent" });
    expect(within(receipt).getByRole("link", { name: "Open status page" })).toHaveAttribute(
      "href",
      `${window.location.origin}/share/request/st`,
    );
    expect(JSON.parse(requestsWithMethod("POST")[0].body)).toEqual({
      request_key: expect.stringMatching(/^[0-9a-f]{32}$/),
      name: "Noa",
      contact: null,
      quantity: 3,
      material_wish: "Orange PLA",
      message: null,
    });
  });

  it("repeats a lost request under the same key", async () => {
    const { requestsWithMethod, route } = renderModel(
      { allow_requests: true },
      {},
      { [sent]: json({ detail: "unavailable" }, 503) },
    );
    const form = await openForm();
    await userEvent.type(within(form).getByLabelText("Your name"), "Noa");
    await userEvent.click(within(form).getByRole("button", { name: "Send request" }));
    await within(form).findByRole("alert");
    route({ [sent]: json({ token: "st", url: "/share/request/st" }, 201) });
    await userEvent.click(within(form).getByRole("button", { name: "Send request" }));
    await screen.findByRole("dialog", { name: "Request sent" });
    const [first, second] = requestsWithMethod("POST").map(({ body }) => body);
    expect(second).toBe(first);
  });

  it("asks for a name before anything is sent", async () => {
    const { requestsWithMethod } = renderModel({ allow_requests: true });
    const form = await openForm();
    await userEvent.click(within(form).getByRole("button", { name: "Send request" }));
    expect(await within(form).findByText("Your name is required.")).toBeVisible();
    expect(requestsWithMethod("POST")).toEqual([]);
  });

  it("states how long the answers are kept", async () => {
    renderModel({ allow_requests: true, request_retention_days: 30 });
    const form = await openForm();
    expect(within(form).getByText(/deleted 30 days after the request is closed/)).toBeVisible();
  });

  it("explains a link that has too many open requests", async () => {
    renderModel(
      { allow_requests: true },
      {},
      { [sent]: json({ detail: "too_many_open_requests" }, 429) },
    );
    const form = await openForm();
    await userEvent.type(within(form).getByLabelText("Your name"), "Noa");
    await userEvent.click(within(form).getByRole("button", { name: "Send request" }));
    expect(
      await within(form).findByText(/There are too many open requests for this link/),
    ).toBeVisible();
  });
});
