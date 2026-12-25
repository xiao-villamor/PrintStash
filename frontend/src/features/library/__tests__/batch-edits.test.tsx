/** Batch undo belongs to the original selection and its confirmed server versions. */
import { act, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi, type MockInstance } from "vitest";
import { clearLogin } from "@/lib/auth-store";
import { queryClient, queryKeys } from "@/lib/query-client";
import { anEditingBase, aModelListItem } from "@/test-support/factories";
import { json, renderApp, type RouteTable } from "@/test-support/render";
import {
  moveLibraryModels,
  restoreLibraryModels,
  tagLibraryModels,
  trashLibraryModels,
} from "../batch-edits";

const accepted = {
  succeeded_ids: [1],
  succeeded_count: 1,
  succeeded_versions: { 1: anEditingBase({ edit_version: 9 }) },
  failed: [],
  failed_count: 0,
};

describe("conditional Library batch edits", () => {
  it("undoes a move against its acknowledged versions", async () => {
    const app = renderApp(<div />, {
      routes: { "POST /api/v1/models/batch/move": json(accepted) },
    });
    const receipt = await moveLibraryModels(
      queryClient,
      [aModelListItem({ id: 1, collection: "original", edit_version: 3 })],
      "destination",
    );
    app.route({
      "POST /api/v1/models/batch/move": json({
        ...accepted,
        succeeded_versions: { 1: anEditingBase({ edit_version: 10 }) },
      }),
    });
    await receipt.undo();
    const bodies = app.requestsWithMethod("POST").map((request) => JSON.parse(request.body));
    expect(bodies).toEqual([
      {
        model_ids: [1],
        collection: "destination",
        expected_versions: { 1: anEditingBase({ edit_version: 3 }) },
      },
      {
        model_ids: [1],
        collection: "original",
        expected_versions: { 1: anEditingBase({ edit_version: 9 }) },
      },
    ]);
  });

  it("undoes tags against the acknowledged version", async () => {
    let version: string | null = null;
    const app = renderApp(<div />, {
      routes: {
        "POST /api/v1/models/batch/tags": json(accepted),
        "PATCH /api/v1/models/1": (_url, init) => {
          version = new Headers(init?.headers).get("If-Match");
          return json({ id: 1, ...anEditingBase({ edit_version: 12 }) });
        },
      },
    });
    const receipt = await tagLibraryModels(
      queryClient,
      [aModelListItem({ id: 1, tags: ["original"] })],
      ["new"],
      [],
    );
    await receipt.undo();
    expect(version).toBe('"model-1-eaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa-v9"');
    expect(JSON.parse(app.requestsWithMethod("PATCH")[0].body)).toEqual({ tags: ["original"] });
  });

  it("retains a concurrent change when undo conflicts", async () => {
    const app = renderApp(<div />, {
      routes: {
        "POST /api/v1/models/batch/tags": json(accepted),
        "PATCH /api/v1/models/1": json({ detail: "edit_conflict" }, 412),
      },
    });
    const receipt = await tagLibraryModels(queryClient, [aModelListItem({ id: 1 })], ["new"], []);
    const result = await receipt.undo();
    expect(result.result.failed).toEqual([{ model_id: 1, reason: "edit_conflict" }]);
    expect(result.result.succeeded_count).toBe(0);
    expect(app.requestsWithMethod("PATCH")).toHaveLength(1);
  });

  it("excludes failed rows from undo", async () => {
    const app = renderApp(<div />, {
      routes: {
        "POST /api/v1/models/batch/move": json({
          ...accepted,
          failed: [{ model_id: 2, reason: "edit_conflict" }],
          failed_count: 1,
        }),
      },
    });
    const receipt = await moveLibraryModels(
      queryClient,
      [aModelListItem({ id: 1 }), aModelListItem({ id: 2 })],
      "destination",
    );
    app.route({
      "POST /api/v1/models/batch/move": json({
        ...accepted,
        succeeded_versions: { 1: anEditingBase({ edit_version: 10 }) },
      }),
    });
    await receipt.undo();
    expect(JSON.parse(app.requestsWithMethod("POST")[1].body).model_ids).toEqual([1]);
  });

  it("stops remaining chunks after session retirement", async () => {
    let answer!: (response: Response) => void;
    const pending = new Promise<Response>((resolve) => {
      answer = resolve;
    });
    const app = renderApp(<div />, { routes: { "POST /api/v1/models/batch/move": () => pending } });
    const models = Array.from({ length: 501 }, (_, index) => aModelListItem({ id: index + 1 }));
    const move = moveLibraryModels(queryClient, models, "destination");
    const rejected = move.catch((error: Error) => error);
    act(() => clearLogin());
    answer(json(accepted));
    expect(await rejected).toMatchObject({
      name: "AbortError",
      message: "request_session_changed",
    });
    expect(app.requestsWithMethod("POST")).toHaveLength(1);
  });

  it("refuses an undo from a retired session", async () => {
    const app = renderApp(<div />, {
      routes: { "POST /api/v1/models/batch/move": json(accepted) },
    });
    const receipt = await moveLibraryModels(
      queryClient,
      [aModelListItem({ id: 1 })],
      "destination",
    );
    act(() => clearLogin());
    await expect(receipt.undo()).rejects.toThrow("request_session_changed");
    expect(app.requestsWithMethod("POST")).toHaveLength(1);
  });

  it("preserves partial results across the batch boundary", async () => {
    const app = renderApp(<div />, {
      routes: { "POST /api/v1/models/batch/move": json(accepted) },
    });
    const models = Array.from({ length: 501 }, (_, index) => aModelListItem({ id: index + 1 }));
    app.route({
      "POST /api/v1/models/batch/move": (_url, init) => {
        const ids: number[] = JSON.parse(String(init?.body)).model_ids;
        return json({
          succeeded_ids: ids,
          succeeded_count: ids.length,
          succeeded_versions: Object.fromEntries(
            ids.map((id) => [id, anEditingBase({ edit_version: 9 })]),
          ),
          failed: [],
          failed_count: 0,
        });
      },
    });
    const receipt = await moveLibraryModels(queryClient, models, "destination");
    expect(
      app.requestsWithMethod("POST").map((request) => JSON.parse(request.body).model_ids.length),
    ).toEqual([500, 1]);
    expect(receipt.result.succeeded_ids).toEqual(models.map((model) => model.id));
    expect(receipt.result.succeeded_versions[501]).toEqual(anEditingBase({ edit_version: 9 }));
  });
  it.each([
    {
      label: "move",
      path: "move",
      run: (models: ReturnType<typeof aModelListItem>[]) =>
        moveLibraryModels(queryClient, models, "destination"),
    },
    {
      label: "tags",
      path: "tags",
      run: (models: ReturnType<typeof aModelListItem>[]) =>
        tagLibraryModels(queryClient, models, ["new"], []),
    },
  ])(
    "preserves confirmed receipts when a later $label request is unconfirmed",
    async ({ path, run }) => {
      const models = Array.from({ length: 1001 }, (_, index) => aModelListItem({ id: index + 1 }));
      const ids = models.slice(0, 500).map((model) => model.id);
      let calls = 0;
      const app = renderApp(<div />, {
        routes: {
          [`POST /api/v1/models/batch/${path}`]: () =>
            ++calls === 1
              ? json({
                  succeeded_ids: ids,
                  succeeded_count: 500,
                  succeeded_versions: Object.fromEntries(
                    ids.map((id) => [id, anEditingBase({ edit_version: 9 })]),
                  ),
                  failed: [],
                  failed_count: 0,
                })
              : json({ detail: "unavailable" }, 503),
        },
      });

      const receipt = await run(models);

      expect(receipt.result.succeeded_ids).toEqual(ids);
      expect(receipt.result.succeeded_versions[500]).toEqual(anEditingBase({ edit_version: 9 }));
      expect(receipt.completion).toMatchObject({
        status: "interrupted",
        unconfirmedIds: models.slice(500, 1000).map((model) => model.id),
        unattemptedIds: [1001],
      });
      expect(app.requestsWithMethod("POST")).toHaveLength(2);
    },
  );

  it("undoes only confirmed rows from an interrupted batch", async () => {
    const models = Array.from({ length: 501 }, (_, index) =>
      aModelListItem({ id: index + 1, collection: "original" }),
    );
    let calls = 0;
    const app = renderApp(<div />, {
      routes: {
        "POST /api/v1/models/batch/move": () =>
          ++calls === 1
            ? json({
                ...accepted,
                failed: models
                  .slice(1, 500)
                  .map((model) => ({ model_id: model.id, reason: "edit_conflict" })),
                failed_count: 499,
              })
            : json({ detail: "unavailable" }, 503),
      },
    });
    const receipt = await moveLibraryModels(queryClient, models, "destination");
    app.route({
      "POST /api/v1/models/batch/move": json({
        ...accepted,
        succeeded_versions: { 1: anEditingBase({ edit_version: 12 }) },
      }),
    });

    const undone = await receipt.undo();

    expect(undone.result.succeeded_ids).toEqual([1]);
    expect(JSON.parse(app.requestsWithMethod("POST")[2].body)).toEqual({
      model_ids: [1],
      collection: "original",
      expected_versions: { 1: anEditingBase({ edit_version: 9 }) },
    });
  });

  it("preserves confirmed undo progress after interruption", async () => {
    const app = renderApp(<div />, {
      routes: {
        "POST /api/v1/models/batch/tags": json({
          ...accepted,
          succeeded_ids: [1, 2, 3],
          succeeded_count: 3,
          succeeded_versions: {
            1: anEditingBase({ edit_version: 9 }),
            2: anEditingBase({ edit_version: 9 }),
            3: anEditingBase({ edit_version: 9 }),
          },
        }),
        "PATCH /api/v1/models/1": json({ id: 1, ...anEditingBase({ edit_version: 12 }) }),
        "PATCH /api/v1/models/2": json({ detail: "unavailable" }, 503),
      },
    });
    const receipt = await tagLibraryModels(
      queryClient,
      [aModelListItem({ id: 1 }), aModelListItem({ id: 2 }), aModelListItem({ id: 3 })],
      ["new"],
      [],
    );

    const undone = await receipt.undo();

    expect(undone.result.succeeded_ids).toEqual([1]);
    expect(undone.result.succeeded_versions[1]).toEqual(anEditingBase({ edit_version: 12 }));
    expect(undone.completion).toMatchObject({
      status: "interrupted",
      unconfirmedIds: [2],
      unattemptedIds: [3],
    });
    expect(app.requestsWithMethod("PATCH").map((request) => request.url)).toEqual([
      "/api/v1/models/1",
      "/api/v1/models/2",
    ]);
  });

  it.each([
    { label: "duplicate", response: { ...accepted, succeeded_ids: [1, 1], succeeded_count: 2 } },
    {
      label: "missing",
      response: { ...accepted, succeeded_ids: [], succeeded_versions: {}, succeeded_count: 0 },
    },
    {
      label: "foreign",
      response: {
        ...accepted,
        succeeded_ids: [2],
        succeeded_versions: { 2: anEditingBase({ edit_version: 9 }) },
      },
    },
    {
      label: "nonadvancing",
      response: { ...accepted, succeeded_versions: { 1: anEditingBase({ edit_version: 1 }) } },
    },
  ])("rejects $label batch acknowledgements without inventing successes", async ({ response }) => {
    const app = renderApp(<div />, {
      routes: { "POST /api/v1/models/batch/move": json(response) },
    });

    const receipt = await moveLibraryModels(
      queryClient,
      [aModelListItem({ id: 1 })],
      "destination",
    );

    expect(receipt.result.succeeded_ids).toEqual([]);
    expect(receipt.completion).toMatchObject({
      status: "interrupted",
      unconfirmedIds: [1],
      unattemptedIds: [],
    });
    expect(app.requestsWithMethod("POST")).toHaveLength(1);
  });

  it("suppresses interrupted batch feedback after session retirement", async () => {
    const response = Promise.withResolvers<Response>();
    const app = renderApp(<div />, {
      routes: { "POST /api/v1/models/batch/move": () => response.promise },
    });
    const pending = moveLibraryModels(queryClient, [aModelListItem({ id: 1 })], "destination");
    const rejected = pending.catch((error: Error) => error);

    act(() => clearLogin());
    response.resolve(json({ detail: "unavailable" }, 503));

    expect(await rejected).toMatchObject({
      name: "AbortError",
      message: "request_session_changed",
    });
    expect(app.requestsWithMethod("POST")).toHaveLength(1);
  });
  it("stops later destination groups after an interrupted move undo", async () => {
    const app = renderApp(<div />, {
      routes: {
        "POST /api/v1/models/batch/move": json({
          ...accepted,
          succeeded_ids: [1, 2, 3],
          succeeded_count: 3,
          succeeded_versions: {
            1: anEditingBase({ edit_version: 9 }),
            2: anEditingBase({ edit_version: 9 }),
            3: anEditingBase({ edit_version: 9 }),
          },
        }),
      },
    });
    const receipt = await moveLibraryModels(
      queryClient,
      [
        aModelListItem({ id: 1, collection: "first" }),
        aModelListItem({ id: 2, collection: "second" }),
        aModelListItem({ id: 3, collection: "third" }),
      ],
      "destination",
    );
    let calls = 0;
    app.route({
      "POST /api/v1/models/batch/move": () =>
        ++calls === 1
          ? json({ ...accepted, succeeded_versions: { 1: anEditingBase({ edit_version: 12 }) } })
          : json({ detail: "unavailable" }, 503),
    });

    const undone = await receipt.undo();

    expect(undone.result.succeeded_ids).toEqual([1]);
    expect(undone.completion).toMatchObject({
      status: "interrupted",
      unconfirmedIds: [2],
      unattemptedIds: [3],
    });
    expect(
      app.requestsWithMethod("POST").map((request) => JSON.parse(request.body).collection),
    ).toEqual(["destination", "first", "second"]);
  });
});

describe("Library batch edits and the tree", () => {
  const deleted = (ids: number[]) =>
    json({ succeeded_ids: ids, succeeded_count: ids.length, failed: [], failed_count: 0 });
  const idsUpTo = (count: number) => Array.from({ length: count }, (_, index) => index + 1);
  const selectedIn = (init?: RequestInit): number[] => JSON.parse(String(init?.body)).model_ids;
  const isTreeStale = () => queryClient.getQueryState(queryKeys.outliner)?.isInvalidated;
  function renderWithTree(routes: RouteTable) {
    return renderApp(<div />, { seed: [[queryKeys.outliner, []]], routes });
  }

  it.each([
    {
      name: "move",
      run: () => moveLibraryModels(queryClient, [aModelListItem({ id: 1 })], "destination"),
    },
    {
      name: "tag change",
      run: () => tagLibraryModels(queryClient, [aModelListItem({ id: 1 })], ["pla"], []),
    },
    { name: "deletion", run: () => trashLibraryModels(queryClient, [1]) },
    { name: "undone deletion", run: () => restoreLibraryModels(queryClient, [1]) },
  ])("makes the tree stale after a $name", async ({ run }) => {
    renderWithTree({
      "POST /api/v1/models/batch/move": json(accepted),
      "POST /api/v1/models/batch/tags": json(accepted),
      "POST /api/v1/models/batch/delete": deleted([1]),
      "POST /api/v1/models/batch/restore": deleted([1]),
    });

    await run();

    await waitFor(() => expect(isTreeStale()).toBe(true));
  });

  it("keeps the tree when no Model was deleted", async () => {
    renderWithTree({ "POST /api/v1/models/batch/delete": deleted([]) });

    await trashLibraryModels(queryClient, [1]);

    expect(isTreeStale()).toBe(false);
  });

  describe("undone", () => {
    const bases = new Map<number, number>();
    const batch = (init?: RequestInit) => {
      const { model_ids: ids }: { model_ids: number[] } = JSON.parse(String(init?.body));
      return json({
        succeeded_ids: ids,
        succeeded_versions: Object.fromEntries(
          ids.map((id) => {
            const next = (bases.get(id) ?? 1) + 1;
            bases.set(id, next);
            return [id, anEditingBase({ edit_version: next })];
          }),
        ),
        succeeded_count: ids.length,
        failed: [],
        failed_count: 0,
      });
    };
    const fault = () => json({ detail: "unavailable" }, 503);
    const kindsOf = (posted: MockInstance<BroadcastChannel["postMessage"]>) =>
      posted.mock.calls.map(([notice]) => notice.kind);
    const fromFolders = (count: number) =>
      Array.from({ length: 80 }, (_, index) =>
        aModelListItem({
          id: index + 1,
          collection: `folder-${index % count}`,
          ...anEditingBase({ edit_version: 1 }),
        }),
      );
    beforeEach(() => bases.clear());
    afterEach(() => vi.restoreAllMocks());

    it("declares one change for a move out of 40 folders", async () => {
      const app = renderWithTree({ "POST /api/v1/models/batch/move": (_url, init) => batch(init) });
      const receipt = await moveLibraryModels(queryClient, fromFolders(40), "destination");
      const posted = vi.spyOn(BroadcastChannel.prototype, "postMessage");

      const { completion } = await receipt.undo();

      expect(completion).toEqual({ status: "complete" });
      expect(app.requestsWithMethod("POST")).toHaveLength(41);
      expect(kindsOf(posted)).toEqual(["selection"]);
    });

    it("declares one change for a move that stops at a server fault", async () => {
      let sent = 0;
      renderWithTree({
        "POST /api/v1/models/batch/move": (_url, init) => (++sent > 3 ? fault() : batch(init)),
      });
      const receipt = await moveLibraryModels(queryClient, fromFolders(40), "destination");
      const posted = vi.spyOn(BroadcastChannel.prototype, "postMessage");

      const { completion } = await receipt.undo();

      expect(completion.status).toBe("interrupted");
      expect(kindsOf(posted)).toEqual(["unconfirmed"]);
    });

    it("declares one change for a deletion while the server is failing", async () => {
      renderWithTree({ "POST /api/v1/models/batch/restore": fault });
      const posted = vi.spyOn(BroadcastChannel.prototype, "postMessage");

      await expect(restoreLibraryModels(queryClient, idsUpTo(501))).rejects.toThrow("unavailable");

      expect(kindsOf(posted)).toEqual(["unconfirmed"]);
    });
  });

  it("deletes a selection past one request's limit", async () => {
    const app = renderWithTree({
      "POST /api/v1/models/batch/delete": (_url, init) =>
        deleted(JSON.parse(String(init?.body)).model_ids),
    });

    const result = await trashLibraryModels(
      queryClient,
      Array.from({ length: 501 }, (_, index) => index + 1),
    );

    expect(result.succeeded_count).toBe(501);
    expect(app.requestsWithMethod("POST")).toHaveLength(2);
  });

  it.each([
    { name: "one Model", count: 1, requests: 1 },
    { name: "a full block", count: 500, requests: 1 },
    { name: "one Model past a block", count: 501, requests: 2 },
  ])("undoes a deletion of $name with one request per block", async ({ count, requests }) => {
    const app = renderWithTree({
      "POST /api/v1/models/batch/restore": (_url, init) => deleted(selectedIn(init)),
    });

    const result = await restoreLibraryModels(queryClient, idsUpTo(count));

    expect(app.requestsWithMethod("POST")).toHaveLength(requests);
    expect(result.succeeded_ids).toEqual(idsUpTo(count));
  });

  describe("when only part of an undo is accepted", () => {
    const refusal = { model_id: 2, reason: "model_not_found" };
    const partly = () =>
      json({ succeeded_ids: [1], succeeded_count: 1, failed: [refusal], failed_count: 1 });

    it("makes the tree stale", async () => {
      renderWithTree({ "POST /api/v1/models/batch/restore": partly });

      await restoreLibraryModels(queryClient, [1, 2]);

      await waitFor(() => expect(isTreeStale()).toBe(true));
    });

    it("names the refused Model", async () => {
      renderWithTree({ "POST /api/v1/models/batch/restore": partly });

      const result = await restoreLibraryModels(queryClient, [1, 2]);

      expect(result.failed).toEqual([refusal]);
    });
  });

  it("sends the next block when the answer to one is lost", async () => {
    const app = renderWithTree({
      "POST /api/v1/models/batch/restore": (_url, init) => {
        const ids = selectedIn(init);
        if (ids.includes(1)) throw new TypeError("Failed to fetch");
        return deleted(ids);
      },
    });

    await expect(restoreLibraryModels(queryClient, idsUpTo(501))).rejects.toThrow(
      "Failed to fetch",
    );

    expect(app.requestsWithMethod("POST")).toHaveLength(2);
  });

  it("sends no block after the session that deleted has ended", async () => {
    const app = renderWithTree({
      "POST /api/v1/models/batch/restore": (_url, init) => {
        clearLogin();
        return deleted(selectedIn(init));
      },
    });

    await expect(restoreLibraryModels(queryClient, idsUpTo(501))).rejects.toThrow(
      "request_session_changed",
    );

    expect(app.requestsWithMethod("POST")).toHaveLength(1);
  });
});
