/** A retired inbox acknowledgement cannot cancel or replace reads from the next private incarnation. */
import { onlineManager } from "@tanstack/react-query";
import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { clearLogin } from "@/lib/auth-store";
import { getSessionVersion } from "@/lib/session-transport";
import { json, renderApp } from "@/test-support/render";
import { FROZEN_NOW } from "@/test-support/factories";
import {
  useInboxCount,
  inboxKeys,
  useInboxItem,
  useInboxCommands,
  inboxApi,
  useInboxSnapshot,
} from "@/lib/queries/inbox";
import type { InboxItem } from "@/types";
const sourceUrl = "https://example.test/model";
const item: InboxItem = {
  id: 1,
  owner_user_id: 1,
  source_kind: "url",
  source_url: sourceUrl,
  display_title: "Earlier inbox",
  source_hostname: "example.test",
  state: "review",
  manifest: { kind: "direct" },
  target_collection_id: null,
  requested_tags: [],
  data_unreadable: false,
  job_id: null,
  resulting_model_id: null,
  resulting_multipart_model_id: null,
  grouping: "separate",
  results: [],
  error_code: null,
  retryable: false,
  attempt_count: 0,
  created_at: FROZEN_NOW,
  updated_at: FROZEN_NOW,
  completed_at: null,
  completion: null,
};
const KINDS = ["dismiss", "batch", "batch-dismiss", "retry", "update", "import"] as const;
type Kind = (typeof KINDS)[number];
function Editor({ kind }: { kind: Kind }) {
  const read = useInboxItem(1, inboxApi, false);
  const commands = useInboxCommands();
  function save() {
    const session = getSessionVersion();
    switch (kind) {
      case "dismiss":
        commands.dismiss.mutate({ id: 1, session });
        break;
      case "batch":
        commands.batch.mutate({ payload: { item_ids: [1], action: "retry" }, session });
        break;
      case "batch-dismiss":
        commands.batch.mutate({ payload: { item_ids: [1], action: "dismiss" }, session });
        break;
      case "retry":
        commands.retry.mutate({ id: 1, session });
        break;
      case "update":
        commands.update.mutate({ id: 1, payload: { title: "Saved" }, session });
        break;
      case "import":
        commands.import.mutate({ id: 1, selectedIds: [], session });
        break;
    }
  }
  return (
    <>
      <p>{read.data?.display_title}</p>
      <button onClick={save}>Save</button>
    </>
  );
}
function renderCommand(kind: Kind) {
  return renderApp(<Editor kind={kind} />, {
    routes: {
      "GET /api/v1/inbox/1": json(item),
      "DELETE /api/v1/inbox/1": json(null, 204),
      "POST /api/v1/inbox/batch": json([{ ...item, display_title: "Saved" }]),
      "POST /api/v1/inbox/1": json({ ...item, display_title: "Saved" }),
      "PATCH /api/v1/inbox/1": json({ ...item, display_title: "Saved" }),
    },
  });
}

afterEach(() => vi.restoreAllMocks());
describe("confirmed inbox captures", () => {
  it("adds the new capture to the review queue before the background read finishes", async () => {
    const refetch = Promise.withResolvers<Response>();
    let reads = 0;
    function Queue() {
      const { data } = useInboxSnapshot();
      const { capture } = useInboxCommands();
      return (
        <>
          {data?.length === 0 && <p>Empty queue</p>}
          {data?.map((row) => (
            <p key={row.id}>{row.display_title}</p>
          ))}
          <button onClick={() => capture.mutate({ url: sourceUrl, session: getSessionVersion() })}>
            Capture for review
          </button>
        </>
      );
    }
    const app = renderApp(
      <>
        <Queue />
        <Badge />
      </>,
      {
        routes: {
          "GET /api/v1/inbox/count": json(0),
          "GET /api/v1/inbox": () => (++reads === 1 ? json([]) : refetch.promise),
          "POST /api/v1/inbox": json(item, 201),
        },
      },
    );
    await screen.findByText("Empty queue");
    app.route({ "GET /api/v1/inbox/count": json(1) });
    try {
      fireEvent.click(screen.getByRole("button", { name: "Capture for review" }));
      expect(await screen.findByText(item.display_title!)).toBeVisible();
      expect(await screen.findByText("1")).toBeVisible();
    } finally {
      refetch.resolve(json([item]));
    }
  });
});
describe("retired inbox acknowledgements", () => {
  it.each(KINDS.map((kind) => ({ kind })))(
    "leaves a new inbox read active after retired $kind acknowledgement",
    async ({ kind }) => {
      const app = renderCommand(kind);
      await screen.findByText("Earlier inbox");
      const cache = app.client.getMutationCache();
      const previousSuccess = cache.config.onSuccess;
      const previousSettled = cache.config.onSettled;
      const entered = Promise.withResolvers<void>();
      const resume = Promise.withResolvers<void>();
      const settled = Promise.withResolvers<void>();
      cache.config.onSuccess = async () => {
        entered.resolve();
        await resume.promise;
      };
      cache.config.onSettled = () => settled.resolve();
      const currentRead = Promise.withResolvers<Response>();
      let signal: AbortSignal | null | undefined;
      try {
        fireEvent.click(screen.getByRole("button", { name: "Save" }));
        await entered.promise;
        app.unmount();
        clearLogin();
        renderApp(<Editor kind={kind} />, {
          routes: {
            "GET /api/v1/inbox/1": (_url, init) => {
              signal = init?.signal;
              return currentRead.promise;
            },
          },
        });
        await waitFor(() => expect(signal).toBeDefined());
        await act(async () => {
          resume.resolve();
          await settled.promise;
        });
        expect(signal?.aborted).toBe(false);
        await act(async () =>
          currentRead.resolve(json({ ...item, display_title: "Current inbox" })),
        );
        expect(await screen.findByText("Current inbox")).toBeVisible();
      } finally {
        cache.config.onSuccess = previousSuccess;
        cache.config.onSettled = previousSettled;
        resume.resolve();
        currentRead.resolve(json({ ...item, display_title: "Current inbox" }));
      }
    },
  );
  it("discards an inbox acknowledgement after cancellation retires", async () => {
    const app = renderCommand("update");
    await screen.findByText("Earlier inbox");
    const cache = app.client.getMutationCache();
    const previousSettled = cache.config.onSettled;
    const settled = Promise.withResolvers<void>();
    cache.config.onSettled = () => settled.resolve();
    const paused = Promise.withResolvers<void>();
    const cancel = app.client.cancelQueries.bind(app.client);
    const spy = vi.spyOn(app.client, "cancelQueries");
    spy.mockImplementationOnce(cancel);
    spy.mockImplementationOnce(() => paused.promise);
    try {
      fireEvent.click(screen.getByRole("button", { name: "Save" }));
      await waitFor(() => expect(spy).toHaveBeenCalledTimes(2));
      await act(async () => {
        app.unmount();
        clearLogin();
        paused.resolve();
        await settled.promise;
      });
      expect(app.client.getQueriesData({ queryKey: ["inbox"] })).toEqual([]);
    } finally {
      cache.config.onSettled = previousSettled;
      paused.resolve();
    }
  });
  it("rejects an empty inbox batch after cancellation retires", async () => {
    const app = renderCommand("batch");
    app.route({ "POST /api/v1/inbox/batch": json([]) });
    await screen.findByText("Earlier inbox");
    const cache = app.client.getMutationCache();
    const previousSettled = cache.config.onSettled;
    const settled = Promise.withResolvers<unknown>();
    cache.config.onSettled = (_data, error) => settled.resolve(error);
    const paused = Promise.withResolvers<void>();
    const cancel = app.client.cancelQueries.bind(app.client);
    const spy = vi
      .spyOn(app.client, "cancelQueries")
      .mockImplementationOnce(cancel)
      .mockImplementationOnce(() => paused.promise);
    try {
      fireEvent.click(screen.getByRole("button", { name: "Save" }));
      await waitFor(() => expect(spy).toHaveBeenCalledTimes(2));
      await act(async () => {
        app.unmount();
        clearLogin();
        paused.resolve();
      });
      expect(await settled.promise).toMatchObject({ name: "AbortError" });
    } finally {
      cache.config.onSettled = previousSettled;
      paused.resolve();
    }
  });
});

function Badge() {
  const count = useInboxCount(true);
  return <output>{count.data}</output>;
}

describe("navigation count", () => {
  it("keeps the previous total until a failed refresh recovers on reconnect", async () => {
    const app = renderApp(<Badge />, { routes: { "GET /api/v1/inbox/count": json(1) } });
    await screen.findByText("1");
    app.route({ "GET /api/v1/inbox/count": json({ detail: "offline" }, 503) });
    await act(() => app.client.invalidateQueries({ queryKey: inboxKeys.snapshots }));
    expect(app.client.getQueryState(inboxKeys.count)?.status).toBe("error");
    expect(screen.getByText("1")).toBeVisible();
    onlineManager.setOnline(false);
    try {
      app.route({ "GET /api/v1/inbox/count": json(0) });
      onlineManager.setOnline(true);
      expect(await screen.findByText("0")).toBeVisible();
    } finally {
      onlineManager.setOnline(true);
    }
  });

  function History() {
    const history = useInboxSnapshot();
    return (
      <>
        {history.isError && <p>Unavailable</p>}
        <p>{history.data?.[0]?.display_title}</p>
        <Badge />
      </>
    );
  }

  it("keeps a cached history from replacing a fresh count", async () => {
    renderApp(<History />, {
      seed: [[inboxKeys.history, [item]]],
      routes: { "GET /api/v1/inbox/count": json(2) },
    });
    expect(await screen.findByText("2")).toBeVisible();
  });

  it("keeps the count request live when a cached history fails to refresh", async () => {
    const delayed = Promise.withResolvers<Response>();
    const app = renderApp(<History />, {
      seed: [[inboxKeys.history, [item]]],
      routes: {
        "GET /api/v1/inbox/count": () => delayed.promise,
        "GET /api/v1/inbox": json({ detail: "offline" }, 503),
      },
    });
    try {
      await act(() => app.client.invalidateQueries({ queryKey: inboxKeys.history }));
      await screen.findByText("Unavailable");
    } finally {
      await act(async () => delayed.resolve(json(2)));
    }
    expect(await screen.findByText("2")).toBeVisible();
  });

  it("keeps a newer count when an older history arrives late", async () => {
    const delayed = Promise.withResolvers<Response>();
    const started = Promise.withResolvers<void>();
    const app = renderApp(<History />, {
      routes: {
        "GET /api/v1/inbox/count": json(1),
        "GET /api/v1/inbox": json([item]),
      },
    });
    await screen.findByText("1");
    app.route({
      "GET /api/v1/inbox": () => {
        started.resolve();
        return delayed.promise;
      },
      "GET /api/v1/inbox/count": json(0),
    });
    const history = app.client.invalidateQueries({ queryKey: inboxKeys.history });
    try {
      await started.promise;
      await act(() => app.client.invalidateQueries({ queryKey: inboxKeys.count }));
      await screen.findByText("0");
    } finally {
      await act(async () => {
        delayed.resolve(json([{ ...item, display_title: "Older history" }]));
        await history;
      });
    }
    await screen.findByText("Older history");
    expect(app.client.getQueryData(inboxKeys.count)).toBe(0);
  });

  it("uses a refreshed history even when an earlier count arrives late", async () => {
    const delayed = Promise.withResolvers<Response>();
    const started = Promise.withResolvers<void>();
    const app = renderApp(<History />, {
      routes: {
        "GET /api/v1/inbox/count": json(1),
        "GET /api/v1/inbox": json([item]),
      },
    });
    await screen.findByText("1");
    app.route({
      "GET /api/v1/inbox/count": () => {
        started.resolve();
        return delayed.promise;
      },
      "GET /api/v1/inbox": json([
        { ...item, state: "completed" },
        { ...item, id: 2, state: "dismissed" },
      ]),
    });
    try {
      void app.client.invalidateQueries({ queryKey: inboxKeys.count });
      await started.promise;
      await act(() => app.client.invalidateQueries({ queryKey: inboxKeys.history }));
      await screen.findByText("0");
    } finally {
      await act(async () => delayed.resolve(json(1)));
    }
    expect(screen.getByText("0")).toBeVisible();
  });

  it("refreshes the total on detail completion without a list", async () => {
    const app = renderApp(
      <>
        <Badge />
        <Editor kind="import" />
      </>,
      {
        routes: {
          "GET /api/v1/inbox/count": json(1),
          "GET /api/v1/inbox/1": json(item),
        },
      },
    );
    await screen.findByText("1");
    await screen.findByText(item.display_title!);
    app.route({
      "GET /api/v1/inbox/count": json(0),
      "GET /api/v1/inbox/1": json({ ...item, state: "completed" }),
    });
    await act(() => app.client.invalidateQueries({ queryKey: inboxKeys.detail(1) }));
    expect(await screen.findByText("0")).toBeVisible();
  });

  it.each(["dismiss", "batch-dismiss"] as const)(
    "refreshes the total after %s with an outdated active history",
    async (kind) => {
      const app = renderApp(
        <>
          <History />
          <Editor kind={kind} />
        </>,
        {
          routes: {
            "GET /api/v1/inbox": json([item]),
            "GET /api/v1/inbox/1": json(item),
            "GET /api/v1/inbox/count": json(1),
            "DELETE /api/v1/inbox/1": json(null, 204),
            "POST /api/v1/inbox/batch": json([]),
          },
        },
      );
      await waitFor(() => expect(screen.getAllByText(item.display_title!)).toHaveLength(2));
      app.route({ "GET /api/v1/inbox/count": json(2) });
      await act(() => app.client.invalidateQueries({ queryKey: inboxKeys.count }));
      await screen.findByText("2");
      app.route({ "GET /api/v1/inbox/count": json(1) });
      fireEvent.click(screen.getByRole("button", { name: "Save" }));
      await waitFor(() => expect(app.client.getQueryData(inboxKeys.history)).toEqual([]));
      expect(await screen.findByText("1")).toBeVisible();
    },
  );

  it("refreshes the standalone total after batch dismissal", async () => {
    const app = renderApp(
      <>
        <Badge />
        <Editor kind="batch-dismiss" />
      </>,
      {
        seed: [[inboxKeys.history, [item]]],
        routes: {
          "GET /api/v1/inbox/count": json(2),
          "GET /api/v1/inbox/1": json(item),
          "POST /api/v1/inbox/batch": json([]),
        },
      },
    );
    await screen.findByText("2");
    app.route({ "GET /api/v1/inbox/count": json(1) });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText("1")).toBeVisible();
  });

  it("discards a delayed total after logout", async () => {
    const delayed = Promise.withResolvers<Response>();
    let signal: AbortSignal | null | undefined;
    const app = renderApp(<Badge />, {
      routes: {
        "GET /api/v1/inbox/count": (_url, init) => {
          signal = init?.signal;
          return delayed.promise;
        },
      },
    });
    await waitFor(() => expect(signal).toBeDefined());
    app.unmount();
    clearLogin();
    await act(async () => delayed.resolve(json(1)));
    expect(signal?.aborted).toBe(true);
    expect(app.client.getQueriesData({ queryKey: inboxKeys.all })).toEqual([]);
  });
});
