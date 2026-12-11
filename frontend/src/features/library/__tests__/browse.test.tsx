/** Ordered pages retain their sequence and remain usable when continuation fails. */
import "@testing-library/jest-dom/vitest";
import { act, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { libraryPageSize, uniqueEntries, useLibraryBrowse } from "../browse";
import { aModelListItem, aMultipartModel } from "@/test-support/factories";
import { json, renderApp } from "@/test-support/render";
import type { LibraryBrowsePage } from "@/types/library-browse";

function Probe({ limit = 24, firstRowSize = 0 }: { limit?: number; firstRowSize?: number }) {
  const query = useLibraryBrowse({ view: "all", sort: "name-asc", limit }, true, firstRowSize);
  return (
    <>
      <output>
        {query.data?.pages
          .flatMap((page) => page.items)
          .map((entry) => (entry.kind === "model" ? entry.model.name : entry.multipart.name))
          .join(",")}
      </output>
      <button onClick={() => void query.loadMore()}>More</button>
      {query.refreshRequired && <p>Refresh required</p>}
    </>
  );
}

describe("useLibraryBrowse", () => {
  it("recovers first-page read contention once", async () => {
    let requests = 0;
    renderApp(<Probe />, {
      routes: {
        "GET /api/v1/models/browse": () =>
          ++requests === 1
            ? json({ detail: "browse_refresh_required" }, 409)
            : json({
                items: [{ kind: "model", model: aModelListItem({ name: "Stable page" }) }],
                next_cursor: null,
                total: 1,
                browse_revision: "2",
                authorization_revision: "1",
                geometry_revision: null,
              }),
      },
    });
    expect(await screen.findByText("Stable page")).toBeVisible();
    expect(requests).toBe(2);
    expect(screen.queryByText("Refresh required")).not.toBeInTheDocument();
  });

  it("exposes sustained first-page contention", async () => {
    const app = renderApp(<Probe />, {
      routes: {
        "GET /api/v1/models/browse": () => json({ detail: "browse_refresh_required" }, 409),
      },
    });
    expect(await screen.findByText("Refresh required")).toBeVisible();
    expect(app.requests().filter((r) => r.url.includes("/models/browse"))).toHaveLength(2);
  });

  it("does not retry authorization rejection", async () => {
    const app = renderApp(<Probe />, {
      routes: {
        "GET /api/v1/models/browse": () => json({ detail: "collection_permission_denied" }, 403),
      },
    });
    await waitFor(() => expect(app.client.isFetching()).toBe(0));
    expect(app.requests().filter((r) => r.url.includes("/models/browse"))).toHaveLength(1);
    expect(screen.getByRole("status")).toBeEmptyDOMElement();
  });

  it("does not revive a disposed first-page conflict", async () => {
    const pending = Promise.withResolvers<Response>();
    let signal: AbortSignal | null | undefined;
    const app = renderApp(<Probe />, {
      routes: {
        "GET /api/v1/models/browse": (_url, options) => {
          signal = options?.signal;
          return pending.promise;
        },
      },
    });
    await waitFor(() => expect(signal).toBeDefined());
    app.unmount();
    await act(async () => pending.resolve(json({ detail: "browse_refresh_required" }, 409)));
    expect(signal?.aborted).toBe(true);
    expect(app.requests().filter((r) => r.url.includes("/models/browse"))).toHaveLength(1);
  });

  it("starts the measured first row's thumbnails with the first page", async () => {
    const preloaded: string[] = [];
    const create = document.createElement.bind(document);
    vi.stubGlobal(
      "Image",
      class {
        constructor() {
          const image = create("img");
          Object.defineProperty(image, "decode", { value: () => new Promise(() => {}) });
          new MutationObserver(() => preloaded.push(image.getAttribute("src") ?? "")).observe(
            image,
            { attributeFilter: ["src"] },
          );
          return image;
        }
      },
    );
    try {
      renderApp(<Probe firstRowSize={2} />, {
        routes: {
          "GET /api/v1/models/browse": () =>
            json({
              items: [
                { kind: "model", model: aModelListItem({ name: "A", thumbnail_url: "/t/a" }) },
                {
                  kind: "multipart",
                  multipart: aMultipartModel({ name: "B", cover_thumbnail_url: "/t/b" }),
                },
                { kind: "model", model: aModelListItem({ name: "C", thumbnail_url: "/t/c" }) },
              ],
              next_cursor: null,
              total: 3,
              browse_revision: "1",
              authorization_revision: "1",
              geometry_revision: null,
            }),
        },
      });
      await screen.findByText("A,B,C");
      await waitFor(() => expect(preloaded).toEqual(["/t/a", "/t/b"]));
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("appends the server sequence unchanged", async () => {
    renderApp(<Probe />, {
      routes: {
        "GET /api/v1/models/browse": (url) =>
          json(
            new URL(url, "http://test").searchParams.has("cursor")
              ? {
                  items: [{ kind: "model", model: aModelListItem({ name: "Älpha" }) }],
                  next_cursor: null,
                  total: 2,
                  browse_revision: "1",
                  authorization_revision: "1",
                  geometry_revision: null,
                }
              : {
                  items: [{ kind: "multipart", multipart: aMultipartModel({ name: "Zeta" }) }],
                  next_cursor: "next",
                  total: 2,
                  browse_revision: "1",
                  authorization_revision: "1",
                  geometry_revision: null,
                },
          ),
      },
    });
    await screen.findByText("Zeta");

    await userEvent.click(screen.getByRole("button", { name: "More" }));

    expect(await screen.findByText("Zeta,Älpha")).toBeVisible();
  });

  it("continues after an empty page", async () => {
    const app = renderApp(<Probe />, {
      routes: {
        "GET /api/v1/models/browse": (url) =>
          json(
            new URL(url, "http://test").searchParams.has("cursor")
              ? {
                  items: [{ kind: "model", model: aModelListItem({ name: "Reached" }) }],
                  next_cursor: null,
                  total: 1,
                  browse_revision: "1",
                  authorization_revision: "1",
                  geometry_revision: null,
                }
              : {
                  items: [],
                  next_cursor: "next",
                  total: 1,
                  browse_revision: "1",
                  authorization_revision: "1",
                  geometry_revision: null,
                },
          ),
      },
    });
    await waitFor(() => expect(app.client.isFetching()).toBe(0));

    await userEvent.click(screen.getByRole("button", { name: "More" }));

    expect(await screen.findByText("Reached")).toBeVisible();
  });

  it("retains displayed pages when continuation requires refresh", async () => {
    const app = renderApp(<Probe />, {
      routes: {
        "GET /api/v1/models/browse": (url) =>
          new URL(url, "http://test").searchParams.has("cursor")
            ? json({ detail: "browse_refresh_required" }, 409)
            : json({
                items: [{ kind: "model", model: aModelListItem({ name: "Retained" }) }],
                next_cursor: "next",
                total: 2,
                browse_revision: "1",
                authorization_revision: "1",
                geometry_revision: null,
              }),
      },
    });
    await screen.findByText("Retained");

    await userEvent.click(screen.getByRole("button", { name: "More" }));
    await screen.findByText("Refresh required");
    await userEvent.click(screen.getByRole("button", { name: "More" }));

    expect(screen.getByRole("status")).toHaveTextContent("Retained");
    expect(app.requests().filter((request) => request.url.includes("cursor=next"))).toHaveLength(1);
  });

  it("keeps one continuation in flight", async () => {
    const pending = Promise.withResolvers<Response>();
    let signal: AbortSignal | null | undefined;
    const app = renderApp(<Probe />, {
      routes: {
        "GET /api/v1/models/browse": (url, init) => {
          if (new URL(url, "http://test").searchParams.has("cursor")) {
            signal = init?.signal;
            return pending.promise;
          }
          return json({
            items: [{ kind: "model", model: aModelListItem({ name: "First" }) }],
            next_cursor: "next",
            total: 2,
            browse_revision: "1",
            authorization_revision: "1",
            geometry_revision: null,
          });
        },
      },
    });
    await screen.findByText("First");

    await userEvent.click(screen.getByRole("button", { name: "More" }));
    await userEvent.click(screen.getByRole("button", { name: "More" }));

    expect(app.requests().filter((request) => request.url.includes("cursor=next"))).toHaveLength(1);
    expect(signal?.aborted).toBe(false);
    await act(async () =>
      pending.resolve(
        json({
          items: [{ kind: "model", model: aModelListItem({ name: "Second" }) }],
          next_cursor: null,
          total: 2,
          browse_revision: "1",
          authorization_revision: "1",
          geometry_revision: null,
        }),
      ),
    );
    expect(await screen.findByText("First,Second")).toBeVisible();
  });

  it("isolates page sizes in the cache", async () => {
    renderApp(
      <>
        <Probe limit={1} />
        <Probe limit={2} />
      </>,
      {
        routes: {
          "GET /api/v1/models/browse": (url) =>
            json({
              items: [
                {
                  kind: "model",
                  model: aModelListItem({
                    name: `Page size ${new URL(url, "http://test").searchParams.get("limit")}`,
                  }),
                },
              ],
              next_cursor: null,
              total: 1,
              browse_revision: "1",
              authorization_revision: "1",
              geometry_revision: null,
            }),
        },
      },
    );

    expect(await screen.findByText("Page size 1")).toBeVisible();
    expect(await screen.findByText("Page size 2")).toBeVisible();
  });
});

describe("uniqueEntries", () => {
  function page(items: LibraryBrowsePage["items"]): LibraryBrowsePage {
    return {
      items,
      next_cursor: null,
      total: items.length,
      browse_revision: "r1",
      authorization_revision: "a1",
      geometry_revision: null,
      effective_direct: false,
    };
  }

  it("keeps a card renamed past the position where it was first shown", () => {
    const first = aModelListItem({ id: 1, name: "B" });
    const group = aMultipartModel({ id: 1, name: "C" });
    const later = aModelListItem({ id: 2, name: "D" });

    const entries = uniqueEntries([
      page([
        { kind: "model", model: first },
        { kind: "multipart", multipart: group },
      ]),
      page([
        { kind: "model", model: later },
        { kind: "model", model: { ...first, name: "E" } },
      ]),
    ]);

    expect(
      entries.map(
        (entry) => entry.kind + (entry.kind === "model" ? entry.model.name : entry.multipart.name),
      ),
    ).toEqual(["modelB", "multipartC", "modelD"]);
  });
});

/** A Library page reads whole rows, as many as browse allows, and never less than a screen. */
describe("libraryPageSize", () => {
  it.each([
    { columns: 7, viewportRows: 3, size: 98 },
    { columns: 8, viewportRows: 4, size: 96 },
    { columns: 5, viewportRows: 3, size: 100 },
    { columns: 1, viewportRows: 2, size: 100 },
  ])("reads $size cards for $columns columns", ({ columns, viewportRows, size }) => {
    expect(libraryPageSize(columns, viewportRows)).toBe(size);
    expect(size % columns).toBe(0);
  });
  it("still fills a screen taller than browse's whole-row page", () => {
    expect(libraryPageSize(30, 5)).toBe(100);
    expect(libraryPageSize(60, 2)).toBe(100);
  });
  it("treats an unmeasured grid as one column", () => {
    expect(libraryPageSize(0, 1)).toBe(100);
  });
});
