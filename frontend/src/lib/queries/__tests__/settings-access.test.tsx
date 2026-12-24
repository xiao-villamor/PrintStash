/** One person's access: an acknowledged change edits its own row, and nothing outlives the session. */
import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  accessDenied,
  accessKeys,
  useAccessCommand,
  userAccessOptions,
  userCollectionsOptions,
  userPrintersOptions,
  type AccessChange,
} from "@/lib/queries/settings-access";
import { ApiError } from "@/lib/errors";
import { clearLogin } from "@/lib/auth-store";
import { getSessionVersion } from "@/lib/session-transport";
import { aCollectionGrant, aPrinterAccess } from "@/test-support/permissions";
import { json, renderApp } from "@/test-support/render";

const COLLECTIONS = "/api/v1/admin/users/2/collections";
const PRINTERS = "/api/v1/admin/users/2/printers";
const COUNTS = "/api/v1/admin/user-access";

function Access({ change }: { change: AccessChange }) {
  const counts = useQuery(userAccessOptions(1));
  const collections = useInfiniteQuery(userCollectionsOptions(1, 2));
  const printers = useQuery(userPrintersOptions(1, 2));
  const command = useAccessCommand();
  return (
    <>
      {command.error && <p role="alert">{command.error.message}</p>}
      <output aria-label="Counts">{counts.data?.users[0]?.collections}</output>
      <ul aria-label="Collections">
        {collections.data?.pages.flatMap((page) =>
          page.items.map((item) => (
            <li key={item.collection_id}>
              {`${item.name}:${item.role}:${item.include_descendants ? "tree" : "alone"}`}
            </li>
          )),
        )}
      </ul>
      <ul aria-label="Printers">
        {printers.data?.map((row) => (
          <li key={row.printer_id}>{`${row.name}:${row.role}:${row.camera_role}`}</li>
        ))}
      </ul>
      <button
        onClick={() =>
          command.mutate({ actorId: 1, session: getSessionVersion(), userId: 2, change })
        }
      >
        Change
      </button>
    </>
  );
}

function renderAccess(change: AccessChange) {
  return renderApp(<Access change={change} />, {
    routes: {
      [`GET ${COUNTS}`]: () =>
        json({ printer_count: 2, users: [{ user_id: 2, collections: 2, printers: 1 }] }),
      [`GET ${COLLECTIONS}`]: () =>
        json({
          items: [
            aCollectionGrant(),
            aCollectionGrant({ collection_id: 6, name: "Toys", role: "view" }),
          ],
          next_cursor: null,
        }),
      [`GET ${PRINTERS}`]: () =>
        json([
          aPrinterAccess({ role: "print" }),
          aPrinterAccess({ printer_id: 9, name: "Prusa", role: "view" }),
        ]),
    },
  });
}

function rows(list: string) {
  return Array.from(screen.getByRole("list", { name: list }).children, (row) => row.textContent);
}

const change = async () => userEvent.click(screen.getByRole("button", { name: "Change" }));

/** Leaves the reads after an acknowledgement unanswered, so only the acknowledgement can show. */
function holdReads(app: ReturnType<typeof renderAccess>) {
  const pending = () => new Promise<Response>(() => {});
  app.route({
    [`GET ${COUNTS}`]: pending,
    [`GET ${COLLECTIONS}`]: pending,
    [`GET ${PRINTERS}`]: pending,
  });
}

afterEach(() => vi.restoreAllMocks());

describe("useAccessCommand", () => {
  it.each([
    {
      label: "gives several collections in one request",
      change: {
        kind: "add-collections",
        collectionIds: [7, 8],
        role: "view",
        includeDescendants: false,
      },
      method: "POST",
      path: COLLECTIONS,
      body: { collection_ids: [7, 8], role: "view", include_descendants: false },
    },
    {
      label: "gives every collection",
      change: { kind: "add-every-collection", role: "edit" },
      method: "PUT",
      path: "/api/v1/collections/permissions/all/2",
      body: { role: "edit" },
    },
    {
      label: "changes one collection",
      change: { kind: "collection", collectionId: 5, role: "admin", includeDescendants: false },
      method: "PUT",
      path: "/api/v1/collections/5/permissions/2",
      body: { role: "admin", include_descendants: false },
    },
    {
      label: "changes a printer role",
      change: { kind: "printer", printerId: 4, role: "control" },
      method: "PUT",
      path: "/api/v1/printers/4/permissions/2",
      body: { role: "control" },
    },
  ] satisfies {
    label: string;
    change: AccessChange;
    method: string;
    path: string;
    body: object;
  }[])("$label", async ({ change: requested, method, path, body }) => {
    const app = renderAccess(requested);
    app.route({ [`${method} ${path}`]: () => json({}) });
    await screen.findByText("Voron:print:null");

    await change();

    await waitFor(() => expect(app.requestsWithMethod(method)).toHaveLength(1));
    const [request] = app.requestsWithMethod(method);
    expect(new URL(request.url, "http://x").pathname).toBe(path);
    expect(JSON.parse(request.body)).toEqual(body);
  });

  it.each([
    {
      label: "collection",
      change: { kind: "remove-collection", collectionId: 5 },
      path: "/api/v1/collections/5/permissions/2",
    },
    {
      label: "printer",
      change: { kind: "printer", printerId: 4, role: null },
      path: "/api/v1/printers/4/permissions/2",
    },
  ] satisfies { label: string; change: AccessChange; path: string }[])(
    "takes the $label away with a DELETE",
    async ({ change: requested, path }) => {
      const app = renderAccess(requested);
      app.route({ [`DELETE ${path}`]: () => json(null, 204) });
      await screen.findByText("Voron:print:null");

      await change();

      await waitFor(() => expect(app.requestsWithMethod("DELETE")).toHaveLength(1));
      expect(app.requestsWithMethod("DELETE")[0].url).toContain(path);
    },
  );

  it.each([
    {
      label: "collection role",
      change: { kind: "collection", collectionId: 5, role: "admin", includeDescendants: false },
      route: "PUT /api/v1/collections/5/permissions/2",
      list: "Collections",
      expected: ["Functional:admin:alone", "Toys:view:tree"],
    },
    {
      label: "collection removal",
      change: { kind: "remove-collection", collectionId: 5 },
      route: "DELETE /api/v1/collections/5/permissions/2",
      list: "Collections",
      expected: ["Toys:view:tree"],
    },
    {
      label: "printer role",
      change: { kind: "printer", printerId: 4, role: "admin" },
      route: "PUT /api/v1/printers/4/permissions/2",
      list: "Printers",
      expected: ["Voron:admin:null", "Prusa:view:null"],
    },
    {
      label: "camera role",
      change: { kind: "camera", printerId: 9, role: "view" },
      route: "PUT /api/v1/printers/9/camera-permissions/2",
      list: "Printers",
      expected: ["Voron:print:null", "Prusa:view:view"],
    },
  ] satisfies {
    label: string;
    change: AccessChange;
    route: string;
    list: string;
    expected: string[];
  }[])(
    "shows an acknowledged $label before the list is read again",
    async ({ change: requested, route, list, expected }) => {
      const app = renderAccess(requested);
      app.route({ [route]: () => json({}) });
      await screen.findByText("Voron:print:null");
      await screen.findByText("Functional:edit:tree");
      holdReads(app);

      await change();

      await waitFor(() => expect(rows(list)).toEqual(expected));
    },
  );

  it("reads the counts again after a change", async () => {
    const app = renderAccess({ kind: "remove-collection", collectionId: 5 });
    app.route({ "DELETE /api/v1/collections/5/permissions/2": () => json(null, 204) });
    await waitFor(() => expect(screen.getByLabelText("Counts")).toHaveTextContent("2"));
    app.route({
      [`GET ${COUNTS}`]: () =>
        json({ printer_count: 2, users: [{ user_id: 2, collections: 1, printers: 1 }] }),
    });

    await change();

    await waitFor(() => expect(screen.getByLabelText("Counts")).toHaveTextContent("1"));
  });

  it("shows what the server kept after a lost response", async () => {
    const app = renderAccess({ kind: "remove-collection", collectionId: 5 });
    await screen.findByText("Functional:edit:tree");
    app.route({
      "DELETE /api/v1/collections/5/permissions/2": () => {
        throw new TypeError("Permission response lost");
      },
      [`GET ${COLLECTIONS}`]: () =>
        json({ items: [aCollectionGrant({ role: "view" })], next_cursor: null }),
    });

    await change();

    expect(await screen.findByRole("alert")).toHaveTextContent("Permission response lost");
    await waitFor(() => expect(rows("Collections")).toEqual(["Functional:view:tree"]));
    expect(app.requestsWithMethod("DELETE")).toHaveLength(1);
  });

  it("never sends a change of a finished session", async () => {
    const app = renderAccess({ kind: "remove-collection", collectionId: 5 });
    await screen.findByText("Functional:edit:tree");

    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Change" }));
      app.unmount();
      clearLogin();
    });

    expect(app.requestsWithMethod("DELETE")).toHaveLength(0);
  });

  it("publishes nothing when the session ends before the acknowledgement", async () => {
    const app = renderAccess({ kind: "remove-collection", collectionId: 5 });
    const answer = Promise.withResolvers<Response>();
    app.route({ "DELETE /api/v1/collections/5/permissions/2": () => answer.promise });
    await screen.findByText("Functional:edit:tree");
    await change();
    await waitFor(() => expect(app.requestsWithMethod("DELETE")).toHaveLength(1));

    await act(async () => {
      app.unmount();
      clearLogin();
      answer.resolve(json(null, 204));
      await answer.promise;
    });

    expect(app.client.getQueryData(accessKeys.collections(1, 2))).toBeUndefined();
  });
});

describe("userCollectionsOptions", () => {
  it("asks for nothing without a signed-in reader", () => {
    expect(userCollectionsOptions(null, 2).enabled).toBe(false);
  });
});

describe("accessDenied", () => {
  it.each([
    { label: "a lost session", status: 401, expected: true },
    { label: "a lost role", status: 403, expected: true },
    { label: "a deleted person", status: 404, expected: true },
    { label: "a server fault", status: 500, expected: false },
  ])("answers $expected for $label", ({ status, expected }) => {
    expect(accessDenied(new ApiError(status, "nope", ""))).toBe(expected);
  });
});
