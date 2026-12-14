/** Thumbnail completion cannot replace the displayed browse snapshot. */
import { NO_PREVIEWS, type ArtifactPreviews } from "@/types/previews";
import "@testing-library/jest-dom/vitest";
import { act, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type { InfiniteData } from "@tanstack/react-query";
import { useLibraryThumbnails } from "../thumbnails";
import { libraryBrowseKeys, useLibraryBrowse } from "../browse";
import { clearLogin, getUser } from "@/lib/auth-store";
import { setEventSocketFactory, type EventSocket } from "@/lib/events";
import {
  ARRIVAL_COALESCE_MS,
  MAX_FOLLOWED,
  useThumbnailArrivals,
} from "@/lib/use-thumbnail-arrivals";
import { aModelListItem, aMultipartModel } from "@/test-support/factories";
import { json, renderApp } from "@/test-support/render";
import type { LibraryBrowsePage, LibraryBrowseParams } from "@/types/library-browse";

const params = { view: "all", sort: "name-asc", limit: 24 } as const;
const page: LibraryBrowsePage = {
  items: [
    { kind: "multipart", multipart: aMultipartModel({ name: "Zeta" }) },
    { kind: "model", model: aModelListItem({ id: 1, name: "Alpha", thumbnail_url: null }) },
  ],
  next_cursor: "next",
  total: 2,
  browse_revision: "r1",
  authorization_revision: "a1",
  geometry_revision: null,
};
const arrived: ArtifactPreviews = {
  kind: "artifact",
  cover_camera: "unknown",
  file_id: 7,
  state: "ready",
  reason: null,
  published: {
    profile: "orbit",
    manifest_url: "/api/v1/models/1/previews/g",
    views: [
      { id: "orbit-0", role: "orbit", url: "/api/v1/models/1/previews/g/orbit-0" },
      { id: "orbit-1", role: "orbit", url: "/api/v1/models/1/previews/g/orbit-1" },
    ],
  },
};
function modelPreviews(app: ReturnType<typeof renderApp>) {
  const data = app.client.getQueryData<{ pages: LibraryBrowsePage[] }>(
    libraryBrowseKeys.pages(params),
  );
  const item = data?.pages[0].items.find((entry) => entry.kind === "model");
  return item?.kind === "model" ? item.model.previews : undefined;
}
function Probe({
  pending = false,
  filter = params,
  announced,
  live = false,
}: {
  pending?: boolean;
  filter?: LibraryBrowseParams;
  announced?: readonly number[];
  live?: boolean;
}) {
  const browse = useLibraryBrowse(filter);
  const first = browse.data?.pages[0] ?? null;
  const models = first?.items.flatMap((item) => (item.kind === "model" ? [item.model] : [])) ?? [];
  const thumbnails = useLibraryThumbnails(models, pending ? null : first, () => {});
  useThumbnailArrivals(live ? models : [], thumbnails.refresh);
  return (
    <>
      {!thumbnails.authorizationChanged && (
        <output>
          {first?.items
            .map((item) =>
              item.kind === "model"
                ? `${item.model.name}:${item.model.thumbnail_url}`
                : item.multipart.name,
            )
            .join(",")}
        </output>
      )}
      <button onClick={() => void thumbnails.refresh()}>Thumbnail arrived</button>
      <button onClick={() => void thumbnails.refresh([1])}>First</button>
      <button onClick={() => void thumbnails.refresh([2, 2, 8])}>Second</button>
      {announced && <button onClick={() => thumbnails.refresh(announced)}>Batch</button>}
      {thumbnails.error && <p>Projection unavailable</p>}
    </>
  );
}

describe("useLibraryThumbnails", () => {
  it.each([403, 409])("retires a refused thumbnail projection (%s)", async (status) => {
    const app = renderApp(<Probe />, {
      seed: [[libraryBrowseKeys.pages(params), { pages: [page], pageParams: [null] }]],
      routes: {
        "GET /api/v1/models/browse/thumbnails": json(
          { detail: status === 403 ? "forbidden" : "browse_refresh_required" },
          status,
        ),
      },
    });
    await screen.findByText("Zeta,Alpha:null");
    await userEvent.click(screen.getByRole("button", { name: "Thumbnail arrived" }));
    await waitFor(() => expect(screen.queryByText("Zeta,Alpha:null")).not.toBeInTheDocument());
    expect(app.client.getQueryData(libraryBrowseKeys.pages(params))).toBeUndefined();
  });

  it("reads just the announced placeholders and drains notices that arrived during the read", async () => {
    const pending = Promise.withResolvers<Response>();
    const models: LibraryBrowsePage = {
      ...page,
      items: [1, 2, 3].map((id) => ({
        kind: "model",
        model: aModelListItem({ id, name: String(id), thumbnail_url: null }),
      })),
    };
    let first = true;
    const app = renderApp(<Probe />, {
      seed: [[libraryBrowseKeys.pages(params), { pages: [models], pageParams: [null] }]],
      routes: {
        "GET /api/v1/models/browse/thumbnails": () => {
          if (first) {
            first = false;
            return pending.promise;
          }
          return json({
            items: [
              { model_id: 2, previews: NO_PREVIEWS, thumbnail_url: "/two.png", bounding_box: null },
            ],
            authorization_revision: "a1",
          });
        },
      },
    });
    const requested = () =>
      app.requests().map((r) => new URL(r.url, "http://test").searchParams.getAll("model_id"));
    await userEvent.click(screen.getByRole("button", { name: "First" }));
    await waitFor(() => expect(requested()).toEqual([["1"]]));
    await userEvent.click(screen.getByRole("button", { name: "Second" }));
    await userEvent.click(screen.getByRole("button", { name: "Second" }));
    expect(requested()).toEqual([["1"]]);
    await act(async () =>
      pending.resolve(
        json({
          items: [
            { model_id: 1, previews: NO_PREVIEWS, thumbnail_url: "/one.png", bounding_box: null },
          ],
          authorization_revision: "a1",
        }),
      ),
    );
    expect(await screen.findByText("1:/one.png,2:/two.png,3:null")).toBeVisible();
    expect(requested()).toEqual([["1"], ["2"]]);
  });

  it("fills ready thumbnails in one projection across staggered acknowledgements", async () => {
    const socket: EventSocket = {
      onopen: null,
      onclose: null,
      onmessage: null,
      send: vi.fn<(data: string) => void>(),
      close: vi.fn<() => void>(),
    };
    setEventSocketFactory(async () => socket);
    const pending = Promise.withResolvers<Response>();
    const ids = Array.from({ length: MAX_FOLLOWED }, (_, index) => index + 1);
    const models: LibraryBrowsePage = {
      ...page,
      items: ids.map((id) => ({
        kind: "model",
        model: aModelListItem({ id, name: String(id), thumbnail_url: null }),
      })),
    };
    const app = renderApp(<Probe live />, {
      seed: [[libraryBrowseKeys.pages(params), { pages: [models], pageParams: [null] }]],
      routes: { "GET /api/v1/models/browse/thumbnails": () => pending.promise },
    });
    await waitFor(() => expect(socket.onmessage).not.toBeNull());
    socket.onopen?.();

    vi.useFakeTimers();
    try {
      const confirm = (id: number) =>
        act(async () => {
          socket.onmessage?.({
            data: JSON.stringify({ type: "subscribed", channel: `model:${id}` }),
          });
          await vi.advanceTimersByTimeAsync(ARRIVAL_COALESCE_MS);
        });
      await confirm(1);
      expect(app.requests()).toHaveLength(1);
      expect(new URL(app.requests()[0].url, "http://test").searchParams.getAll("model_id")).toEqual(
        ids.map(String),
      );
      await confirm(2);
      expect(app.requests()).toHaveLength(1);
      await act(async () =>
        pending.resolve(
          json({
            items: ids.map((id) => ({
              model_id: id,
              previews: NO_PREVIEWS,
              thumbnail_url: `/${id}.png`,
              bounding_box: null,
            })),
            authorization_revision: "a1",
          }),
        ),
      );
      for (const id of ids.slice(2)) await confirm(id);

      expect(screen.getByText(ids.map((id) => `${id}:/${id}.png`).join(","))).toBeVisible();
      expect(app.requests()).toHaveLength(1);
    } finally {
      vi.useRealTimers();
    }
  });

  it("recovers a failed Model projection on the next announced Model", async () => {
    const models: LibraryBrowsePage = {
      ...page,
      items: [1, 2, 3].map((id) => ({
        kind: "model",
        model: aModelListItem({ id, name: String(id), thumbnail_url: null }),
      })),
    };
    let failed = false;
    const app = renderApp(<Probe />, {
      seed: [[libraryBrowseKeys.pages(params), { pages: [models], pageParams: [null] }]],
      routes: {
        "GET /api/v1/models/browse/thumbnails": (url) => {
          if (!failed) {
            failed = true;
            return json({ detail: "unavailable" }, 503);
          }
          const ids = new URL(url, "http://test").searchParams.getAll("model_id");
          return json({
            items: ids.map((id) => ({
              model_id: Number(id),
              previews: NO_PREVIEWS,
              thumbnail_url: `/${id}.png`,
              bounding_box: null,
            })),
            authorization_revision: "a1",
          });
        },
      },
    });
    await userEvent.click(screen.getByRole("button", { name: "First" }));
    expect(await screen.findByText("Projection unavailable")).toBeVisible();
    expect(app.requests()).toHaveLength(1);
    await userEvent.click(screen.getByRole("button", { name: "Second" }));
    expect(await screen.findByText("1:/1.png,2:/2.png,3:null")).toBeVisible();
    expect(app.requests()).toHaveLength(2);
  });

  it("drains notices received during a filter change against the confirmed presentation", async () => {
    const models: LibraryBrowsePage = {
      ...page,
      items: [1, 2].map((id) => ({
        kind: "model",
        model: aModelListItem({ id, name: String(id), thumbnail_url: null }),
      })),
    };
    const filtered = { ...params, q: "1" };
    const app = renderApp(<Probe pending />, {
      seed: [
        [libraryBrowseKeys.pages(params), { pages: [models], pageParams: [null] }],
        [
          libraryBrowseKeys.pages(filtered),
          { pages: [{ ...models, items: models.items.slice(0, 1) }], pageParams: [null] },
        ],
      ],
      routes: {
        "GET /api/v1/models/browse/thumbnails": json({
          items: [
            { model_id: 1, previews: NO_PREVIEWS, thumbnail_url: "/one.png", bounding_box: null },
          ],
          authorization_revision: "a1",
        }),
      },
    });
    await userEvent.click(screen.getByRole("button", { name: "First" }));
    await userEvent.click(screen.getByRole("button", { name: "Second" }));
    expect(app.requests()).toHaveLength(0);
    app.rerender(<Probe filter={filtered} />);
    expect(await screen.findByText("1:/one.png")).toBeVisible();
    expect(app.requests()).toHaveLength(1);
    const ids = new URL(app.requests()[0].url, "http://test").searchParams.getAll("model_id");
    expect(ids).toEqual(["1"]);
  });

  it("recovers the current window when deferred notices overflow across cached filters", async () => {
    const pending = Promise.withResolvers<Response>();
    const oldIds = Array.from({ length: 24 }, (_, i) => i + 1);
    const newIds = Array.from({ length: 23 }, (_, i) => i + 25);
    const retained = 24;
    const filtered = { ...params, q: "other" };
    const window = (ids: number[]) => ({
      pages: [
        {
          ...page,
          items: ids.map((id) => ({
            kind: "model" as const,
            model: aModelListItem({ id, name: String(id), thumbnail_url: null }),
          })),
        },
      ],
      pageParams: [null],
    });
    const requestedIds = (url: string) =>
      new URL(url, "http://test").searchParams.getAll("model_id").map(Number);
    const app = renderApp(<Probe announced={oldIds} />, {
      seed: [
        [libraryBrowseKeys.pages(params), window(oldIds)],
        [libraryBrowseKeys.pages(filtered), window([retained, ...newIds])],
      ],
      routes: {
        "GET /api/v1/models/browse/thumbnails": (url) => {
          const ids = requestedIds(url);
          if (ids.length === 1 && ids[0] === 1) return pending.promise;
          return json({
            items: ids.map((id) => ({
              model_id: id,
              previews: NO_PREVIEWS,
              thumbnail_url: `/${id}.png`,
              bounding_box: null,
            })),
            authorization_revision: "a1",
          });
        },
      },
    });
    const requests = () => app.requests().map((request) => requestedIds(request.url));
    await userEvent.click(screen.getByRole("button", { name: "First" }));
    await waitFor(() => expect(requests()).toEqual([[1]]));
    await userEvent.click(screen.getByRole("button", { name: "Batch" }));
    app.rerender(<Probe filter={filtered} announced={newIds} />);
    await userEvent.click(screen.getByRole("button", { name: "Batch" }));
    expect(requests()).toEqual([[1]]);

    await act(async () => pending.resolve(json({ items: [], authorization_revision: "a1" })));

    await waitFor(() => expect(requests()).toEqual([[1], [retained, ...newIds]]));
    expect(await screen.findByText(/^24:\/24\.png,25:\/25\.png/)).toBeVisible();
  });

  it("checks a second arrival for the same Model after a pending projection", async () => {
    const pending = Promise.withResolvers<Response>();
    let first = true;
    const app = renderApp(<Probe />, {
      seed: [[libraryBrowseKeys.pages(params), { pages: [page], pageParams: [null] }]],
      routes: {
        "GET /api/v1/models/browse/thumbnails": () => {
          if (first) {
            first = false;
            return pending.promise;
          }
          return json({
            items: [
              {
                model_id: 1,
                previews: NO_PREVIEWS,
                thumbnail_url: "/fresh.png",
                bounding_box: null,
              },
            ],
            authorization_revision: "a1",
          });
        },
      },
    });
    const button = screen.getByRole("button", { name: "First" });
    await userEvent.click(button);
    await waitFor(() => expect(app.requests()).toHaveLength(1));
    await userEvent.click(button);
    expect(app.requests()).toHaveLength(1);
    await act(async () => pending.resolve(json({ items: [], authorization_revision: "a1" })));
    expect(await screen.findByText("Zeta,Alpha:/fresh.png")).toBeVisible();
    expect(app.requests()).toHaveLength(2);
  });

  it.each([
    { label: "empty", items: [] },
    {
      label: "unchanged",
      items: [{ model_id: 1, previews: NO_PREVIEWS, thumbnail_url: null, bounding_box: null }],
    },
  ])("keeps the existing page receipt when the projection is $label", async ({ items }) => {
    const key = libraryBrowseKeys.pages(params);
    const app = renderApp(<Probe />, {
      seed: [[key, { pages: [page], pageParams: [null] }]],
      routes: {
        "GET /api/v1/models/browse/thumbnails": json({
          items,
          authorization_revision: "a1",
        }),
      },
    });
    const first = app.client.getQueryState(key)?.dataUpdateCount;
    expect(first).toBeDefined();
    await userEvent.click(screen.getByRole("button", { name: "First" }));
    await waitFor(() => {
      expect(app.requests()).toHaveLength(1);
      expect(app.client.isFetching()).toBe(0);
    });
    expect(app.client.getQueryState(key)?.dataUpdateCount).toBe(first);
    expect(screen.getByText("Zeta,Alpha:null")).toBeVisible();
  });

  it("retires the queue when an in-flight thumbnail read loses access", async () => {
    const pending = Promise.withResolvers<Response>();
    const key = libraryBrowseKeys.pages(params);
    const app = renderApp(<Probe />, {
      seed: [[key, { pages: [page], pageParams: [null] }]],
      routes: { "GET /api/v1/models/browse/thumbnails": () => pending.promise },
    });
    const button = screen.getByRole("button", { name: "First" });
    await userEvent.click(button);
    await waitFor(() => expect(app.requests()).toHaveLength(1));
    await userEvent.click(button);
    await act(async () => pending.resolve(json({ items: [], authorization_revision: "revoked" })));
    await waitFor(() => expect(app.client.getQueryData(key)).toBeUndefined());
    expect(
      app
        .requests()
        .filter(
          (r) => new URL(r.url, "http://test").pathname === "/api/v1/models/browse/thumbnails",
        ),
    ).toHaveLength(1);
    expect(screen.queryByText("Zeta,Alpha:null")).toBeNull();
  });

  it("patches only the requested missing thumbnails", async () => {
    const app = renderApp(<Probe />, {
      seed: [[libraryBrowseKeys.pages(params), { pages: [page], pageParams: [null] }]],
      routes: {
        "GET /api/v1/models/browse/thumbnails": json({
          items: [
            { model_id: 1, previews: NO_PREVIEWS, thumbnail_url: "/new.png", bounding_box: null },
          ],
          authorization_revision: "a1",
        }),
      },
    });
    await userEvent.click(screen.getByRole("button", { name: "Thumbnail arrived" }));
    expect(await screen.findByText("Zeta,Alpha:/new.png")).toBeVisible();
    expect(app.requests().map((request) => new URL(request.url, "http://test").pathname)).toEqual([
      "/api/v1/models/browse/thumbnails",
    ]);
    expect(app.client.getQueryData(libraryBrowseKeys.pages(params))).toMatchObject({
      pages: [{ next_cursor: "next", browse_revision: "r1", total: 2 }],
    });
  });

  it("fills a measured extent without replacing the browse snapshot", async () => {
    const app = renderApp(<Probe />, {
      seed: [[libraryBrowseKeys.pages(params), { pages: [page], pageParams: [null] }]],
      routes: {
        "GET /api/v1/models/browse/thumbnails": json({
          items: [
            {
              model_id: 1,
              previews: NO_PREVIEWS,
              thumbnail_url: null,
              bounding_box: { x_mm: 10, y_mm: 20, z_mm: 30 },
            },
          ],
          authorization_revision: "a1",
        }),
      },
    });
    await userEvent.click(screen.getByRole("button", { name: "Thumbnail arrived" }));
    await waitFor(() => {
      const data = app.client.getQueryData<InfiniteData<LibraryBrowsePage>>(
        libraryBrowseKeys.pages(params),
      );
      const card = data?.pages[0].items.find(
        (item) => item.kind === "model" && item.model.id === 1,
      );
      expect(card).toMatchObject({ model: { bounding_box: { x_mm: 10, y_mm: 20, z_mm: 30 } } });
    });
    expect(app.client.getQueryData(libraryBrowseKeys.pages(params))).toMatchObject({
      pages: [{ next_cursor: "next", browse_revision: "r1", total: 2 }],
    });
  });

  it.each([
    ["a negative extent", { x_mm: -1, y_mm: 2, z_mm: 3 }],
    ["a missing axis", { x_mm: 1, y_mm: 2 }],
  ])("refuses an arrival with %s", async (_label, bounding_box) => {
    const app = renderApp(<Probe />, {
      seed: [[libraryBrowseKeys.pages(params), { pages: [page], pageParams: [null] }]],
      routes: {
        "GET /api/v1/models/browse/thumbnails": json({
          items: [{ model_id: 1, previews: NO_PREVIEWS, thumbnail_url: "/new.png", bounding_box }],
          authorization_revision: "a1",
        }),
      },
    });
    await userEvent.click(screen.getByRole("button", { name: "Thumbnail arrived" }));
    await waitFor(() => expect(app.requests()).toHaveLength(1));
    expect(screen.queryByText("Zeta,Alpha:/new.png")).toBeNull();
  });

  it("preserves an already confirmed thumbnail", async () => {
    const pending = Promise.withResolvers<Response>();
    const app = renderApp(<Probe />, {
      seed: [[libraryBrowseKeys.pages(params), { pages: [page], pageParams: [null] }]],
      routes: { "GET /api/v1/models/browse/thumbnails": () => pending.promise },
    });
    await userEvent.click(screen.getByRole("button", { name: "Thumbnail arrived" }));
    act(() =>
      app.client.setQueryData(libraryBrowseKeys.pages(params), {
        pages: [
          {
            ...page,
            items: [
              {
                kind: "model",
                model: aModelListItem({
                  id: 1,
                  name: "Confirmed",
                  thumbnail_url: "/confirmed.png",
                }),
              },
            ],
          },
        ],
        pageParams: [null],
      }),
    );
    await screen.findByText("Confirmed:/confirmed.png");
    await act(async () =>
      pending.resolve(
        json({
          items: [
            { model_id: 1, previews: NO_PREVIEWS, thumbnail_url: "/old.png", bounding_box: null },
          ],
          authorization_revision: "a1",
        }),
      ),
    );
    expect(screen.getByText("Confirmed:/confirmed.png")).toBeVisible();
  });

  it("retires presentation when projection authority differs", async () => {
    const app = renderApp(<Probe />, {
      seed: [[libraryBrowseKeys.pages(params), { pages: [page], pageParams: [null] }]],
      routes: {
        "GET /api/v1/models/browse/thumbnails": json({ items: [], authorization_revision: "a2" }),
      },
    });
    await userEvent.click(screen.getByRole("button", { name: "Thumbnail arrived" }));
    await waitFor(() => expect(screen.queryByText("Zeta,Alpha:null")).not.toBeInTheDocument());
    expect(app.client.getQueryData(libraryBrowseKeys.pages(params))).toBeUndefined();
  });

  it("ignores a projection from a retired session", async () => {
    const pending = Promise.withResolvers<Response>();
    const app = renderApp(<Probe />, {
      seed: [[libraryBrowseKeys.pages(params), { pages: [page], pageParams: [null] }]],
      routes: { "GET /api/v1/models/browse/thumbnails": () => pending.promise },
    });
    await userEvent.click(screen.getByRole("button", { name: "Thumbnail arrived" }));
    act(() => clearLogin());
    await act(async () =>
      pending.resolve(
        json({
          items: [
            {
              model_id: 1,
              previews: NO_PREVIEWS,
              thumbnail_url: "/private.png",
              bounding_box: null,
            },
          ],
          authorization_revision: "a1",
        }),
      ),
    );
    expect(app.client.getQueryData(libraryBrowseKeys.pages(params))).toBeUndefined();
    expect(screen.queryByText("Zeta,Alpha:/private.png")).not.toBeInTheDocument();
  });

  it("bounds a projection to 24 missing thumbnails", async () => {
    const many: LibraryBrowsePage = {
      ...page,
      items: Array.from({ length: 25 }, (_, i) => ({
        kind: "model",
        model: aModelListItem({ id: i + 1, thumbnail_url: null }),
      })),
    };
    const app = renderApp(<Probe />, {
      seed: [[libraryBrowseKeys.pages(params), { pages: [many], pageParams: [null] }]],
      routes: {
        "GET /api/v1/models/browse/thumbnails": json({ items: [], authorization_revision: "a1" }),
      },
    });
    await userEvent.click(screen.getByRole("button", { name: "Thumbnail arrived" }));
    const ids = new URL(app.requests()[0].url, "http://test").searchParams.getAll("model_id");
    expect(ids).toEqual(Array.from({ length: 24 }, (_, i) => String(i + 1)));
  });

  it("overlays newly published views of the same Artifact", async () => {
    const waiting = aModelListItem({
      id: 1,
      name: "Alpha",
      thumbnail_url: "/cover.png",
      previews: { ...arrived, state: "running", published: null },
    });
    const app = renderApp(<Probe />, {
      seed: [
        [
          libraryBrowseKeys.pages(params),
          { pages: [{ ...page, items: [{ kind: "model", model: waiting }] }], pageParams: [null] },
        ],
      ],
      routes: {
        "GET /api/v1/models/browse/thumbnails": json({
          items: [
            { model_id: 1, previews: arrived, thumbnail_url: "/cover.png", bounding_box: null },
          ],
          authorization_revision: "a1",
        }),
      },
    });
    await userEvent.click(screen.getByRole("button", { name: "Thumbnail arrived" }));
    await waitFor(() => expect(modelPreviews(app)).toEqual(arrived));
  });

  it.each([
    { label: "running", projected: { ...arrived, state: "running", published: null } },
    { label: "failed", projected: { ...arrived, state: "failed", published: null } },
    {
      label: "an older generation",
      projected: {
        ...arrived,
        published: {
          profile: "orbit",
          manifest_url: "/api/v1/models/1/previews/old",
          views: [{ id: "orbit-0", role: "orbit", url: "/api/v1/models/1/previews/old/orbit-0" }],
        },
      },
    },
  ] satisfies { label: string; projected: ArtifactPreviews }[])(
    "preserves ready previews against a late projection with $label",
    async ({ projected }) => {
      const pending = Promise.withResolvers<Response>();
      const running: ArtifactPreviews = { ...arrived, state: "running", published: null };
      const model = aModelListItem({
        id: 1,
        name: "Alpha",
        thumbnail_url: null,
        previews: running,
      });
      const key = libraryBrowseKeys.pages(params);
      const app = renderApp(<Probe />, {
        seed: [
          [key, { pages: [{ ...page, items: [{ kind: "model", model }] }], pageParams: [null] }],
        ],
        routes: { "GET /api/v1/models/browse/thumbnails": () => pending.promise },
      });
      await userEvent.click(screen.getByRole("button", { name: "First" }));
      await waitFor(() => expect(app.requests()).toHaveLength(1));
      act(() =>
        app.client.setQueryData<InfiniteData<LibraryBrowsePage>>(key, {
          pages: [{ ...page, items: [{ kind: "model", model: { ...model, previews: arrived } }] }],
          pageParams: [null],
        }),
      );
      await act(async () =>
        pending.resolve(
          json({
            authorization_revision: "a1",
            items: [
              { model_id: 1, previews: projected, thumbnail_url: "/cover.png", bounding_box: null },
            ],
          }),
        ),
      );
      expect(await screen.findByText("Alpha:/cover.png")).toBeVisible();
      expect(modelPreviews(app)).toEqual(arrived);
    },
  );

  it("never mixes views from a different Artifact into the snapshot", async () => {
    const waiting = aModelListItem({
      id: 1,
      name: "Alpha",
      thumbnail_url: "/cover.png",
      previews: { ...arrived, file_id: 8, state: "running", published: null },
    });
    const app = renderApp(<Probe />, {
      seed: [
        [
          libraryBrowseKeys.pages(params),
          { pages: [{ ...page, items: [{ kind: "model", model: waiting }] }], pageParams: [null] },
        ],
      ],
      routes: {
        "GET /api/v1/models/browse/thumbnails": json({
          items: [
            { model_id: 1, previews: arrived, thumbnail_url: "/cover.png", bounding_box: null },
          ],
          authorization_revision: "a1",
        }),
      },
    });
    await userEvent.click(screen.getByRole("button", { name: "Thumbnail arrived" }));
    await waitFor(() => expect(app.requests()).toHaveLength(1));
    expect(modelPreviews(app)).toEqual(waiting.previews);
  });

  it("rejects a projection with malformed previews", async () => {
    renderApp(<Probe />, {
      seed: [[libraryBrowseKeys.pages(params), { pages: [page], pageParams: [null] }]],
      routes: {
        "GET /api/v1/models/browse/thumbnails": json({
          items: [
            {
              model_id: 1,
              previews: { kind: "artifact" },
              thumbnail_url: "/new.png",
              bounding_box: null,
            },
          ],
          authorization_revision: "a1",
        }),
      },
    });
    await userEvent.click(screen.getByRole("button", { name: "Thumbnail arrived" }));
    expect(await screen.findByText("Projection unavailable")).toBeVisible();
  });

  it("rejects a malformed projection without revoking access", async () => {
    renderApp(<Probe />, {
      seed: [[libraryBrowseKeys.pages(params), { pages: [page], pageParams: [null] }]],
      routes: { "GET /api/v1/models/browse/thumbnails": json({ items: [] }) },
    });
    await userEvent.click(screen.getByRole("button", { name: "Thumbnail arrived" }));
    expect(await screen.findByText("Projection unavailable")).toBeVisible();
    expect(screen.getByText("Zeta,Alpha:null")).toBeVisible();
    expect(getUser()?.id).toBe(1);
  });
});
