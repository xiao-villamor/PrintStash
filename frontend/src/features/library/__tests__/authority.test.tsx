/** Revision lookups preserve ordinary lists and retire private presentation on access changes. */
import "@testing-library/jest-dom/vitest";
import { act, cleanup, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import {
  focusManager,
  InfiniteQueryObserver,
  onlineManager,
  type InfiniteData,
} from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  afterSettle,
  QUIET_CADENCE,
  SETTLE_SCROLL_QUIET_MS,
  scrollQuietWait,
  settleDelay,
  useLibraryAuthority,
} from "../authority";
import { libraryBrowseKeys } from "../browse";
import { acquireAssetUrl, peekCachedAssetUrl } from "@/lib/asset-cache";
import { getJson } from "@/lib/api/request";
import { clearLogin, getUser, isLoggedIn } from "@/lib/auth-store";
import { getSessionVersion } from "@/lib/session-transport";
import { setEventSocketFactory, type EventNotice, type EventSocket } from "@/lib/events";
import { aJob, aModelListItem } from "@/test-support/factories";
import { json, renderApp } from "@/test-support/render";
import type { LibraryBrowsePage } from "@/types/library-browse";

type JobNotice = Extract<EventNotice, { type: "job" }>;

class Socket implements EventSocket {
  onopen: (() => void) | null = null;
  onclose: (() => void) | null = null;
  onmessage: ((event: { data: string }) => void) | null = null;
  send() {}
  close() {}
  progress(
    fields: Partial<Omit<JobNotice, "progress">> & {
      progress?: JobNotice["progress"] | string;
    } = {},
  ) {
    this.onmessage?.({
      data: JSON.stringify({
        type: "job",
        job_id: "zip",
        kind: "ingestion.archive_selection",
        state: "running",
        progress: 10,
        task_visible: true,
        ...fields,
      }),
    });
  }
  resync() {
    this.onmessage?.({ data: '{"type":"resync"}' });
  }
}

const page: LibraryBrowsePage = {
  items: [{ kind: "model", model: aModelListItem({ name: "Retained private model" }) }],
  next_cursor: null,
  total: 1,
  browse_revision: "r1",
  authorization_revision: "a1",
  geometry_revision: null,
};
const params = { view: "all", sort: "name-asc", limit: 24 } as const;
const revisionPath = "GET /api/v1/models/browse/revision";
const same = { browse_revision: "r1", authorization_revision: "a1", geometry_revision: "g1" };
let socket: Socket;

function Probe({
  presentation = page,
  enabled = true,
  eventsReady = true,
  refresh = () => {},
  retired = () => {},
}: {
  presentation?: LibraryBrowsePage | null;
  enabled?: boolean;
  eventsReady?: boolean;
  refresh?: () => void;
  retired?: () => void;
}) {
  const state = useLibraryAuthority(presentation, {
    enabled,
    eventsReady,
    onRefresh: refresh,
    onAuthorityRetired: retired,
  });
  return (
    <>
      {!state.authorizationChanged && presentation && <p>Retained private model</p>}
      {state.refreshRequired && <p>Refresh required</p>}
      {state.error && <p>Revision unavailable</p>}
      <button onClick={() => void state.refresh()}>Refresh</button>
      <output>{state.checking ? "Checking" : "Settled"}</output>
    </>
  );
}

beforeEach(() => {
  focusManager.setFocused(true);
  onlineManager.setOnline(true);
  socket = new Socket();
  setEventSocketFactory(async () => socket);
});
afterEach(() => {
  cleanup();
  focusManager.setFocused(undefined);
  onlineManager.setOnline(true);
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

async function settled() {
  await screen.findByText("Settled");
}

describe("useLibraryAuthority", () => {
  it("checks permissions immediately while deferring the first events connection", async () => {
    const opened = vi.fn<() => Promise<EventSocket>>(async () => socket);
    setEventSocketFactory(opened);
    const app = renderApp(<Probe eventsReady={false} />, {
      routes: { [revisionPath]: json(same) },
    });
    await settled();
    expect(app.requests().filter((x) => x.url.includes("/revision"))).toHaveLength(1);
    expect(opened).not.toHaveBeenCalled();
    app.rerender(<Probe />);
    await waitFor(() => expect(opened).toHaveBeenCalledTimes(1));
    app.rerender(<Probe eventsReady={false} />);
    act(() => socket.resync());
    await settled();
    expect(app.requests().filter((x) => x.url.includes("/revision"))).toHaveLength(2);
    expect(opened).toHaveBeenCalledTimes(1);
  });

  it("waits for the first presentation before connecting events", async () => {
    const opened = vi.fn<() => Promise<EventSocket>>(async () => socket);
    setEventSocketFactory(opened);
    const app = renderApp(<Probe presentation={null} />, {
      routes: { [revisionPath]: json(same) },
    });
    await settled();
    expect(opened).not.toHaveBeenCalled();
    app.rerender(<Probe />);
    await settled();
    expect(opened).toHaveBeenCalledTimes(1);
  });

  it("keeps the events connection across a pending destination", async () => {
    const opened = vi.fn<() => Promise<EventSocket>>(async () => socket);
    setEventSocketFactory(opened);
    const app = renderApp(<Probe />, { routes: { [revisionPath]: json(same) } });
    await settled();
    expect(opened).toHaveBeenCalledTimes(1);
    app.rerender(<Probe presentation={null} />);
    act(() => socket.resync());
    await settled();
    expect(app.requests().filter((x) => x.url.includes("/revision"))).toHaveLength(1);
    app.rerender(<Probe presentation={{ ...page }} />);
    await settled();
    expect(opened).toHaveBeenCalledTimes(1);
    expect(app.requests().filter((x) => x.url.includes("/revision"))).toHaveLength(2);
  });

  it("checks authority after mounting a cached page", async () => {
    const app = renderApp(<Probe />, { routes: { [revisionPath]: json(same) } });
    await settled();
    expect(app.requests().filter((x) => x.url.includes("/revision"))).toHaveLength(1);
    expect(screen.getByText("Retained private model")).toBeVisible();
  });

  it("preserves a list when its browse revision changes", async () => {
    renderApp(<Probe />, { routes: { [revisionPath]: json({ ...same, browse_revision: "r2" }) } });
    expect(await screen.findByText("Refresh required")).toBeVisible();
    expect(screen.getByText("Retained private model")).toBeVisible();
  });

  it("keeps an unfiltered list when only derived measurements change", async () => {
    renderApp(<Probe />, {
      routes: { [revisionPath]: json({ ...same, geometry_revision: "g2" }) },
    });
    await settled();
    expect(screen.queryByText("Refresh required")).toBeNull();
    expect(screen.getByText("Retained private model")).toBeVisible();
  });

  it("refreshes a list filtered by extent when measurements change", async () => {
    renderApp(<Probe presentation={{ ...page, geometry_revision: "g1" }} />, {
      routes: { [revisionPath]: json({ ...same, geometry_revision: "g2" }) },
    });
    expect(await screen.findByText("Refresh required")).toBeVisible();
    expect(screen.getByText("Retained private model")).toBeVisible();
  });

  it("retires private scope when authorization changes", async () => {
    const retired = vi.fn<() => void>(() => {
      expect(isLoggedIn()).toBe(true);
      expect(screen.queryByText("Retained private model")).toBeNull();
    });
    const version = getSessionVersion();
    const app = renderApp(<Probe retired={retired} />, {
      seed: [[libraryBrowseKeys.pages(params), { pages: [page], pageParams: [null] }]],
      routes: { [revisionPath]: json({ ...same, authorization_revision: "a2" }) },
    });
    await waitFor(() => expect(screen.queryByText("Retained private model")).toBeNull());
    expect(app.client.getQueryData(libraryBrowseKeys.pages(params))).toBeUndefined();
    expect(getSessionVersion()).toBeGreaterThan(version);
    expect(getUser()?.id).toBe(1);
    expect(retired).toHaveBeenCalledOnce();
  });

  it("ignores cached authority from a previous mount", async () => {
    const pending = Promise.withResolvers<Response>();
    const retired = vi.fn<() => void>();
    const app = renderApp(<Probe retired={retired} />, {
      seed: [
        [
          libraryBrowseKeys.authority,
          {
            authority: { ...same, authorization_revision: "obsolete" },
            requestSequence: 0,
            receiptSequence: 0,
            sessionVersion: getSessionVersion(),
          },
        ],
      ],
      routes: { [revisionPath]: () => pending.promise },
    });
    await waitFor(() => expect(app.requests()).toHaveLength(1));
    expect(screen.getByText("Retained private model")).toBeVisible();
    expect(retired).not.toHaveBeenCalled();
    await act(async () => pending.resolve(json(same)));
    await settled();
    expect(retired).not.toHaveBeenCalled();
  });

  it("rejects a probe started before a newer page", async () => {
    const old = Promise.withResolvers<Response>();
    const current = Promise.withResolvers<Response>();
    const retired = vi.fn<() => void>();
    const signals: (AbortSignal | null | undefined)[] = [];
    const app = renderApp(<Probe retired={retired} />, {
      routes: {
        [revisionPath]: (_url, init) => {
          signals.push(init?.signal);
          return signals.length === 1 ? old.promise : current.promise;
        },
      },
    });
    await waitFor(() => expect(signals).toHaveLength(1));
    app.rerender(
      <Probe presentation={{ ...page, authorization_revision: "a2" }} retired={retired} />,
    );
    await waitFor(() => expect(signals).toHaveLength(2));
    expect(signals[0]?.aborted).toBe(true);
    await act(async () => old.resolve(json({ ...same, authorization_revision: "obsolete" })));
    expect(retired).not.toHaveBeenCalled();
    await act(async () => current.resolve(json({ ...same, authorization_revision: "a2" })));
    await settled();
    expect(screen.getByText("Retained private model")).toBeVisible();
    expect(retired).not.toHaveBeenCalled();
  });

  it("rechecks an identical page receipt", async () => {
    const old = Promise.withResolvers<Response>();
    const current = Promise.withResolvers<Response>();
    const signals: (AbortSignal | null | undefined)[] = [];
    const app = renderApp(<Probe />, {
      seed: [[libraryBrowseKeys.pages(params), { pages: [page], pageParams: [null] }]],
      routes: {
        [revisionPath]: (_url, init) => {
          signals.push(init?.signal);
          return signals.length === 1 ? old.promise : current.promise;
        },
      },
    });
    await waitFor(() => expect(signals).toHaveLength(1));
    const retained = app.client.getQueryData(libraryBrowseKeys.pages(params));
    act(() =>
      app.client.setQueryData(libraryBrowseKeys.pages(params), {
        pages: [structuredClone(page)],
        pageParams: [null],
      }),
    );
    expect(app.client.getQueryData(libraryBrowseKeys.pages(params))).toBe(retained);
    await waitFor(() => expect(signals).toHaveLength(2));
    expect(signals[0]?.aborted).toBe(true);
    await act(async () => old.resolve(json({ ...same, authorization_revision: "obsolete" })));
    expect(screen.getByText("Retained private model")).toBeVisible();
    await act(async () => current.resolve(json(same)));
    await settled();
    expect(screen.queryByText("Refresh required")).toBeNull();
  });

  it("trusts a next page that names the authority the last probe observed", async () => {
    const app = renderApp(<Probe />, {
      seed: [[libraryBrowseKeys.pages(params), { pages: [page], pageParams: [null] }]],
      routes: { [revisionPath]: json(same) },
    });
    await settled();
    const probes = () => app.requests().filter((request) => request.url.endsWith("/revision"));
    expect(probes()).toHaveLength(1);
    const next = { ...page, items: [{ kind: "model" as const, model: aModelListItem({ id: 2 }) }] };
    act(() =>
      app.client.setQueryData(libraryBrowseKeys.pages(params), {
        pages: [page, next],
        pageParams: [null, "cursor-2"],
      }),
    );
    await new Promise((resolve) => setTimeout(resolve, 30));
    expect(probes()).toHaveLength(1);
  });

  describe("a next page served at newer revisions", () => {
    async function continueWith(next: LibraryBrowsePage, retired = vi.fn<() => void>()) {
      const first = { ...page, next_cursor: "cursor-2" };
      const app = renderApp(<Probe presentation={first} retired={retired} />, {
        seed: [[libraryBrowseKeys.pages(params), { pages: [first], pageParams: [null] }]],
        routes: { [revisionPath]: json(same) },
      });
      await settled();
      const observer = new InfiniteQueryObserver<
        LibraryBrowsePage,
        Error,
        InfiniteData<LibraryBrowsePage>,
        readonly unknown[],
        string | null
      >(app.client, {
        queryKey: libraryBrowseKeys.pages(params),
        queryFn: async () => next,
        initialPageParam: null,
        getNextPageParam: (served) => served.next_cursor,
      });
      await act(async () => {
        await observer.fetchNextPage();
      });
      const probes = app.requests().filter((request) => request.url.endsWith("/revision"));
      return { probes, retired };
    }

    it("judges the list by the page's own revisions without another probe", async () => {
      const { probes } = await continueWith({ ...page, browse_revision: "r2" });
      expect(await screen.findByText("Refresh required")).toBeVisible();
      expect(probes).toHaveLength(1);
    });

    it("retires private scope when the page names new access", async () => {
      const { probes, retired } = await continueWith({ ...page, authorization_revision: "a2" });
      await waitFor(() => expect(retired).toHaveBeenCalledOnce());
      expect(screen.queryByText("Retained private model")).toBeNull();
      expect(probes).toHaveLength(1);
    });

    it("learns newer revisions from another view's prefetched page", async () => {
      const app = renderApp(<Probe />, {
        seed: [[libraryBrowseKeys.pages(params), { pages: [page], pageParams: [null] }]],
        routes: { [revisionPath]: json(same) },
      });
      await settled();
      await act(async () => {
        await app.client.prefetchInfiniteQuery({
          queryKey: libraryBrowseKeys.pages({ ...params, collection: "parts" }),
          queryFn: async () => ({ ...page, browse_revision: "r2" }),
          initialPageParam: null,
        });
      });
      expect(await screen.findByText("Refresh required")).toBeVisible();
      expect(app.requests().filter((request) => request.url.endsWith("/revision"))).toHaveLength(1);
    });
  });

  it("checks authority when a next page names a different revision", async () => {
    const app = renderApp(<Probe />, {
      seed: [[libraryBrowseKeys.pages(params), { pages: [page], pageParams: [null] }]],
      routes: { [revisionPath]: json(same) },
    });
    await settled();
    const probes = () => app.requests().filter((request) => request.url.endsWith("/revision"));
    act(() =>
      app.client.setQueryData(libraryBrowseKeys.pages(params), {
        pages: [page, { ...page, authorization_revision: "a2" }],
        pageParams: [null, "cursor-2"],
      }),
    );
    await waitFor(() => expect(probes()).toHaveLength(2));
  });

  it("keeps authority successes outside browse receipts", async () => {
    const app = renderApp(<Probe />, { routes: { [revisionPath]: json(same) } });
    await settled();
    await new Promise((resolve) => setTimeout(resolve, 30));
    expect(app.requests()).toHaveLength(1);
  });

  it("coalesces resync while a probe is pending", async () => {
    const pending = Promise.withResolvers<Response>();
    const app = renderApp(<Probe />, { routes: { [revisionPath]: () => pending.promise } });
    await waitFor(() => expect(app.requests()).toHaveLength(1));
    socket.onopen?.();
    act(() => {
      socket.resync();
      socket.resync();
    });
    expect(app.requests()).toHaveLength(1);
    await act(async () => pending.resolve(json(same)));
    await settled();
  });

  it("probes once at the first positive ZIP progress instead of waiting for a poll", async () => {
    let current = same;
    const app = renderApp(<Probe />, { routes: { [revisionPath]: () => json(current) } });
    await settled();
    socket.onopen?.();
    current = { ...same, browse_revision: "r2" };
    act(() => {
      socket.progress();
      socket.progress();
    });
    await screen.findByText("Refresh required");
    act(() => socket.progress({ progress: 32 }));
    await settled();
    expect(app.requests()).toHaveLength(2);
  });

  it("checks ZIP progress after an older revision read already in flight", async () => {
    const pending = Promise.withResolvers<Response>();
    let reads = 0;
    const app = renderApp(<Probe />, {
      routes: {
        [revisionPath]: () => {
          reads += 1;
          if (reads === 2) return pending.promise;
          return json(reads === 1 ? same : { ...same, browse_revision: "r2" });
        },
      },
    });
    await settled();
    socket.onopen?.();
    act(() => socket.resync());
    await waitFor(() => expect(app.requests()).toHaveLength(2));
    act(() => {
      socket.progress();
      socket.progress({ progress: 20 });
    });
    await act(async () => pending.resolve(json(same)));
    expect(await screen.findByText("Refresh required")).toBeVisible();
    expect(app.requests()).toHaveLength(3);
  });

  it("keeps the selection probe budget through resync with no confirmed additions", async () => {
    const app = renderApp(<Probe />, { routes: { [revisionPath]: json(same) } });
    await settled();
    socket.onopen?.();
    // A failed or duplicate entry advances processed progress with no new Model.
    act(() => socket.progress());
    await waitFor(() => expect(app.requests()).toHaveLength(2));
    await settled();
    expect(screen.queryByText("Refresh required")).toBeNull();

    act(() => socket.resync());
    await waitFor(() => expect(app.requests()).toHaveLength(3));
    await settled();
    act(() => socket.progress({ progress: 20 }));
    await settled();
    expect(app.requests()).toHaveLength(3);
  });

  it("checks a sole ZIP member while the selection is still running", async () => {
    const app = renderApp(<Probe />, { routes: { [revisionPath]: json(same) } });
    await settled();
    socket.onopen?.();
    act(() => {
      socket.progress({ progress: 100 });
      socket.progress({ progress: 100 });
    });
    await settled();
    expect(app.requests()).toHaveLength(2);
  });

  it("recognizes a ZIP retry when the task snapshot supplied the missing terminal notice", async () => {
    const app = renderApp(<Probe />, { routes: { [revisionPath]: json(same) } });
    await settled();
    socket.onopen?.();
    act(() => socket.progress());
    await waitFor(() => expect(app.requests()).toHaveLength(2));
    await settled();
    act(() => socket.resync());
    await waitFor(() => expect(app.requests()).toHaveLength(3));
    await settled();
    act(() => {
      window.dispatchEvent(
        new CustomEvent("printstash:import-job-terminal", {
          detail: aJob({ job_id: "zip", kind: "ingestion.archive_selection", state: "failed" }),
        }),
      );
      socket.progress();
    });
    await settled();
    expect(app.requests()).toHaveLength(4);
  });

  it("does not probe for inspection, hidden tasks or unconfirmed progress", async () => {
    const app = renderApp(<Probe />, { routes: { [revisionPath]: json(same) } });
    await settled();
    socket.onopen?.();
    act(() => {
      socket.progress({ kind: "ingestion.archive_inspect" });
      socket.progress({ state: "queued" });
      socket.progress({ task_visible: false });
      for (const progress of [null, 0, -1, 101, "2"]) socket.progress({ progress });
      focusManager.setFocused(false);
      socket.progress();
    });
    await settled();
    expect(app.requests()).toHaveLength(1);
    expect(screen.queryByText("Refresh required")).toBeNull();
  });

  it("checks interleaved selections and a retry separately", async () => {
    const app = renderApp(<Probe />, { routes: { [revisionPath]: () => json(same) } });
    await settled();
    socket.onopen?.();
    for (const [i, job_id] of ["zip", "other"].entries()) {
      act(() => socket.progress({ job_id }));
      await waitFor(() => expect(app.requests()).toHaveLength(i + 2));
      await settled();
    }
    act(() => {
      socket.progress({ progress: 75 });
      socket.progress({ job_id: "other", progress: 50 });
    });
    await settled();
    expect(app.requests()).toHaveLength(3);
    act(() => {
      socket.progress({ state: "failed" });
      socket.progress({ progress: 3 });
    });
    await waitFor(() => expect(app.requests()).toHaveLength(4));
    await settled();
    expect(screen.queryByText("Refresh required")).toBeNull();
  });

  it("retires private output if the first ZIP progress uncovers an access change", async () => {
    let current = same;
    const retired = vi.fn<() => void>();
    renderApp(<Probe retired={retired} />, { routes: { [revisionPath]: () => json(current) } });
    await settled();
    socket.onopen?.();
    current = { ...same, authorization_revision: "changed" };
    act(() => socket.progress());
    await waitFor(() => expect(retired).toHaveBeenCalledOnce());
    expect(screen.queryByText("Retained private model")).toBeNull();
    expect(screen.queryByText("Refresh required")).toBeNull();
  });

  it("checks authority after focus returns", async () => {
    const app = renderApp(<Probe />, { routes: { [revisionPath]: json(same) } });
    await settled();
    act(() => focusManager.setFocused(false));
    act(() => focusManager.setFocused(true));
    await waitFor(() => expect(app.requests()).toHaveLength(2));
  });

  it("checks authority after reconnect", async () => {
    const app = renderApp(<Probe />, { routes: { [revisionPath]: json(same) } });
    await settled();
    act(() => onlineManager.setOnline(false));
    act(() => onlineManager.setOnline(true));
    await waitFor(() => expect(app.requests()).toHaveLength(2));
  });

  it("polls only while foregrounded", async () => {
    vi.useFakeTimers();
    const app = renderApp(<Probe />, { routes: { [revisionPath]: json(same) } });
    await act(async () => vi.advanceTimersByTimeAsync(1));
    expect(screen.getByText("Settled")).toBeVisible();
    await act(async () => vi.advanceTimersByTimeAsync(10_000));
    expect(app.requests()).toHaveLength(2);
    act(() => focusManager.setFocused(false));
    await act(async () => vi.advanceTimersByTimeAsync(60_000));
    expect(app.requests()).toHaveLength(2);
  });

  it("cancels a probe when its last view unmounts", async () => {
    const pending = Promise.withResolvers<Response>();
    let signal: AbortSignal | null | undefined;
    const app = renderApp(<Probe />, {
      routes: {
        [revisionPath]: (_url, init) => {
          signal = init?.signal;
          return pending.promise;
        },
      },
    });
    await waitFor(() => expect(signal).toBeDefined());
    app.unmount();
    expect(signal?.aborted).toBe(true);
    await act(async () => pending.resolve(json(same)));
  });

  it("rejects a late retired session response", async () => {
    const pending = Promise.withResolvers<Response>();
    const retired = vi.fn<() => void>();
    let signal: AbortSignal | null | undefined;
    renderApp(<Probe retired={retired} />, {
      routes: {
        [revisionPath]: (_url, init) => {
          signal = init?.signal;
          return pending.promise;
        },
      },
    });
    await waitFor(() => expect(signal).toBeDefined());
    act(() => clearLogin());
    expect(signal?.aborted).toBe(true);
    await act(async () => pending.resolve(json({ ...same, authorization_revision: "obsolete" })));
    expect(retired).not.toHaveBeenCalled();
    expect(screen.queryByText("Refresh required")).toBeNull();
  });

  it("retains private output when revision lookup fails", async () => {
    renderApp(<Probe />, { routes: { [revisionPath]: json({ detail: "unavailable" }, 503) } });
    expect(await screen.findByText("Revision unavailable")).toBeVisible();
    expect(screen.getByText("Retained private model")).toBeVisible();
  });

  it("delegates explicit refresh to the browse owner", async () => {
    const refresh = vi.fn<() => void>();
    const app = renderApp(<Probe refresh={refresh} />, {
      routes: { [revisionPath]: json({ ...same, browse_revision: "r2" }) },
    });
    await screen.findByText("Refresh required");
    await userEvent.click(screen.getByRole("button", { name: "Refresh" }));
    expect(refresh).toHaveBeenCalledOnce();
    expect(app.requests()).toHaveLength(1);
  });

  it("rechecks the same cached page on remount", async () => {
    const next = Promise.withResolvers<Response>();
    const app = renderApp(<Probe />, {
      routes: { [revisionPath]: json({ ...same, browse_revision: "r2" }) },
    });
    await screen.findByText("Refresh required");
    app.rerender(<></>);
    app.route({ [revisionPath]: () => next.promise });
    app.rerender(<Probe />);
    await waitFor(() => expect(app.requests()).toHaveLength(2));
    expect(screen.queryByText("Refresh required")).toBeNull();
    await act(async () => next.resolve(json(same)));
    await settled();
    expect(screen.queryByText("Refresh required")).toBeNull();
  });

  it("checks authority after a settled resync", async () => {
    const app = renderApp(<Probe />, { routes: { [revisionPath]: json(same) } });
    await settled();
    socket.onopen?.();
    act(() => socket.resync());
    await waitFor(() => expect(app.requests()).toHaveLength(2));
  });

  it("preserves pending list reads on ordinary revision change", async () => {
    const authority = Promise.withResolvers<Response>();
    const list = Promise.withResolvers<Response>();
    let signal: AbortSignal | null | undefined;
    renderApp(<Probe />, {
      routes: {
        [revisionPath]: () => authority.promise,
        "GET /private/list": (_url, init) => {
          signal = init?.signal;
          return list.promise;
        },
      },
    });
    const read = getJson<string[]>("/private/list");
    await act(async () => authority.resolve(json({ ...same, browse_revision: "r2" })));
    await screen.findByText("Refresh required");
    expect(signal?.aborted).toBe(false);
    await act(async () => list.resolve(json(["Still authorized"])));
    expect(await read).toEqual(["Still authorized"]);
  });

  it("retires pending private reads on authorization change", async () => {
    const authority = Promise.withResolvers<Response>();
    const list = Promise.withResolvers<Response>();
    let signal: AbortSignal | null | undefined;
    renderApp(<Probe />, {
      routes: {
        [revisionPath]: () => authority.promise,
        "GET /private/list": (_url, init) => {
          signal = init?.signal;
          return list.promise;
        },
      },
    });
    const read = getJson<string[]>("/private/list").catch((error: Error) => error);
    await act(async () => authority.resolve(json({ ...same, authorization_revision: "a2" })));
    await waitFor(() => expect(signal?.aborted).toBe(true));
    await act(async () => list.resolve(json(["Must disappear"])));
    expect(await read).toMatchObject({ name: "AbortError" });
  });

  it("revokes mounted asset leases on authorization change", async () => {
    const revoked = vi.fn<(url: string) => void>();
    vi.stubGlobal("URL", { createObjectURL: () => "blob:private", revokeObjectURL: revoked });
    const authority = Promise.withResolvers<Response>();
    renderApp(<Probe />, {
      routes: {
        [revisionPath]: () => authority.promise,
        "GET /private/thumbnail": new Response("image bytes"),
      },
    });
    const lease = acquireAssetUrl("/private/thumbnail");
    expect(await lease.url).toBe("blob:private");
    await act(async () => authority.resolve(json({ ...same, authorization_revision: "a2" })));
    await waitFor(() => expect(peekCachedAssetUrl("/private/thumbnail")).toBeNull());
    expect(revoked).toHaveBeenCalledWith("blob:private");
    lease.release();
  });

  it.each([
    { label: "missing authorization", payload: { browse_revision: "r1" } },
    { label: "null authority", payload: null },
    { label: "non-string revision", payload: { ...same, browse_revision: 1 } },
    { label: "empty token", payload: { ...same, authorization_revision: "" } },
  ])("retains private output for malformed authority responses ($label)", async ({ payload }) => {
    const retired = vi.fn<() => void>();
    renderApp(<Probe retired={retired} />, { routes: { [revisionPath]: json(payload) } });
    expect(await screen.findByText("Revision unavailable")).toBeVisible();
    expect(screen.getByText("Retained private model")).toBeVisible();
    expect(retired).not.toHaveBeenCalled();
  });

  it("shares authority requests between mounted views", async () => {
    const pending = Promise.withResolvers<Response>();
    const app = renderApp(
      <>
        <Probe />
        <Probe />
      </>,
      { routes: { [revisionPath]: () => pending.promise } },
    );
    await waitFor(() => expect(app.requests()).toHaveLength(1));
    await act(async () => pending.resolve(json(same)));
    await waitFor(() => expect(screen.getAllByText("Settled")).toHaveLength(2));
    expect(app.requests()).toHaveLength(1);
  });

  it.each([
    { label: "null page", presentation: null, enabled: true },
    { label: "disabled hook", presentation: page, enabled: false },
  ])("skips checks without an active presentation ($label)", async ({ presentation, enabled }) => {
    const app = renderApp(<Probe presentation={presentation} enabled={enabled} />);
    await settled();
    expect(app.requests()).toHaveLength(0);
  });
});

describe("settle cadence", () => {
  /** Settle times when every settle is followed by another change ``lag`` later. */
  function busy(first: number, settles: number, lag: number) {
    let cadence = QUIET_CADENCE;
    let now = first;
    const at: number[] = [];
    for (let index = 0; index < settles; index++) {
      const next = settleDelay(cadence, now);
      cadence = afterSettle(next.interval, now + next.wait);
      at.push(cadence.at);
      now = cadence.at + lag;
    }
    return at;
  }

  it("settles a first change promptly", () => {
    expect(settleDelay(QUIET_CADENCE, 60_000).wait).toBe(800);
  });

  it("backs off to thirty-two seconds while the catalog keeps changing", () => {
    const at = busy(60_000, 6, 1000);

    expect(at[0]).toBe(60_800);
    expect(at.slice(1).map((time, index) => time - at[index])).toEqual([
      4000, 8000, 16_000, 32_000, 32_000,
    ]);
  });

  it("settles promptly again after a quiet period", () => {
    const cadence = { at: 100_000, interval: 32_000 };

    expect(settleDelay(cadence, 164_001)).toEqual({ at: 100_000, interval: 2000, wait: 800 });
    expect(settleDelay(cadence, 164_000)).toEqual({ at: 100_000, interval: 32_000, wait: 800 });
  });
});

describe("scrollQuietWait", () => {
  it("settles at once when the reader has not scrolled", () => {
    expect(scrollQuietWait(Number.NEGATIVE_INFINITY, 10_000)).toBe(0);
  });

  it("waits until the reader has been still for the quiet period", () => {
    expect(scrollQuietWait(10_000, 10_250)).toBe(SETTLE_SCROLL_QUIET_MS - 250);
    expect(scrollQuietWait(10_000, 10_000 + SETTLE_SCROLL_QUIET_MS)).toBe(0);
  });
});
