/*
 * The vault: the page a user spends nearly all of their time on.
 *
 * It is the one screen that owns the whole filter state, and that state lives in
 * the URL rather than in React — a shared link, a bookmark, and the back button
 * all have to reproduce exactly what the person who sent it was looking at. So
 * the tests here drive the URL and assert on the request the grid made, because
 * "the filter is applied" and "the filter reached the server" are different
 * claims and only the second one is what the user sees.
 *
 * The URL is also user-editable, which makes it untrusted input. `?file_type=nonsense`
 * must be dropped rather than forwarded, or the grid asks the API for a value it
 * will reject and the user gets an error page for a typo.
 *
 * Collections are a tree rendered from a flat list, and the two derivations over
 * it — the children of the selected folder, and the breadcrumb trail back to the
 * root — are what make navigation possible at all. A breadcrumb that loses a
 * level strands the user in a folder they cannot leave.
 */
import { outlinerRoutes } from "@/test-support/outliner";

import "@testing-library/jest-dom/vitest";
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { onlineManager } from "@tanstack/react-query";
import { useLocation, useRouter as useTanStackRouter } from "@tanstack/react-router";
import { useLayoutEffect } from "react";
import { lastVaultHref, rememberLastCollection } from "@/lib/last-collection";
import { useRouter } from "@/lib/navigation";
import { RouteOutlet } from "@/lib/route-outlet";
import { LibraryBackLink } from "@/features/library/navigation";
import { afterEach, beforeAll, beforeEach, describe, expect, it, onTestFinished, vi } from "vitest";

import { LibraryStartupProvider } from "@/lib/library-startup-provider";
import { NavigationShellProvider } from "@/lib/navigation-shell-provider";
import { TopBar } from "@/components/top-bar";
import { ModelBrowser } from "@/components/model-grid";
import { MODEL_DND_MIME, captureModelDrag } from "@/lib/model-dnd";
import { queryKeys } from "@/lib/query-client";
import { setEventSocketFactory, type EventSocket } from "@/lib/events";
import { refreshVaultAfterIngest } from "@/lib/library-changes";
import { clearLogin } from "@/lib/auth-store";
import type {
  CollectionRead,
  ModelListItem,
  MultipartModelListItem,
  SavedViewRead,
  TagRead,
} from "@/types";
import type { CardPrintOutcome } from "@/types/library-browse";
import { collectionTreeRoutes } from "@/test-support/collection-tree";
import {
  aCardRevision,
  aLibrarySelectionPage,
  aModelFacets,
  anEditingBase,
  aCollectionNode,
  aModel,
  aModelListItem,
  aPrinter,
} from "@/test-support/factories";
import {
  adminSession,
  json,
  memberSession,
  renderApp,
  type RenderAppOptions,
  type RouteTable,
} from "@/test-support/render";

function aCollection(override: Partial<CollectionRead> = {}): CollectionRead {
  return {
    id: 1,
    name: "Parts",
    slug: "parts",
    path: "parts",
    parent_id: null,
    model_count: 2,
    effective_role: "admin",
    tags: [],
    has_readme: false,
    edit_epoch: "a".repeat(32),
    edit_version: 1,
    ...override,
  };
}

function aTag(override: Partial<TagRead> = {}): TagRead {
  return { id: 1, name: "functional", slug: "functional", model_count: 3, ...override };
}

function aMultipartSet(override: Partial<MultipartModelListItem> = {}): MultipartModelListItem {
  return {
    edit_epoch: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    edit_version: 1,
    id: 40,
    name: "Dragon figure",
    slug: "dragon-figure",
    description: "A complete printable figure",
    collection: null,
    collection_id: null,
    collection_label: null,
    part_count: 2,
    available_part_count: 2,
    model_count: 2,
    guide_count: 0,
    cover_model_id: 1,
    cover_image_url: null,
    cover_image_uploaded: false,
    cover_thumbnail_url: null,
    starred: false,
    member_model_ids: [1],
    tags: ["fantasy"],
    effective_role: "admin",
    updated_at: "2026-01-02T00:00:00Z",
    ...override,
  };
}

/** The filter set a view stores: every key present, nothing selected. */
const EMPTY_VIEW_FILTERS: SavedViewRead["filters"] = {
  library_view: "all",
  collection: null,
  direct: true,
  tag: [],
  q: null,
  printer_id: null,
  printer_presence: null,
  favorites: false,
  file_type: [],
  material_type: [],
  slicer_name: [],
  printer_model: [],
  revision_status: [],
  print_outcome: [],
  storage: [],
  printed: null,
  uploaded_after: null,
  uploaded_before: null,
};

function aSavedView(override: Partial<SavedViewRead> = {}): SavedViewRead {
  return {
    id: 1,
    name: "PETG only",
    filters: EMPTY_VIEW_FILTERS,
    destination: "library",
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
    ...override,
  };
}

/** No account, so no saved views and no write affordances. */
function signedOutSession() {
  return adminSession({ user: null });
}

const EMPTY_FACETS = aModelFacets();

function observePagination() {
  const observers: {
    callback: IntersectionObserverCallback;
    target: Element | null;
    disconnected: boolean;
  }[] = [];
  vi.stubGlobal(
    "IntersectionObserver",
    class {
      entry: (typeof observers)[number];
      constructor(callback: IntersectionObserverCallback) {
        this.entry = { callback, target: null, disconnected: false };
        observers.push(this.entry);
      }
      observe(target: Element) {
        this.entry.target = target;
      }
      unobserve() {}
      takeRecords() {
        return [];
      }
      disconnect() {
        this.entry.disconnected = true;
      }
    },
  );
  return async (kind: "models" | "folders" = "models") => {
    const live = await waitFor(() => {
      fireEvent.scroll(screen.getByRole("main"));
      const observer = observers.findLast(
        (entry) =>
          !entry.disconnected && entry.target?.closest(`[data-library-pagination="${kind}"]`),
      );
      if (!observer) throw new Error("pagination is not observing the scrolled list");
      return observer;
    });
    // SAFETY: the component reads only isIntersecting and ignores the observer argument.
    act(() =>
      live.callback(
        [{ isIntersecting: true }] as IntersectionObserverEntry[],
        {} as IntersectionObserver,
      ),
    );
  };
}

function renderVault(
  options: RenderAppOptions & {
    models?: ModelListItem[];
    multipartModels?: MultipartModelListItem[];
    collections?: CollectionRead[];
    tags?: TagRead[];
    historyProbe?: boolean;
    withTopBar?: boolean;
    withDetailRoute?: boolean;
    onReplace?: (href: string) => void;
    startup?: boolean;
  } = {},
) {
  const {
    models = [],
    multipartModels = [],
    collections = [],
    tags = [],
    historyProbe = false,
    withTopBar = false,
    withDetailRoute = false,
    onReplace,
    startup = false,
    seed = [],
    routes = {},
    ...rest
  } = options;
  return renderApp(
    <>
      <LibraryStartupProvider active={startup}>
        {withTopBar ? (
          <NavigationShellProvider>
            <TopBar />
            <ModelBrowser />
          </NavigationShellProvider>
        ) : withDetailRoute ? (
          <RouteOutlet />
        ) : (
          <ModelBrowser />
        )}
      </LibraryStartupProvider>
      {historyProbe && <HistoryProbe onReplace={onReplace} />}
    </>,
    {
      seed: [
        [queryKeys.tags, tags],
        [queryKeys.vaultStats, { model_count: models.length, file_count: 0, total_size_bytes: 0 }],
        ...seed,
      ],
      routes: {
        "GET /api/v1/models/facets": json(EMPTY_FACETS),
        "GET /api/v1/models/browse/revision": json({
          browse_revision: "r1",
          authorization_revision: "a1",
          geometry_revision: "g1",
        }),
        "GET /api/v1/models/browse": (url) =>
          json({
            items: [
              ...(new URL(url, "http://printstash.test").searchParams.get("view") === "multipart"
                ? []
                : models.map((model) => ({ kind: "model", model }))),
              ...multipartModels.map((multipart) => ({ kind: "multipart", multipart })),
            ],
            total: models.length + multipartModels.length,
            next_cursor: null,
            browse_revision: "r1",
            authorization_revision: "a1",
            geometry_revision: null,
          }),
        "GET /api/v1/models/browse/selection": (url) => {
          const view = new URL(url, "http://printstash.test").searchParams.get("view");
          return json(
            aLibrarySelectionPage(view === "multipart" ? [] : models, {
              multipart: multipartModels.map(({ id, name }) => ({ id, name })),
            }),
          );
        },
        "GET /api/v1/models/outliner": json([]),
        "GET /api/v1/models": json(models),
        // Card admission reads the detail contract, not the list projection.
        "GET /api/v1/models/": (url) => {
          const path = new URL(url, "http://printstash.test").pathname;
          const detail = path.match(/^\/api\/v1\/models\/(\d+)$/);
          if (!detail) return json({ detail: "not_found" }, 404);
          const id = Number(detail[1]);
          return json(aModel({ ...models.find((model) => model.id === id), id }));
        },
        "GET /api/v1/saved-views": json([]),
        "GET /api/v1/documents": json([]),
        "GET /api/v1/multipart-models": json(multipartModels),
        ...collectionTreeRoutes(collections),
        ...outlinerRoutes(collections, [], multipartModels),
        "GET /api/v1/tags": json(tags),
        "POST /api/v1/models/batch/trash-impact": json({ multipart_models: [] }),
        ...routes,
      },
      routerRoutes: withDetailRoute
        ? [
            { path: "/", element: <ModelBrowser /> },
            { path: "/models/$id", element: <LibraryBackLink href="/">Back</LibraryBackLink> },
          ]
        : undefined,
      ...rest,
    },
  );
}

function HistoryProbe({ onReplace }: { onReplace?: (href: string) => void }) {
  const { history } = useTanStackRouter();
  useLayoutEffect(() => {
    if (!onReplace) return;
    return history.subscribe(({ action, location }) => {
      if (action.type === "REPLACE") onReplace(location.href);
    });
  }, [history, onReplace]);
  const location = useLocation();
  const navigation = useRouter();
  return (
    <>
      <output data-testid="vault-location">{location.pathname + location.searchStr}</output>
      <output data-testid="history-length">{history.length}</output>
      <button onClick={() => navigation.push("/?c=missing&cid=9")}>Open missing collection</button>
      <button onClick={() => navigation.back()}>History back</button>
      <button onClick={() => navigation.forward()}>History forward</button>
      <button onClick={() => navigation.push("/?type=multipart&sort=name-asc")}>
        Open multipart location
      </button>
      <button onClick={() => navigation.push("/?v=docs&type=all&sort=date-desc")}>
        Open documents location
      </button>
    </>
  );
}

/**
 * The toolbar exists twice in the DOM: one bar for phones, one for desktop, with
 * Tailwind `md:` classes hiding whichever does not apply. jsdom applies no CSS,
 * so both are in the accessibility tree and a bare `getByRole` is ambiguous. The
 * desktop bar renders second, and the visible-at-one-width guarantee is checked
 * for real by `tests/e2e/vault.spec.ts`, where CSS is applied.
 */
function sortButton() {
  return screen.getAllByRole("combobox", { name: "Sort models" }).at(-1)!;
}

function uploadButton() {
  return screen.getAllByRole("button", { name: "Upload" }).at(-1)!;
}

/**
 * The query string of the last *page* request — the one that fetches the grid.
 * The facets and outliner calls share the `/api/v1/models` prefix and carry a
 * different parameter set, so matching the prefix alone reads the wrong request.
 */
function lastModelsQuery(requests: () => { method: string; url: string }[]): URLSearchParams {
  const url = requests()
    .filter(
      (call) =>
        call.method === "GET" &&
        new URL(call.url, "http://test").pathname === "/api/v1/models/browse",
    )
    .at(-1)?.url;
  return new URLSearchParams(url?.split("?")[1] ?? "");
}

function lastMultipartQuery(requests: () => { method: string; url: string }[]): URLSearchParams {
  const url = requests()
    .filter(
      (call) =>
        call.method === "GET" &&
        new URL(call.url, "http://test").pathname === "/api/v1/models/browse",
    )
    .at(-1)?.url;
  return new URLSearchParams(url?.split("?")[1] ?? "");
}

async function openFilters() {
  if (!screen.queryByRole("dialog", { name: "Filter Models" })) {
    await userEvent.click(screen.getAllByRole("button", { name: /^Filters(?: \d+)?$/ }).at(-1)!);
  }
  expect(await screen.findByRole("searchbox", { name: "Search filters or values…" })).toBeVisible();
}

function vaultParams() {
  return new URL(screen.getByTestId("vault-location").textContent ?? "", "http://x").searchParams;
}

async function pageHeading(name: string) {
  const heading = await screen.findByText(name, { selector: "h1" });
  expect(screen.getByRole("heading", { name, level: 1 })).toBe(heading);
  return heading;
}

async function waitForLibraryActions() {
  expect(
    within(await screen.findByRole("main"))
      .getAllByRole("button", { name: "More" })
      .at(-1),
  ).toBeVisible();
}

beforeEach(() => {
  window.localStorage.clear();
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("ModelBrowser", () => {
  beforeAll(async function loadDocumentBrowser() {
    await import("@/components/document-browser");
  });

  describe("library actions", () => {
    it("keeps library commands beside Filters", async () => {
      renderVault({ models: [aModelListItem({ name: "Benchy" })] });
      await within(screen.getByRole("main")).findByText("Benchy");
      const main = screen.getByRole("main");
      expect(within(main).getAllByRole("button", { name: "Filters" })).not.toHaveLength(0);
      expect(
        within(screen.getByRole("complementary")).queryByRole("navigation", {
          name: "Library tools",
        }),
      ).not.toBeInTheDocument();

      expect(within(main).getByRole("button", { name: "New collection" })).toBeVisible();
      expect(within(main).getAllByRole("button", { name: "More" }).at(-1)).toBeVisible();
      expect(screen.getByRole("checkbox", { name: "Select Benchy" })).toBeVisible();
      expect(screen.queryByRole("button", { name: "Library tools" })).not.toBeInTheDocument();
      expect(screen.queryByRole("menu")).not.toBeInTheDocument();
    });
    it("links to library-wide similar models from More", async () => {
      const user = userEvent.setup();
      renderVault({ models: [aModelListItem({ name: "Benchy" })] });
      await within(screen.getByRole("main")).findByText("Benchy");

      await user.click(screen.getAllByRole("button", { name: "More" }).at(-1)!);
      expect(await screen.findByRole("menuitem", { name: "Similar models" })).toHaveAttribute(
        "href",
        "/library/similar",
      );
    });
    it("opens multipart creation from the mobile More menu", async () => {
      const user = userEvent.setup();
      renderVault();
      await within(screen.getByRole("main")).findByRole("button", { name: "Library" });
      await user.click(screen.getAllByRole("button", { name: "More" }).at(-1)!);
      await user.click(screen.getByRole("menuitem", { name: "New multipart set" }));
      expect(screen.getByRole("dialog", { name: "New multipart set" })).toBeVisible();
    });
    it("opens multipart creation from the visible header button", async () => {
      const user = userEvent.setup();
      renderVault({ models: [aModelListItem({ name: "Benchy" })] });
      const main = screen.getByRole("main");
      await within(main).findByText("Benchy");
      await user.click(within(main).getByRole("button", { name: "New multipart set" }));
      // The dialog body is a lazy chunk, so wait for the body rather than the shell.
      expect(
        await screen.findByText("No parts yet. Pick models below.", {}, { timeout: 10_000 }),
      ).toBeVisible();
    });
    it("keeps chosen parts when the destination lookup refetches", async () => {
      const user = userEvent.setup();
      const models = [aModelListItem({ name: "Benchy", collection: "parts", collection_id: 1 })];
      const app = renderVault({
        models,
        collections: [aCollection()],
        at: "/?c=parts&cid=1",
        routes: { "GET /api/v1/models/page": json({ items: models, total: 1, next_cursor: null }) },
      });
      const main = screen.getByRole("main");
      await within(main).findByText("Benchy");
      await user.click(within(main).getByRole("button", { name: "New multipart set" }));
      await user.click(await screen.findByRole("button", { name: "Benchy", pressed: false }));
      const lookup = Promise.withResolvers<Response>();
      app.route({ "GET /api/v1/collections/lookup": () => lookup.promise });

      await act(async () => {
        void app.client.invalidateQueries({ queryKey: queryKeys.collectionLookupById(1) });
      });
      await waitFor(() =>
        expect(app.client.isFetching({ queryKey: queryKeys.collectionLookupById(1) })).toBe(1),
      );
      await act(async () => {
        lookup.resolve(json({ collection: aCollectionNode(), ancestors: [] }));
      });

      const summary = screen.getByRole("region", { name: "Parts in this set" });
      expect(within(summary).getByText("Benchy")).toBeVisible();
    });
    it("puts Upload beside New multipart set in the header", async () => {
      renderVault({ models: [aModelListItem({ name: "Benchy" })] });
      const main = screen.getByRole("main");
      await within(main).findByText("Benchy");
      const upload = within(main).getByRole("button", { name: "Upload" });
      const multipart = within(main).getByRole("button", { name: "New multipart set" });
      expect(upload.parentElement).toBe(multipart.parentElement);
      expect(upload).toBeEnabled();
    });
    it("marks New multipart set with the multipart set glyph", async () => {
      renderVault({ models: [aModelListItem({ name: "Benchy" })] });
      const main = screen.getByRole("main");
      await within(main).findByText("Benchy");
      const multipart = within(main).getByRole("button", { name: "New multipart set" });
      expect(multipart.querySelector("svg")).toHaveClass("lucide-blocks");
    });
    it("opens Upload from keyboard focus on the Library header", async () => {
      const user = userEvent.setup();
      renderVault({ models: [aModelListItem({ name: "Benchy" })] });
      const main = within(screen.getByRole("main"));
      await main.findByText("Benchy");
      await act(async () => {
        main.getByRole("button", { name: "Upload" }).focus();
        await vi.dynamicImportSettled();
      });
      await user.keyboard("{Enter}");
      expect(await screen.findByRole("dialog", { name: "Upload model" })).toBeVisible();
    });
    it("hides the multipart header button from signed-out readers", async () => {
      renderVault({ auth: signedOutSession(), models: [aModelListItem({ name: "Benchy" })] });
      const main = screen.getByRole("main");
      await within(main).findByText("Benchy");
      expect(within(main).queryByRole("button", { name: "New multipart set" })).toBeNull();
    });
    it("groups the selected models into a new multipart set", async () => {
      const user = userEvent.setup();
      renderVault({
        models: [
          aModelListItem({ id: 1, name: "Benchy" }),
          aModelListItem({ id: 2, name: "Calibration cube" }),
        ],
      });
      await within(screen.getByRole("main")).findByText("Benchy");
      await user.click(screen.getByRole("checkbox", { name: "Select Benchy" }));
      await user.click(await screen.findByRole("button", { name: "Group as multipart set" }));
      const summary = await screen.findByRole(
        "region",
        { name: "Parts in this set" },
        { timeout: 10_000 },
      );
      expect(within(summary).getByText("Benchy")).toBeVisible();
      expect(within(summary).queryByText("Calibration cube")).toBeNull();
    });
    it("supports the keyboard selection lifecycle", async () => {
      const user = userEvent.setup();
      renderVault({ models: [aModelListItem({ name: "Benchy" })] });
      await within(screen.getByRole("main")).findByText("Benchy");

      await user.keyboard("s");
      expect(screen.getByRole("button", { name: "Done" })).toBeVisible();
      await user.keyboard("{Escape}");
      expect(screen.queryByRole("button", { name: "Done" })).not.toBeInTheDocument();
      expect(screen.getByRole("checkbox", { name: "Select Benchy" })).not.toBeChecked();
    });
    it("hides selection for signed-out readers", async () => {
      renderVault({ auth: signedOutSession(), models: [aModelListItem({ name: "Benchy" })] });
      await within(screen.getByRole("main")).findByText("Benchy");
      const main = screen.getByRole("main");

      expect(within(main).queryByRole("button", { name: "Select" })).not.toBeInTheDocument();
      expect(within(main).getByRole("button", { name: "New collection" })).toBeDisabled();
      expect(screen.queryByRole("checkbox", { name: "Select Benchy" })).not.toBeInTheDocument();
    });
    it("keeps the Library title when Favorites filters the results", async () => {
      renderVault({ at: "/?favorites=true" });

      expect(await pageHeading("Library")).toBeVisible();
    });
    it("offers a way back from an empty favorites view", async () => {
      const user = userEvent.setup();
      renderVault({ at: "/?favorites=true" });

      expect(await screen.findByText("No favorites yet")).toBeVisible();
      await user.click(screen.getByRole("button", { name: "Back to library" }));

      expect(await pageHeading("Library")).toBeVisible();
    });
    it("keeps Favorites in quick access", async () => {
      const user = userEvent.setup();
      const { requests } = renderVault();
      const quickAccess = screen.getByRole("navigation", { name: "Quick access" });

      await user.click(within(quickAccess).getByRole("button", { name: "Favorites" }));

      await waitFor(() => expect(lastModelsQuery(requests).get("favorites")).toBe("true"));
    });
    it("renders a card for every model", async () => {
      renderVault({
        models: [
          aModelListItem({ id: 1, name: "Benchy" }),
          aModelListItem({ id: 2, name: "Cube" }),
        ],
      });

      expect(await within(screen.getByRole("main")).findByText("Benchy")).toBeInTheDocument();
      expect(screen.getByText("Cube")).toBeInTheDocument();
    });

    it("offers an upload into an empty collection", async () => {
      const user = userEvent.setup();
      renderVault({
        at: "/?c=parts&cid=1",
        collections: [aCollection({ model_count: 0 })],
      });
      expect(await screen.findByText("This collection is empty")).toBeVisible();
      expect(screen.queryByText("Try clearing some filters.")).not.toBeInTheDocument();
      expect(screen.queryByRole("button", { name: "Clear all filters" })).not.toBeInTheDocument();
      // Importing from a URL or connecting a NAS add to the library, not to this collection.
      expect(screen.queryByRole("link", { name: "Import from URL" })).not.toBeInTheDocument();
      expect(screen.queryByRole("link", { name: "Connect folder or NAS" })).not.toBeInTheDocument();
      expect(screen.getByText("Or drop files anywhere on this page.")).toBeVisible();
      await user.click(screen.getByRole("button", { name: "Upload files" }));
      const dialog = await screen.findByRole("dialog", { name: "Upload model" });
      await waitFor(() =>
        expect(within(dialog).getByRole("button", { name: "Collection" })).toHaveTextContent(
          "Parts",
        ),
      );
    });

    it.each([false, true])(
      "explains an empty read-only collection (%s)",
      async (writableElsewhere) => {
        const user = userEvent.setup();
        const { requestsWithMethod } = renderVault({
          at: "/?c=parts&cid=1",
          auth: memberSession(),
          historyProbe: true,
          collections: [
            aCollection({ model_count: 0, effective_role: "view" }),
            ...(writableElsewhere
              ? [
                  aCollection({
                    id: 2,
                    name: "Writable",
                    path: "writable",
                    slug: "writable",
                    model_count: 0,
                    effective_role: "edit",
                  }),
                ]
              : []),
          ],
        });
        expect(
          await screen.findByText(
            "You have view-only access to this collection. Ask an administrator for edit access to add Models.",
          ),
        ).toBeVisible();
        expect(screen.queryByRole("button", { name: "Upload files" })).not.toBeInTheDocument();
        expect(screen.queryByRole("button", { name: "Import from URL" })).not.toBeInTheDocument();
        await user.click(screen.getByRole("button", { name: "Back to library" }));
        await waitFor(() => {
          const location = new URL(
            screen.getByTestId("vault-location").textContent!,
            "http://test",
          );
          expect(location.pathname).toBe("/");
          expect(location.searchParams.has("c")).toBe(false);
          expect(location.searchParams.has("cid")).toBe(false);
        });
        expect(
          requestsWithMethod("POST").filter(
            (request) =>
              request.url.startsWith("/api/v1/artifact-uploads") ||
              request.url.startsWith("/api/v1/inbox"),
          ),
        ).toHaveLength(0);
      },
    );

    it.each(["favorites=true", "material_type=PLA"])(
      "offers filter recovery for an empty filtered collection (%s)",
      async (filter) => {
        renderVault({
          at: `/?c=parts&cid=1&${filter}`,
          collections: [aCollection({ model_count: 0 })],
        });
        expect(await screen.findByText("Try clearing some filters.")).toBeVisible();
        expect(screen.getByRole("button", { name: "Clear all filters" })).toBeVisible();
        expect(screen.queryByText("This collection is empty")).not.toBeInTheDocument();
        expect(screen.queryByRole("button", { name: "Upload files" })).not.toBeInTheDocument();
      },
    );

    it("offers the empty state when the library has nothing in it", async () => {
      renderVault();

      expect(await screen.findByText("No models found")).toBeInTheDocument();
    });

    it("toggles a multipart card favorite", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderVault({
        multipartModels: [aMultipartSet()],
        routes: {
          "PUT /api/v1/multipart-models/40/star": json({
            multipart_model_id: 40,
            starred: true,
          }),
        },
      });

      await user.click(
        await screen.findByRole("button", { name: "Add Dragon figure to favorites" }),
      );

      await waitFor(() => expect(requestsWithMethod("PUT")).toHaveLength(1));
      expect(
        screen.getByRole("button", { name: "Remove Dragon figure from favorites" }),
      ).toBeVisible();
    });

    it("opens the multipart card tag editor", async () => {
      const user = userEvent.setup();
      const set = aMultipartSet({ tags: [] });
      const saved = { ...set, tags: ["functional"] };
      const { requestsWithMethod } = renderVault({
        multipartModels: [set],
        tags: [aTag()],
        routes: { "PUT /api/v1/multipart-models/40/tags": json(saved) },
      });

      await user.click(await screen.findByRole("button", { name: "Add tags to Dragon figure" }));
      await user.click(await screen.findByRole("button", { name: "functional" }));
      await user.click(screen.getByRole("button", { name: "Save tags" }));

      await waitFor(() => expect(requestsWithMethod("PUT")).toHaveLength(1));
      expect(JSON.parse(requestsWithMethod("PUT")[0].body)).toEqual({ tags: ["functional"] });
    });
  });

  describe("progressive startup", () => {
    it("bounds the initial model page without changing URL filters", async () => {
      const { requests } = renderVault({ at: "/?tag=functional", startup: true });
      await waitFor(() =>
        expect(
          requests().some(
            (request) => new URL(request.url, "http://test").pathname === "/api/v1/models/browse",
          ),
        ).toBe(true),
      );
      const request = requests().find(
        (request) => new URL(request.url, "http://test").pathname === "/api/v1/models/browse",
      )!;
      const params = new URL(request.url, "http://test").searchParams;
      expect(params.get("limit")).toBe("24");
      expect(params.getAll("tag")).toEqual(["functional"]);
    });

    it("defers catalogs until coherent primary content is visible", async () => {
      let deliver: (response: Response) => void = () => {};
      const primary = new Promise<Response>((resolve) => {
        deliver = resolve;
      });
      const { requests } = renderVault({
        startup: true,
        routes: { "GET /api/v1/models/browse": () => primary },
      });
      await waitFor(() =>
        expect(
          requests().some(
            (request) => new URL(request.url, "http://test").pathname === "/api/v1/models/browse",
          ),
        ).toBe(true),
      );
      expect(requests().some((request) => request.url.startsWith("/api/v1/models/facets"))).toBe(
        false,
      );
      expect(requests().some((request) => request.url.startsWith("/api/v1/saved-views"))).toBe(
        false,
      );
      deliver(
        json({
          items: [{ kind: "model", model: aModelListItem({ name: "Ready bracket" }) }],
          total: 1,
          next_cursor: null,
          browse_revision: "r1",
          authorization_revision: "a1",
          geometry_revision: null,
        }),
      );
      expect(await screen.findByText("Ready bracket")).toBeVisible();
      await waitFor(() =>
        expect(requests().some((request) => request.url.startsWith("/api/v1/models/facets"))).toBe(
          true,
        ),
      );
    });

    it("keeps secondary reads deferred when the navigation tree is used early", async () => {
      const user = userEvent.setup();
      const { requests } = renderVault({
        startup: true,
        collections: [aCollection()],
        routes: { "GET /api/v1/models/browse": () => new Promise(() => {}) },
      });
      const outliner = await screen.findByRole("complementary");
      const folder = await within(outliner).findByTitle("Parts");
      await user.hover(folder);
      await user.click(folder);
      await waitFor(() =>
        expect(requests().some((request) => request.url.includes("collection=parts"))).toBe(true),
      );
      expect(requests().some((request) => request.url.startsWith("/api/v1/models/facets"))).toBe(
        false,
      );
      expect(requests().some((request) => request.url.startsWith("/api/v1/tags"))).toBe(false);
    });

    it("loads filter options immediately when filters are opened early", async () => {
      const { requests } = renderVault({
        startup: true,
        routes: { "GET /api/v1/models/browse": () => new Promise(() => {}) },
      });
      // jsdom does not apply responsive CSS; target the desktop disclosure,
      // not an earlier hidden mobile trigger whose catalogs are viewport-gated.
      await userEvent.click(
        screen.getAllByRole("button", { name: "Filters", expanded: false }).at(-1)!,
      );
      await waitFor(() =>
        expect(requests().some((request) => request.url.startsWith("/api/v1/models/facets"))).toBe(
          true,
        ),
      );
      expect(requests().some((request) => request.url.startsWith("/api/v1/saved-views"))).toBe(
        false,
      );
    });

    it("waits for child folders before releasing secondary reads", async () => {
      const pending = Promise.withResolvers<Response>();
      const { requests } = renderVault({
        startup: true,
        models: [aModelListItem({ name: "Ready model" })],
        routes: { "GET /api/v1/collections/children": () => pending.promise },
      });
      await waitFor(() =>
        expect(requests().some((r) => r.url.startsWith("/api/v1/collections/children"))).toBe(true),
      );
      expect(screen.queryByText("Ready model")).not.toBeInTheDocument();
      expect(requests().some((r) => r.url.startsWith("/api/v1/models/facets"))).toBe(false);
      pending.resolve(json({ items: [], next_cursor: null }));
      expect(await screen.findByText("Ready model")).toBeVisible();
      await waitFor(() =>
        expect(requests().some((r) => r.url.startsWith("/api/v1/models/facets"))).toBe(true),
      );
    });

    it("releases recovery controls after child folders fail", async () => {
      const { requests } = renderVault({
        startup: true,
        routes: { "GET /api/v1/collections/children": json({ detail: "folder_unavailable" }, 503) },
      });
      expect(await screen.findByText(/folder_unavailable/)).toBeVisible();
      expect(screen.queryByText("No models found")).not.toBeInTheDocument();
      await waitFor(() =>
        expect(requests().some((r) => r.url.startsWith("/api/v1/models/facets"))).toBe(true),
      );
      expect(screen.getAllByRole("button", { name: "Filters" })[0]).toBeEnabled();
    });

    it("releases catalog requests after a primary error", async () => {
      const { requests } = renderVault({
        startup: true,
        routes: { "GET /api/v1/models/browse": json({ detail: "startup_failed" }, 500) },
      });
      await screen.findByText(/startup_failed/, {}, { timeout: 3000 });
      await waitFor(() =>
        expect(requests().some((request) => request.url.startsWith("/api/v1/models/facets"))).toBe(
          true,
        ),
      );
      expect(screen.getAllByRole("button", { name: "Filters" })[0]).toBeEnabled();
    });
  });

  describe("filters carried in the URL", () => {
    it("forwards the collection the URL selects", async () => {
      // `?c=` rather than `?collection=`: the short form is what the vault links
      // and the remembered-folder href both write.
      const { requests } = renderVault({ at: "/?c=parts", collections: [aCollection()] });

      await waitFor(() => expect(lastModelsQuery(requests).get("collection")).toBe("parts"));
    });

    it("forwards every tag the URL repeats", async () => {
      const { requests } = renderVault({ at: "/?tag=functional&tag=bracket" });

      await waitFor(() =>
        expect(lastModelsQuery(requests).getAll("tag")).toEqual(["functional", "bracket"]),
      );
    });

    it("forwards a recognised structured filter", async () => {
      const { requests } = renderVault({ at: "/?file_type=stl&file_type=3mf" });

      await waitFor(() =>
        expect(lastModelsQuery(requests).getAll("file_type")).toEqual(["stl", "3mf"]),
      );
    });

    it("drops a structured filter value the API does not accept", async () => {
      // The URL is user-editable, so an unknown value must never be forwarded —
      // the API would reject it and the user would see an error for a typo.
      const { requests } = renderVault({ at: "/?file_type=nonsense&file_type=stl" });

      await waitFor(() => expect(lastModelsQuery(requests).getAll("file_type")).toEqual(["stl"]));
    });

    it("forwards the favourites flag", async () => {
      const { requests } = renderVault({ at: "/?favorites=true" });

      await waitFor(() => expect(lastModelsQuery(requests).get("favorites")).toBe("true"));
      expect(lastMultipartQuery(requests).get("favorites")).toBe("true");
    });

    it("forwards a search term", async () => {
      const { requests } = renderVault({ at: "/?q=bracket" });

      await waitFor(() => expect(lastModelsQuery(requests).get("q")).toBe("bracket"));
    });
  });

  describe("Library filter projection", () => {
    it("removes malformed boolean constraints before browsing", async () => {
      const { requests } = renderVault({
        at: "/?printed=invalid&has_similar_candidates=false",
        models: [aModelListItem({ name: "Benchy" })],
      });
      await within(screen.getByRole("main")).findByText("Benchy");
      expect(lastModelsQuery(requests).has("printed")).toBe(false);
      expect(lastModelsQuery(requests).has("has_similar_candidates")).toBe(false);
    });

    it("replaces a malformed printer bookmark", async () => {
      const user = userEvent.setup();
      const { requests } = renderVault({
        at: "/?printer_id=-1&unknown=keep",
        auth: adminSession(),
        historyProbe: true,
        models: [aModelListItem({ name: "Benchy" })],
      });
      await within(screen.getByRole("main")).findByText("Benchy");
      expect(lastModelsQuery(requests).has("printer_id")).toBe(false);
      await waitFor(() =>
        expect(screen.getByTestId("vault-location")).not.toHaveTextContent("printer_id"),
      );
      expect(screen.getByTestId("vault-location")).toHaveTextContent("unknown=keep");
      await user.click(screen.getByRole("button", { name: "Open multipart location" }));
      await user.click(screen.getByRole("button", { name: "History back" }));
      expect(screen.getByTestId("vault-location")).not.toHaveTextContent("printer_id");
      expect(screen.getByTestId("vault-location")).toHaveTextContent("unknown=keep");
    });

    it("preserves a stored admin view when a member applies it", async () => {
      const user = userEvent.setup();
      const saved = aSavedView({ filters: { ...aSavedView().filters, printer_id: 7 } });
      const { requests, requestsWithMethod } = renderVault({
        auth: memberSession(),
        models: [aModelListItem({ name: "Benchy" })],
        routes: { "GET /api/v1/saved-views": json([saved]) },
      });
      await within(screen.getByRole("main")).findByText("Benchy");
      await waitForLibraryActions();
      await user.click(screen.getByRole("button", { name: /Saved views/ }));
      await user.click(await screen.findByRole("button", { name: saved.name }));
      expect(lastModelsQuery(requests).has("printer_id")).toBe(false);
      expect(screen.queryByText("Printer: 7")).not.toBeInTheDocument();
      expect(requestsWithMethod("PATCH")).toHaveLength(0);
      expect(saved.filters.printer_id).toBe(7);
    });

    it("saves only effective member filters", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderVault({
        at: "/?printer_id=7&printer_presence=none",
        auth: memberSession(),
        models: [aModelListItem({ name: "Benchy" })],
        routes: { "POST /api/v1/saved-views": json(aSavedView()) },
      });
      await within(screen.getByRole("main")).findByText("Benchy");
      await waitForLibraryActions();
      await user.click(screen.getByRole("button", { name: /Saved views/ }));
      await user.click(await screen.findByRole("button", { name: /Save current view/ }));
      const dialog = await screen.findByRole("dialog");
      await user.type(within(dialog).getByRole("textbox"), "Member view");
      await user.click(within(dialog).getByRole("button", { name: "Save view" }));
      await waitFor(() =>
        expect(
          JSON.parse(
            requestsWithMethod("POST").find((call) => call.url.includes("saved-views"))?.body ??
              "{}",
          ),
        ).toMatchObject({ filters: { printer_id: null, printer_presence: null } }),
      );
    });

    it("duplicates only effective member filters", async () => {
      const user = userEvent.setup();
      const saved = aSavedView({ filters: { ...aSavedView().filters, printer_id: 7 } });
      const { requestsWithMethod } = renderVault({
        auth: memberSession(),
        models: [aModelListItem({ name: "Benchy" })],
        routes: {
          "GET /api/v1/saved-views": json([saved]),
          "POST /api/v1/saved-views": json(aSavedView({ id: 2 })),
        },
      });
      await within(screen.getByRole("main")).findByText("Benchy");
      await waitForLibraryActions();
      await user.click(screen.getByRole("button", { name: /Saved views/ }));
      await user.click(await screen.findByRole("button", { name: `Duplicate ${saved.name}` }));
      await waitFor(() =>
        expect(
          JSON.parse(
            requestsWithMethod("POST").find((call) => call.url.includes("saved-views"))?.body ??
              "{}",
          ),
        ).toMatchObject({ filters: { printer_id: null, printer_presence: null } }),
      );
      expect(saved.filters.printer_id).toBe(7);
    });

    it("shares effective filters across Library requests", async () => {
      const { requests } = renderVault({
        at: "/?file_type=stl&file_type=bad&printed=no&tag=functional",
        models: [aModelListItem({ name: "Benchy" })],
      });
      await within(screen.getByRole("main")).findByText("Benchy");
      await openFilters();
      await waitFor(() =>
        expect(requests().some((call) => call.url.includes("/models/facets"))).toBe(true),
      );
      const facets = new URL(
        requests()
          .filter((call) => call.url.includes("/models/facets"))
          .at(-1)!.url,
        "http://test",
      ).searchParams;
      for (const params of [lastModelsQuery(requests), facets]) {
        expect(params.getAll("file_type")).toEqual(["stl"]);
        expect(params.get("printed")).toBe("false");
        expect(params.getAll("tag")).toEqual(["functional"]);
      }
    });
  });

  describe("collection navigation", () => {
    it("clears Model selection when entering another collection", async () => {
      const user = userEvent.setup();
      renderVault({
        models: [aModelListItem({ name: "Benchy" })],
        collections: [aCollection()],
      });
      await within(screen.getByRole("main")).findByText("Benchy");
      await waitForLibraryActions();
      await user.click(screen.getByRole("checkbox", { name: "Select Benchy" }));
      expect(screen.getAllByText("1 selected").length).toBeGreaterThan(0);

      await user.click(
        within(screen.getByRole("complementary")).getByRole("treeitem", {
          name: "Parts",
        }),
      );

      await waitFor(() => expect(screen.queryAllByText("1 selected")).toHaveLength(0));
      expect(screen.getByRole("checkbox", { name: "Select Benchy" })).not.toBeChecked();
    });

    it("keeps existing root collections visible beside an imported root", async () => {
      vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(1440);
      renderVault({
        collections: [
          aCollection({ id: 1, name: "Christine", path: "christine", model_count: 17 }),
          aCollection({ id: 2, name: "Pegboard", path: "pegboard", model_count: 8 }),
          aCollection({ id: 3, name: "Models", path: "models", model_count: 0 }),
        ],
      });

      const main = await screen.findByRole("main");
      for (const path of ["christine", "pegboard", "models"]) {
        await waitFor(() =>
          expect(main.querySelector(`[data-collection-path="${path}"]`)).toBeVisible(),
        );
      }
    });

    it("finds an original root after an overlapping import", async () => {
      renderVault({
        at: "/?q=christine",
        collections: [
          aCollection({ id: 1, name: "Christine", path: "christine", model_count: 17 }),
          aCollection({ id: 2, name: "Models", path: "models", model_count: 0 }),
        ],
      });

      expect(await screen.findByRole("treeitem", { name: "Christine" })).toBeVisible();
    });

    it("opens a collection from its grid card", async () => {
      const user = userEvent.setup();
      renderVault({ collections: [aCollection()] });

      const main = await screen.findByRole("main");
      await user.click(await within(main).findByRole("button", { name: /Parts/ }));

      expect(await pageHeading("Parts")).toBeVisible();
    });

    it("does not add history when the current collection breadcrumb is clicked", async () => {
      renderVault({ collections: [aCollection()], historyProbe: true });

      const main = await screen.findByRole("main");
      fireEvent.click(await within(main).findByRole("button", { name: /Parts/ }));
      expect(await pageHeading("Parts")).toBeVisible();

      const breadcrumb = within(main).getByRole("navigation");
      fireEvent.click(within(breadcrumb).getByText("Parts"));
      fireEvent.click(screen.getByRole("button", { name: "History back" }));

      await waitFor(() =>
        expect(screen.getByTestId("vault-location")).toHaveTextContent("/?type=all&sort=date-desc"),
      );
      expect(screen.getByRole("heading", { name: "Library", level: 1 })).toBeVisible();
    }, 20_000);

    it("shows multipart sets in the collection tree", async () => {
      renderVault({ multipartModels: [aMultipartSet()] });

      const outlinerFilter = screen.getByPlaceholderText("Filter outliner...");
      const outliner = outlinerFilter.closest("aside")!;
      expect(await within(outliner).findByText("Dragon figure")).toBeVisible();
    });

    it("asks the API only for what is directly in the selected folder", async () => {
      // The grid shows one level; descendants are reached by navigating into
      // them, which is what keeps a deep library from loading everything at once.
      const { requests } = renderVault({
        at: "/?c=parts",
        collections: [
          aCollection({ id: 1, name: "Parts", path: "parts" }),
          aCollection({ id: 2, name: "Brackets", path: "parts/brackets", parent_id: 1 }),
        ],
      });

      await waitFor(() => expect(lastModelsQuery(requests).get("direct")).toBe("true"));
    });

    it("offers the child folders of the selected one", async () => {
      renderVault({
        at: "/?c=parts",
        collections: [
          aCollection({ id: 1, name: "Parts", path: "parts" }),
          aCollection({ id: 2, name: "Brackets", path: "parts/brackets", parent_id: 1 }),
        ],
      });

      expect(await screen.findAllByText("Brackets")).not.toHaveLength(0);
    });

    it("traces a breadcrumb back to the root", async () => {
      renderVault({
        at: "/?c=parts/brackets",
        collections: [
          aCollection({ id: 1, name: "Parts", path: "parts" }),
          aCollection({ id: 2, name: "Brackets", path: "parts/brackets", parent_id: 1 }),
        ],
      });

      // Every level of the path has to be reachable, or the user is stranded in
      // a folder with no way back up.
      await waitFor(() => {
        const breadcrumb = screen.getByRole("navigation", { name: "Breadcrumbs" });
        expect(within(breadcrumb).getByText("Parts")).toBeVisible();
        expect(within(breadcrumb).getByText("Brackets")).toHaveAttribute("aria-current", "page");
      });
    });
  });

  describe("loading the library", () => {
    it("never asks for the whole collection tree", async () => {
      // Every page load fetched all 9,000 folders of the library in #295.
      const { requests } = renderVault({
        at: "/?c=parts",
        collections: [
          aCollection({ id: 1, name: "Parts", path: "parts" }),
          aCollection({ id: 2, name: "Brackets", path: "parts/brackets", parent_id: 1 }),
        ],
        models: [aModelListItem({ name: "Benchy" })],
      });
      await within(screen.getByRole("main")).findByText("Benchy");

      const whole = requests().filter(
        (call) => new URL(call.url, "http://test").pathname === "/api/v1/collections",
      );

      expect(whole).toEqual([]);
    });

    it.each([
      { from: "here", shown: "This folder only", pick: "With subfolders", to: "all" },
      { from: "all", shown: "With subfolders", pick: "This folder only", to: "here" },
    ])("offers $pick while showing $shown", async ({ from, shown, pick, to }) => {
      const user = userEvent.setup();
      const { requests } = renderVault({
        at: `/?c=parts&scope=${from}`,
        collections: [
          aCollection({ id: 1, name: "Parts", path: "parts" }),
          aCollection({ id: 2, name: "Brackets", path: "parts/brackets", parent_id: 1 }),
        ],
        models: [aModelListItem({ name: "Benchy", collection: "parts", collection_id: 1 })],
      });
      const main = within(screen.getByRole("main"));
      const scope = await main.findByRole("combobox", { name: "Subfolders" });
      await waitFor(() => expect(scope).toBeEnabled());
      expect(scope).toHaveDisplayValue(shown);
      await user.selectOptions(scope, pick);
      await waitFor(() => expect(scope).toHaveValue(to));
      await waitFor(() =>
        expect(
          requests()
            .map((call) => new URL(call.url, "http://test"))
            .filter((url) => url.pathname === "/api/v1/models/browse")
            .at(-1)
            ?.searchParams.get("direct"),
        ).toBe(to === "here" ? "true" : null),
      );
    });

    it("heads the folders of a collection with their number", async () => {
      renderVault({
        at: "/?c=parts",
        collections: [
          aCollection({ id: 1, name: "Parts", path: "parts" }),
          aCollection({ id: 2, name: "Brackets", path: "parts/brackets", parent_id: 1 }),
          aCollection({ id: 3, name: "Hinges", path: "parts/hinges", parent_id: 1 }),
        ],
        models: [aModelListItem({ name: "Benchy", collection: "parts", collection_id: 1 })],
      });
      const main = within(screen.getByRole("main"));
      expect(await main.findByRole("heading", { name: "Collections · 2" })).toBeInTheDocument();
      expect(main.getByRole("region", { name: "Collections" })).toBeInTheDocument();
    });

    it("shows server-provided folder identity on its card", async () => {
      renderVault({
        at: "/?scope=all",
        models: [
          aModelListItem({
            name: "Benchy",
            collection: "parts/brackets",
            collection_id: 2,
            collection_label: "Parts/Brackets",
          }),
        ],
      });

      const folderLabel = await within(screen.getByRole("main")).findByTitle("Parts/Brackets");
      expect(folderLabel).toHaveTextContent("Brackets");
    });
  });

  describe("moving between folders", () => {
    beforeAll(async function loadDescriptionRenderer() {
      await import("@/components/markdown-view");
    });

    const PARTS_TREE = [
      aCollection({ id: 1, name: "Parts", path: "parts" }),
      aCollection({ id: 2, name: "Brackets", path: "parts/brackets", parent_id: 1 }),
    ];

    /**
     * The open control of a folder card in the grid (the sidebar tree lists the
     * same names). The cards arrive with the open folder's children, after the
     * page has drawn; the card's button, not its frame, opens the folder.
     */
    async function folderCard(path: string) {
      return waitFor(() => {
        const card = screen
          .getByRole("main")
          .querySelector<HTMLElement>(
            `[data-collection-path="${path}"][role="button"], [data-collection-path="${path}"] button:not([role])`,
          );
        if (!card) throw new Error(`no folder card for ${path}`);
        return card;
      });
    }

    function requestsFor(
      requests: () => { method: string; url: string }[],
      prefix: string,
      collection: string,
    ) {
      return requests().filter(
        (call) =>
          call.method === "GET" &&
          new URL(call.url, "http://test").pathname === prefix &&
          new URLSearchParams(call.url.split("?")[1] ?? "").get("collection") === collection,
      );
    }

    it("shows the tree while initial filters load", async () => {
      const pending = Promise.withResolvers<Response>();
      const app = renderVault({
        collections: PARTS_TREE,
        routes: { "GET /api/v1/models/facets": () => pending.promise },
      });
      const folder = await screen.findByRole("treeitem", { name: /^Parts$/ });
      expect(app.requests().some((request) => request.url.includes("/models/facets"))).toBe(true);

      await act(async () => pending.resolve(json(EMPTY_FACETS)));
      await waitFor(() => expect(app.client.isFetching()).toBe(0));

      expect(folder).toBeInTheDocument();
    });

    it("keeps the card of a Model shown in both folders when moving between them", async () => {
      const user = userEvent.setup();
      const shared = aModelListItem({ id: 7, name: "Shared bracket" });
      const page = (models: ReturnType<typeof aModelListItem>[]) =>
        json({
          items: models.map((model) => ({ kind: "model", model })),
          total: models.length,
          next_cursor: null,
          browse_revision: "r1",
          authorization_revision: "a1",
          geometry_revision: null,
        });
      renderVault({
        at: "/?c=parts",
        collections: PARTS_TREE,
        routes: {
          "GET /api/v1/models/browse": (url) =>
            url.includes("parts%2Fbrackets")
              ? page([shared])
              : page([aModelListItem({ id: 8, name: "Shelf rig" }), shared]),
        },
      });
      const before = (await screen.findByText("Shared bracket")).closest("[data-library-key]");
      await user.click(await folderCard("parts/brackets"));
      expect(await pageHeading("Brackets")).toBeVisible();
      await waitFor(() => expect(screen.queryByText("Shelf rig")).not.toBeInTheDocument());
      expect(screen.getByText("Shared bracket").closest("[data-library-key]")).toBe(before);
    });

    it("keeps one coherent folder result while the destination loads", async () => {
      const user = userEvent.setup();
      const pending = Promise.withResolvers<Response>();
      const { requests } = renderVault({
        at: "/?c=parts",
        collections: PARTS_TREE,
        routes: {
          "GET /api/v1/models/browse": (url) => {
            const params = new URL(url, "http://test").searchParams;
            const childGroup =
              params.get("collection") === "parts/brackets" && !params.has("direct");
            if (params.get("collection") === "parts/brackets" && !childGroup)
              return pending.promise.then((response) => response.clone());
            return json({
              items: childGroup
                ? []
                : [{ kind: "model", model: aModelListItem({ name: "Shelf rig" }) }],
              total: childGroup ? 0 : 1,
              next_cursor: null,
              browse_revision: "r1",
              authorization_revision: "a1",
              geometry_revision: null,
            });
          },
        },
      });
      await screen.findByText("Shelf rig");
      await user.click(await folderCard("parts/brackets"));
      await waitFor(() =>
        expect(
          requestsFor(requests, "/api/v1/models/browse", "parts/brackets").filter(
            ({ url }) => new URL(url, "http://test").searchParams.get("direct") === "true",
          ),
        ).toHaveLength(1),
      );
      expect(screen.getByRole("heading", { name: "Parts" })).toBeVisible();
      expect(screen.getByText("Shelf rig")).toBeVisible();
      const sourceLink = screen.getByRole("link", { name: /Shelf rig/ });
      const sourceHref = new URL(sourceLink.getAttribute("href")!, "http://test");
      expect(sourceHref.searchParams.get("return")).toBe("/?c=parts&type=all&sort=date-desc&cid=1");
      expect(screen.queryByText("Bracket piece")).not.toBeInTheDocument();
      expect(await folderCard("parts/brackets")).toBeVisible();
      pending.resolve(
        json({
          items: [{ kind: "model", model: aModelListItem({ name: "Bracket piece" }) }],
          total: 1,
          next_cursor: null,
          browse_revision: "r1",
          authorization_revision: "a1",
          geometry_revision: null,
        }),
      );
      expect(await screen.findByText("Bracket piece")).toBeVisible();
      expect(screen.getByRole("heading", { name: "Brackets", level: 1 })).toBeVisible();
      expect(screen.queryByText("Shelf rig")).not.toBeInTheDocument();
      expect(
        screen.getByRole("main").querySelector('[data-collection-path="parts/brackets"]'),
      ).toBeNull();
    });

    it("keeps breadcrumbs with the displayed result across rapid destinations", async () => {
      const root = Promise.withResolvers<Response>();
      const child = Promise.withResolvers<Response>();
      const { requests } = renderVault({
        at: "/?c=parts",
        collections: PARTS_TREE,
        routes: {
          "GET /api/v1/models/browse": (url) => {
            const params = new URL(url, "http://test").searchParams;
            const collection = params.get("collection");
            const childGroup =
              params.get("collection") === "parts/brackets" && !params.has("direct");
            if (collection === null) return root.promise.then((response) => response.clone());
            if (collection === "parts/brackets" && !childGroup)
              return child.promise.then((response) => response.clone());
            return json({
              items: childGroup
                ? []
                : [{ kind: "model", model: aModelListItem({ name: "Displayed shelf" }) }],
              total: childGroup ? 0 : 1,
              next_cursor: null,
              browse_revision: "r1",
              authorization_revision: "a1",
              geometry_revision: null,
            });
          },
        },
      });
      await screen.findByText("Displayed shelf");
      const breadcrumb = within(screen.getByRole("main")).getByRole("navigation");
      fireEvent.click(within(breadcrumb).getByRole("button", { name: "Library" }));
      await waitFor(() =>
        expect(
          requests().some(
            (call) =>
              call.url.startsWith("/api/v1/models/browse?") &&
              !new URL(call.url, "http://test").searchParams.has("collection"),
          ),
        ).toBe(true),
      );
      expect(within(breadcrumb).getByText("Parts")).toBeVisible();
      fireEvent.click(await folderCard("parts/brackets"));
      await waitFor(() =>
        expect(
          requestsFor(requests, "/api/v1/models/browse", "parts/brackets").filter(
            ({ url }) => new URL(url, "http://test").searchParams.get("direct") === "true",
          ),
        ).toHaveLength(1),
      );
      root.resolve(
        json({
          items: [{ kind: "model", model: aModelListItem({ name: "Late root" }) }],
          total: 1,
          next_cursor: null,
          browse_revision: "r1",
          authorization_revision: "a1",
          geometry_revision: null,
        }),
      );
      expect(screen.getByRole("heading", { name: "Parts" })).toBeVisible();
      expect(within(breadcrumb).getByText("Parts")).toBeVisible();
      const href = new URL(
        screen.getByRole("link", { name: /Displayed shelf/ }).getAttribute("href")!,
        "http://test",
      );
      expect(href.searchParams.get("return")).toBe("/?c=parts&type=all&sort=date-desc&cid=1");
      expect(screen.queryByText("Late root")).not.toBeInTheDocument();
      child.resolve(
        json({
          items: [{ kind: "model", model: aModelListItem({ name: "Current bracket" }) }],
          total: 1,
          next_cursor: null,
          browse_revision: "r1",
          authorization_revision: "a1",
          geometry_revision: null,
        }),
      );
      await screen.findByText("Current bracket");
      expect(screen.getByRole("heading", { name: "Brackets", level: 1 })).toBeVisible();
      expect(within(breadcrumb).getByText("Brackets")).toBeVisible();
      expect(screen.queryByText("Displayed shelf")).not.toBeInTheDocument();
      expect(screen.queryByText("Late root")).not.toBeInTheDocument();
    });

    it("warms a folder when the pointer rests on its card", async () => {
      const user = userEvent.setup();
      const { requests } = renderVault({ at: "/?c=parts", collections: PARTS_TREE });
      await pageHeading("Parts");

      await user.hover(await folderCard("parts/brackets"));

      await waitFor(() =>
        expect(requestsFor(requests, "/api/v1/models/browse", "parts/brackets")).toHaveLength(1),
      );
      expect(requestsFor(requests, "/api/v1/models/facets", "parts/brackets")).toHaveLength(0);
    });

    it("leaves a folder alone that scrolls under a still pointer", async () => {
      const { requests } = renderVault({ at: "/?c=parts", collections: PARTS_TREE });
      await pageHeading("Parts");

      // A scroll stopping under the cursor enters the card without moving it.
      fireEvent.pointerEnter(await folderCard("parts/brackets"));
      await new Promise((resolve) => setTimeout(resolve, 400));

      expect(requestsFor(requests, "/api/v1/models/browse", "parts/brackets")).toHaveLength(0);
    });

    // No direct entries. The server resolves automatic scope on its first page.
    const autoScopeBrowse = {
      "GET /api/v1/models/browse": json({
        items: [],
        total: 0,
        next_cursor: null,
        browse_revision: "r1",
        authorization_revision: "a1",
        geometry_revision: null,
        effective_direct: false,
      }),
    };

    it("opens a warmed folder without asking the server again", async () => {
      const user = userEvent.setup();
      const { requests } = renderVault({
        at: "/?c=parts",
        collections: PARTS_TREE,
        routes: autoScopeBrowse,
      });
      await pageHeading("Parts");
      await user.hover(await folderCard("parts/brackets"));
      await waitFor(() =>
        expect(requestsFor(requests, "/api/v1/models/browse", "parts/brackets")).toHaveLength(1),
      );

      await user.click(await folderCard("parts/brackets"));

      await pageHeading("Brackets");
      const reads = requestsFor(requests, "/api/v1/models/browse", "parts/brackets");
      expect(reads).toHaveLength(1);
      expect(requestsFor(requests, "/api/v1/multipart-models", "parts/brackets")).toHaveLength(0);
    });

    it("warms a folder focused from the keyboard", async () => {
      const { requests } = renderVault({ at: "/?c=parts", collections: PARTS_TREE });
      await pageHeading("Parts");

      fireEvent.focus(await folderCard("parts/brackets"));

      await waitFor(() =>
        expect(requestsFor(requests, "/api/v1/models/browse", "parts/brackets")).toHaveLength(1),
      );
    });

    it("warms a folder hovered in the sidebar tree", async () => {
      const user = userEvent.setup();
      const { requests } = renderVault({ collections: [aCollection()] });
      const outliner = screen.getByPlaceholderText("Filter outliner...").closest("aside")!;

      await user.hover(await within(outliner).findByTitle("Parts"));

      await waitFor(() =>
        expect(requestsFor(requests, "/api/v1/models/browse", "parts")).toHaveLength(1),
      );
    });

    it("loads a hovered folder description on navigation", async () => {
      const user = userEvent.setup();
      const { requests } = renderVault({
        at: "/?c=parts",
        collections: [
          aCollection({ id: 1, name: "Parts", path: "parts" }),
          aCollection({
            id: 2,
            name: "Brackets",
            path: "parts/brackets",
            parent_id: 1,
            has_readme: true,
          }),
        ],
        routes: { "GET /api/v1/collections/2/readme": json({ readme: "Shelf brackets." }) },
      });
      await pageHeading("Parts");

      await user.hover(await folderCard("parts/brackets"));

      await waitFor(() =>
        expect(requestsFor(requests, "/api/v1/models/browse", "parts/brackets")).toHaveLength(1),
      );
      expect(
        requests().filter((call) => call.url.endsWith("/api/v1/collections/2/readme")),
      ).toHaveLength(0);
      await user.click(await folderCard("parts/brackets"));
      expect(await screen.findByText("Shelf brackets.")).toBeVisible();
    });

    it("opens a folder without restoring the tree it already shows", async () => {
      const user = userEvent.setup();
      const { requests } = renderVault({
        at: "/?c=parts%2Fbrackets",
        collections: [
          ...PARTS_TREE,
          aCollection({ id: 3, name: "Shelf", path: "parts/brackets/shelf", parent_id: 2 }),
        ],
      });
      await pageHeading("Brackets");
      const outliner = screen.getByPlaceholderText("Filter outliner...").closest("aside")!;
      await within(outliner).findByTitle("Parts/Brackets");
      const restores = () => requests().filter((call) => call.url.includes("/outliner/restore"));
      const levels = () =>
        requests().filter((call) => call.url.startsWith("/api/v1/outliner/collections"));
      expect(restores()).toHaveLength(1);
      const levelsBefore = levels().length;

      await user.click(await folderCard("parts/brackets/shelf"));

      expect(await pageHeading("Shelf")).toBeVisible();
      expect(await within(outliner).findByTitle("Parts/Brackets/Shelf")).toBeInTheDocument();
      expect(restores()).toHaveLength(1);
      // Only the newly opened level is read; the levels on screen stay put.
      const read = levels()
        .slice(levelsBefore)
        .map((call) => new URL(call.url, "http://test").searchParams.get("parent_id"));
      expect(read).toEqual(["2"]);
    });

    it("does not re-warm the folder that is already open", async () => {
      // Its data is on screen; the sidebar row for it is the most-hovered one.
      const user = userEvent.setup();
      const { requests, client } = renderVault({
        at: "/?c=parts",
        collections: PARTS_TREE,
        routes: autoScopeBrowse,
      });
      await pageHeading("Parts");
      await waitFor(() => {
        const reads = requestsFor(requests, "/api/v1/models/browse", "parts");
        expect(reads).toHaveLength(1);
      });
      // Past production's staleTime, a prefetch of this folder would refetch it.
      client.setDefaultOptions({ queries: { retry: false, staleTime: 0 } });
      const outliner = screen.getByPlaceholderText("Filter outliner...").closest("aside")!;

      await user.hover(within(outliner).getByTitle("Parts"));

      await new Promise((resolve) => setTimeout(resolve, 20));
      expect(requestsFor(requests, "/api/v1/models/browse", "parts")).toHaveLength(1);
    });

    it("warms multipart results after migrating the parts-only preference", async () => {
      // The retired selection becomes Everything, including multipart cards.
      window.localStorage.setItem("ps-vault-library-view", "components");
      const user = userEvent.setup();
      const { requests } = renderVault({ at: "/?c=parts", collections: PARTS_TREE });
      await pageHeading("Parts");

      await user.hover(await folderCard("parts/brackets"));

      await waitFor(() =>
        expect(requestsFor(requests, "/api/v1/models/browse", "parts/brackets")).toHaveLength(1),
      );
      expect(requestsFor(requests, "/api/v1/multipart-models", "parts/brackets")).toHaveLength(0);
    });

    it("warms a folder focused in the sidebar tree", async () => {
      const { requests } = renderVault({ collections: [aCollection()] });
      const outliner = screen.getByPlaceholderText("Filter outliner...").closest("aside")!;

      fireEvent.focus(await within(outliner).findByTitle("Parts"));

      await waitFor(() =>
        expect(requestsFor(requests, "/api/v1/models/browse", "parts")).toHaveLength(1),
      );
    });

    it("does not warm folders while the user is selecting", async () => {
      // In select mode a click toggles the folder instead of opening it.
      const user = userEvent.setup();
      const { requests } = renderVault({ at: "/?c=parts", collections: PARTS_TREE });
      await pageHeading("Parts");
      await waitForLibraryActions();
      await user.keyboard("s");

      await user.hover(await folderCard("parts/brackets"));

      await new Promise((resolve) => setTimeout(resolve, 20));
      expect(requestsFor(requests, "/api/v1/models/browse", "parts/brackets")).toHaveLength(0);
    });

    it("does not ask for the readme of a folder the list says has none", async () => {
      const user = userEvent.setup();
      const { requests } = renderVault({ at: "/?c=parts", collections: PARTS_TREE });
      await pageHeading("Parts");

      await user.click(await folderCard("parts/brackets"));

      await screen.findByRole("button", { name: /Add a description/ });
      expect(requests().some((call) => call.url.endsWith("/readme"))).toBe(false);
    });

    it("holds the collection header's place until the folder and its readme arrive", async () => {
      renderVault({
        at: "/?c=parts",
        collections: [aCollection({ id: 1, name: "Parts", path: "parts", has_readme: true })],
        routes: { "GET /api/v1/collections/1/readme": json({ readme: "Shelf rig parts." }) },
      });

      expect(screen.getByRole("status", { name: "Loading…" })).toBeInTheDocument();
      expect(await screen.findByText("Shelf rig parts.")).toBeVisible();
      expect(screen.queryByRole("status", { name: "Loading…" })).toBeNull();
    });

    it("shows the readme of a folder the list says has one", async () => {
      renderVault({
        at: "/?c=parts",
        collections: [aCollection({ id: 1, name: "Parts", path: "parts", has_readme: true })],
        routes: { "GET /api/v1/collections/1/readme": json({ readme: "Shelf rig parts." }) },
      });

      expect(await screen.findByText("Shelf rig parts.")).toBeVisible();
    });
  });

  describe("display preferences", () => {
    it("starts in the everything library view when no preference exists", async () => {
      renderVault({ models: [aModelListItem({ name: "Benchy" })] });

      await within(screen.getByRole("main")).findByText("Benchy");
      expect(screen.getAllByRole("button", { name: "Everything" })[0]).toHaveAttribute(
        "aria-pressed",
        "true",
      );
    });

    it("remembers a library view choice", async () => {
      const user = userEvent.setup();
      renderVault({ models: [aModelListItem({ name: "Benchy" })] });
      await within(screen.getByRole("main")).findByText("Benchy");

      await user.click(screen.getAllByRole("button", { name: "Multipart sets only" })[0]);

      expect(window.localStorage.getItem("ps-vault-library-view")).toBe("multipart");
    });

    it("migrates the retired parts-only preference to Everything", async () => {
      window.localStorage.setItem("ps-vault-library-view", "components");

      renderVault({ models: [aModelListItem({ name: "Benchy" })] });

      const everything = await screen.findAllByRole("button", { name: "Everything" });
      expect(everything[0]).toHaveAttribute("aria-pressed", "true");
    });

    it("falls back to everything when the remembered library view is unknown", async () => {
      window.localStorage.setItem("ps-vault-library-view", "unknown");

      renderVault({ models: [aModelListItem({ name: "Benchy" })] });

      await within(screen.getByRole("main")).findByText("Benchy");
      expect(screen.getAllByRole("button", { name: "Everything" })[0]).toHaveAttribute(
        "aria-pressed",
        "true",
      );
    });

    it("lets the URL override the remembered library view", async () => {
      window.localStorage.setItem("ps-vault-library-view", "components");

      renderVault({ at: "/?type=all", models: [aModelListItem({ name: "Benchy" })] });

      await within(screen.getByRole("main")).findByText("Benchy");
      expect(screen.getAllByRole("button", { name: "Everything" })[0]).toHaveAttribute(
        "aria-pressed",
        "true",
      );
    });

    it("opens in cards with a legacy list preference", async () => {
      window.localStorage.setItem("ps-vault-view", "list");
      renderVault({ models: [aModelListItem({ name: "Benchy" })] });

      const main = screen.getByRole("main");
      expect(await within(main).findByRole("heading", { name: "Benchy" })).toBeVisible();
      expect(main).toHaveAttribute("data-inspector-layout", "grid");
      expect(screen.queryByRole("button", { name: "List View" })).not.toBeInTheDocument();
    });

    it("writes a sort choice into the URL", async () => {
      const user = userEvent.setup();
      renderVault({ models: [aModelListItem({ name: "Benchy" })], historyProbe: true });
      await within(screen.getByRole("main")).findByText("Benchy");

      await user.selectOptions(sortButton(), "name-asc");

      expect(screen.getByTestId("vault-location")).toHaveTextContent("sort=name-asc");
    });

    it("restores URL-owned mode on history navigation", async () => {
      const user = userEvent.setup();
      renderVault({ models: [aModelListItem({ name: "Benchy" })], historyProbe: true });
      await within(screen.getByRole("main")).findByText("Benchy");

      await user.click(screen.getByRole("button", { name: "Open multipart location" }));
      expect(screen.getAllByRole("button", { name: "Multipart sets only" })[0]).toHaveAttribute(
        "aria-pressed",
        "true",
      );
      await user.click(screen.getByRole("button", { name: "History back" }));

      expect(screen.getAllByRole("button", { name: "Everything" })[0]).toHaveAttribute(
        "aria-pressed",
        "true",
      );
      expect(sortButton()).toHaveValue("date-desc");
    });

    it("asks for collapsed sets when they were left collapsed", async () => {
      window.localStorage.setItem("ps-vault-library-view", "grouped");
      const { requests } = renderVault({ models: [aModelListItem({ name: "Benchy" })] });
      await within(screen.getByRole("main")).findByText("Benchy");

      expect(lastModelsQuery(requests).get("view")).toBe("grouped");
    });

    it("remembers a sort choice", async () => {
      const user = userEvent.setup();
      renderVault({ models: [aModelListItem({ name: "Benchy" })] });
      await within(screen.getByRole("main")).findByText("Benchy");

      const sort = sortButton();
      await user.selectOptions(sort, "name-asc");

      expect(window.localStorage.getItem("ps-vault-sort")).toBe("name-asc");
    });

    it("restores the selected relevance ordering for Model browse", async () => {
      const user = userEvent.setup();
      const app = renderVault({ at: "/?q=benchy", models: [aModelListItem({ name: "Benchy" })] });
      await within(screen.getByRole("main")).findByText("Benchy");
      await user.selectOptions(sortButton(), "relevance");
      expect(window.localStorage.getItem("ps-vault-sort")).toBe("relevance");
      await waitFor(() =>
        expect(
          app
            .requests()
            .some(
              (request) =>
                request.url.includes("sort=relevance") && request.url.includes("q=benchy"),
            ),
        ).toBe(true),
      );
    });

    it("falls back to the newest sort when storage holds something unknown", async () => {
      window.localStorage.setItem("ps-vault-sort", "not-a-sort");

      renderVault({ models: [aModelListItem({ name: "Benchy" })] });

      await within(screen.getByRole("main")).findByText("Benchy");
      expect(sortButton()).toHaveValue("date-desc");
    });
  });

  it("releases the inspector shortcut when Documents takes over", async () => {
    const { unmount } = renderVault({
      withTopBar: true,
      historyProbe: true,
      matchesMedia: (query) => query !== "(max-width: 767px)",
      models: [aModelListItem({ id: 21, name: "Benchy" })],
    });
    const details = async () => {
      const button = await screen.findByLabelText("Show or hide details");
      expect(button).toHaveRole("button");
      expect(button).toBeVisible();
      return button;
    };
    const shortcut = () =>
      fireEvent.keyDown(window, { key: "b", code: "KeyB", ctrlKey: true, altKey: true });
    const trigger = await details();
    expect(shortcut()).toBe(false);
    expect(trigger).toHaveAttribute("aria-pressed", "true");
    fireEvent.click(screen.getByText("Open documents location"));
    expect(await screen.findByRole("heading", { name: "Documents", level: 2 })).toBeVisible();
    expect(trigger).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Show or hide details" })).toBeNull();
    expect(screen.queryByRole("complementary", { name: "Model details" })).toBeNull();
    expect(shortcut()).toBe(true);
    fireEvent.click(screen.getByText("History back"));
    expect(await details()).toHaveAttribute("aria-pressed", "true");
    unmount();
    expect(shortcut()).toBe(true);
  });

  describe("the documents tab", () => {
    it("asks for this folder's own documents when its scope says so", async () => {
      const app = renderVault({
        at: "/?c=parts&cid=1&v=docs&scope=here&q=ajuste",
        collections: [aCollection()],
      });

      await waitFor(() => {
        const request = app.requests().find(({ url }) => url.startsWith("/api/v1/documents"));
        const query = new URL(request?.url ?? "", "http://x").searchParams;
        expect(query.get("collection")).toBe("parts");
        expect(query.get("direct")).toBe("true");
        expect(query.get("q")).toBe("ajuste");
      });
    });

    it("follows the document tab through browser history", async () => {
      const user = userEvent.setup();
      renderVault({ historyProbe: true });
      await pageHeading("Library");

      await user.click(screen.getByRole("button", { name: "Open documents location" }));
      expect(await screen.findByRole("heading", { name: "Documents" })).toBeVisible();
      await user.click(screen.getByRole("button", { name: "History back" }));
      expect(await pageHeading("Library")).toBeVisible();
      expect(screen.queryByRole("heading", { name: "Documents" })).not.toBeInTheDocument();
      await user.click(screen.getByRole("button", { name: "History forward" }));

      expect(await screen.findByRole("heading", { name: "Documents" })).toBeVisible();
    });

    it("opens on the documents tab when the URL asks for it", async () => {
      renderVault({ at: "/?v=docs" });

      expect(await screen.findByRole("heading", { name: "Documents" })).toBeVisible();
    });
  });

  describe("the unified model library", () => {
    it("keeps referenced Models visible after retiring Organized", async () => {
      window.localStorage.setItem("ps-vault-library-view", "organized");
      renderVault({
        models: [
          aModelListItem({ id: 1, name: "Dragon body" }),
          aModelListItem({ id: 2, name: "Calibration cube" }),
        ],
        multipartModels: [aMultipartSet()],
      });

      expect(await screen.findByRole("link", { name: /Dragon figure/ })).toBeVisible();
      expect(screen.getByText("Calibration cube")).toBeVisible();
      expect(screen.getByText("Dragon body")).toBeVisible();
      expect(screen.getByText("Multipart")).toBeVisible();
      expect(screen.queryByRole("tab", { name: "Multipart sets" })).not.toBeInTheDocument();
    });

    it("keeps a root Model visible when its set belongs to another collection", async () => {
      window.localStorage.setItem("ps-vault-library-view", "organized");
      const nestedSet = aMultipartSet({ collection: "figures", collection_id: 1 });
      renderVault({
        collections: [aCollection({ id: 1, name: "Figures", slug: "figures", path: "figures" })],
        models: [
          aModelListItem({ id: 1, name: "Dragon body", collection: null }),
          aModelListItem({ id: 2, name: "Calibration cube", collection: null }),
        ],
        routes: {
          "GET /api/v1/multipart-models": (url) =>
            json(
              new URL(url, "http://printstash.test").searchParams.has("direct") ? [] : [nestedSet],
            ),
        },
      });

      expect(await screen.findByText("Calibration cube")).toBeVisible();
      expect(await screen.findByText("Dragon body")).toBeVisible();
    });

    it("reveals reusable component models in the everything view", async () => {
      const user = userEvent.setup();
      window.localStorage.setItem("ps-vault-library-view", "organized");
      renderVault({
        models: [aModelListItem({ id: 1, name: "Dragon body" })],
        multipartModels: [aMultipartSet()],
      });

      await screen.findByRole("link", { name: /Dragon figure/ });
      await user.click(screen.getAllByRole("button", { name: "Everything" })[0]);

      expect(await screen.findByText("Dragon body")).toBeVisible();
      expect(screen.getByRole("link", { name: /Dragon figure/ })).toHaveAttribute(
        "href",
        "/multipart-models/40?return=%2F%3Ftype%3Dall%26sort%3Ddate-desc%26v%3Dmodels",
      );
    });

    it("sorts the unified library by name", async () => {
      window.localStorage.setItem("ps-vault-sort", "name-asc");
      renderVault({
        models: [aModelListItem({ id: 2, name: "Alpha calibration" })],
        multipartModels: [aMultipartSet({ name: "Zebra figure", member_model_ids: [] })],
      });

      const model = await screen.findByText("Alpha calibration");
      const multipart = screen.getByRole("link", { name: /Zebra figure/ });

      expect(model.compareDocumentPosition(multipart) & Node.DOCUMENT_POSITION_FOLLOWING).not.toBe(
        0,
      );
    });

    it("shows only groupings in Multipart Sets", async () => {
      const user = userEvent.setup();
      renderVault({
        models: [
          aModelListItem({ id: 1, name: "Dragon body" }),
          aModelListItem({ id: 2, name: "Calibration cube" }),
        ],
        multipartModels: [aMultipartSet()],
      });

      await screen.findByRole("link", { name: /Dragon figure/ });
      await user.click(screen.getAllByRole("button", { name: "Multipart sets only" })[0]);

      await waitFor(() => expect(screen.queryByText("Dragon body")).not.toBeInTheDocument());
      expect(screen.queryByText("Calibration cube")).not.toBeInTheDocument();
      expect(screen.getByRole("link", { name: /Dragon figure/ })).toBeVisible();
    });

    it("reveals a matching Model with a retired Organized preference", async () => {
      window.localStorage.setItem("ps-vault-library-view", "organized");
      renderVault({
        at: "/?q=dragon",
        models: [aModelListItem({ id: 1, name: "Dragon body" })],
        multipartModels: [aMultipartSet()],
      });

      expect(await screen.findByText("Dragon body")).toBeVisible();
    });

    it("avoids the retired global grouping request", async () => {
      window.localStorage.setItem("ps-vault-library-view", "organized");
      renderVault({
        models: [aModelListItem({ id: 1, name: "Dragon body" })],
        routes: {
          "GET /api/v1/multipart-models": (url) =>
            new URL(url, "http://printstash.test").searchParams.has("direct")
              ? json([])
              : json({ detail: "multipart_grouping_unavailable" }, 503),
        },
      });

      expect(await screen.findByText("Dragon body")).toBeVisible();
      expect(screen.queryByText("[503] multipart_grouping_unavailable")).not.toBeInTheDocument();
    });

    it("keeps the normal workspace chrome for multipart-only bookmarks", async () => {
      renderVault({ at: "/?v=multipart", multipartModels: [aMultipartSet()] });

      expect(await pageHeading("Library")).toBeInTheDocument();
      expect(screen.getAllByRole("button", { name: "Multipart sets only" })[0]).toHaveAttribute(
        "aria-pressed",
        "true",
      );
      expect(screen.getAllByRole("button", { name: "Upload" })).not.toHaveLength(0);
      await waitForLibraryActions();
      await userEvent.click(screen.getAllByRole("button", { name: "More" })[0]);
      expect(screen.getByRole("menuitem", { name: "New multipart set" })).toBeEnabled();
      await userEvent.keyboard("{Escape}");
      await openFilters();
      expect(screen.getByText("Printer")).toBeInTheDocument();
    });
  });

  describe("permissions", () => {
    it("disables uploading for a signed-out visitor", async () => {
      // The control stays visible and says why, rather than vanishing — a missing
      // button reads as a broken page, a disabled one reads as "sign in".
      renderVault({ auth: memberSession({ user: null }) });

      await waitFor(() => {
        const upload = uploadButton();
        expect(upload).toBeDisabled();
        expect(upload).toHaveAttribute("title", expect.stringContaining("Sign in"));
      });
    });

    it("offers uploading to a signed-in user", async () => {
      renderVault();

      await waitForLibraryActions();
      expect(uploadButton()).toBeEnabled();
    });
  });

  describe("selection", () => {
    it("selects a multipart set directly from its card", async () => {
      const user = userEvent.setup();
      renderVault({ at: "/?type=multipart", multipartModels: [aMultipartSet()] });
      const checkbox = await screen.findByRole("checkbox", { name: "Select Dragon figure" });
      await user.click(checkbox);
      expect(checkbox).toBeChecked();
      expect(screen.getAllByText("1 selected").length).toBeGreaterThan(0);
      expect(await screen.findByRole("button", { name: "Delete" })).toBeVisible();
      expect(screen.queryByRole("button", { name: "Move" })).not.toBeInTheDocument();
      await user.keyboard("{Escape}");
      expect(checkbox).not.toBeChecked();
    });

    it("selects multipart cards in selection mode", async () => {
      const user = userEvent.setup();
      renderVault({ at: "/?type=multipart", multipartModels: [aMultipartSet()] });
      await screen.findByRole("link", { name: "Dragon figure" });
      await user.keyboard("s");
      await user.click(screen.getByRole("link", { name: "Dragon figure" }));
      expect(screen.getByRole("checkbox", { name: "Select Dragon figure" })).toBeChecked();
    });

    it("selects a Model range from the most recent toggle", async () => {
      const user = userEvent.setup();
      renderVault({
        models: ["First", "Second", "Third", "Fourth", "Last"].map((name, index) =>
          aModelListItem({ id: index + 1, name }),
        ),
      });
      await user.click(await screen.findByRole("checkbox", { name: "Select First" }));
      await user.click(screen.getByRole("checkbox", { name: "Select Third" }));
      await user.keyboard("{Shift>}");
      await user.click(screen.getByRole("link", { name: "Last" }));
      await user.keyboard("{/Shift}");
      expect(screen.getByRole("checkbox", { name: "Select Second" })).not.toBeChecked();
      for (const name of ["First", "Third", "Fourth", "Last"])
        expect(screen.getByRole("checkbox", { name: `Select ${name}` })).toBeChecked();
    });

    it("selects a range of multipart sets", async () => {
      const user = userEvent.setup();
      renderVault({
        multipartModels: [
          aMultipartSet(),
          aMultipartSet({ id: 41, name: "Middle" }),
          aMultipartSet({ id: 42, name: "Last" }),
        ],
      });
      await user.click(await screen.findByRole("checkbox", { name: "Select Dragon figure" }));
      await user.keyboard("{Shift>}");
      await user.click(screen.getByRole("link", { name: "Last" }));
      await user.keyboard("{/Shift}");
      expect(screen.getByRole("checkbox", { name: "Select Middle" })).toBeChecked();
      expect(screen.getByRole("checkbox", { name: "Select Last" })).toBeChecked();
      expect(screen.getAllByText("3 selected").length).toBeGreaterThan(0);
    });

    it("counts mixed selections independently when IDs overlap", async () => {
      const user = userEvent.setup();
      renderVault({
        models: [aModelListItem({ id: 40, name: "Standalone" })],
        multipartModels: [aMultipartSet()],
      });
      await user.click(await screen.findByRole("checkbox", { name: "Select Dragon figure" }));
      await user.click(screen.getByRole("button", { name: /Select all on screen/ }));
      expect(screen.getByRole("checkbox", { name: "Select Standalone" })).toBeChecked();
      expect(screen.getByRole("checkbox", { name: "Select Dragon figure" })).toBeChecked();
      expect(screen.getAllByText("2 selected").length).toBeGreaterThan(0);
    });

    it("clears multipart selection when changing library view", async () => {
      const user = userEvent.setup();
      renderVault({ multipartModels: [aMultipartSet()], historyProbe: true });
      await user.click(await screen.findByRole("checkbox", { name: "Select Dragon figure" }));
      await user.click(screen.getByRole("button", { name: "Open multipart location" }));
      await waitFor(() =>
        expect(screen.getByRole("checkbox", { name: "Select Dragon figure" })).not.toBeChecked(),
      );
    });

    it("hides multipart selection for signed-out readers", async () => {
      renderVault({ auth: signedOutSession(), multipartModels: [aMultipartSet()] });
      await screen.findByRole("link", { name: "Dragon figure" });
      expect(
        screen.queryByRole("checkbox", { name: "Select Dragon figure" }),
      ).not.toBeInTheDocument();
    });

    it("deletes only selected groupings", async () => {
      const user = userEvent.setup();
      const app = renderVault({
        at: "/?type=multipart",
        multipartModels: [aMultipartSet()],
        routes: { "DELETE /api/v1/multipart-models/40": json(null, 204) },
      });
      await user.click(await screen.findByRole("checkbox", { name: "Select Dragon figure" }));
      await user.click(await screen.findByRole("button", { name: "Delete" }));
      const dialog = await screen.findByRole("dialog");
      expect(dialog).toHaveTextContent("models, files, revisions and guides stay");
      await user.click(within(dialog).getByRole("button", { name: "Delete" }));
      await waitFor(() =>
        expect(screen.getByRole("checkbox", { name: "Select Dragon figure" })).not.toBeChecked(),
      );
      expect(app.requestsWithMethod("DELETE").map((r) => r.url)).toEqual([
        "/api/v1/multipart-models/40",
      ]);
      expect(
        app.requestsWithMethod("POST").filter((r) => r.url.includes("/models/batch/delete")),
      ).toHaveLength(0);
    });

    it("keeps a failed grouping selected after partial deletion", async () => {
      const user = userEvent.setup();
      const app = renderVault({
        multipartModels: [aMultipartSet(), aMultipartSet({ id: 41, name: "Protected set" })],
        routes: {
          "DELETE /api/v1/multipart-models/40": json(null, 204),
          "DELETE /api/v1/multipart-models/41": json({ detail: "permission_denied" }, 403),
        },
      });
      await user.click(await screen.findByRole("checkbox", { name: "Select Dragon figure" }));
      await user.click(screen.getByRole("button", { name: /Select all on screen/ }));
      await user.click(await screen.findByRole("button", { name: "Delete" }));
      await user.click(
        within(await screen.findByRole("dialog")).getByRole("button", {
          name: "Delete",
        }),
      );
      await waitFor(() => expect(app.requestsWithMethod("DELETE")).toHaveLength(2));
      await waitFor(() =>
        expect(screen.getByRole("checkbox", { name: "Select Dragon figure" })).not.toBeChecked(),
      );
      expect(screen.getByRole("checkbox", { name: "Select Protected set" })).toBeChecked();
    });

    it("cancels grouping deletion without sending a request", async () => {
      const user = userEvent.setup();
      const app = renderVault({ multipartModels: [aMultipartSet()] });
      await user.click(await screen.findByRole("checkbox", { name: "Select Dragon figure" }));
      await user.click(await screen.findByRole("button", { name: "Delete" }));
      await user.click(
        within(await screen.findByRole("dialog")).getByRole("button", { name: "Cancel" }),
      );
      expect(app.requestsWithMethod("DELETE")).toHaveLength(0);
      expect(screen.getByRole("checkbox", { name: "Select Dragon figure" })).toBeChecked();
    });

    it("starts batch actions from a card checkbox", async () => {
      const user = userEvent.setup();
      renderVault({ models: [aModelListItem({ name: "Benchy" })] });
      const checkbox = await screen.findByRole("checkbox", { name: "Select Benchy" });
      expect(checkbox).not.toBeChecked();
      expect(screen.queryByRole("button", { name: "Done" })).not.toBeInTheDocument();

      await user.click(checkbox);

      expect(checkbox).toBeChecked();
      expect(screen.getByRole("button", { name: "Done" })).toBeVisible();
      expect(screen.getAllByText("1 selected").length).toBeGreaterThan(0);
      await user.click(checkbox);
      expect(checkbox).not.toBeChecked();
      expect(screen.queryByRole("button", { name: "Done" })).not.toBeInTheDocument();
      expect(
        screen.queryByRole("button", { name: "Select all matching items" }),
      ).not.toBeInTheDocument();
    });

    it("selects a folder directly from its card", async () => {
      const user = userEvent.setup();
      renderVault({ collections: [aCollection({ name: "Parts", path: "parts" })] });
      const checkbox = await screen.findByRole("checkbox", { name: "Select folder Parts" });
      await user.click(checkbox);
      expect(checkbox).toBeChecked();
      expect(screen.getAllByText("1 selected").length).toBeGreaterThan(0);
      await user.keyboard("{Escape}");
      expect(checkbox).not.toBeChecked();
      expect(screen.queryByRole("button", { name: "Done" })).not.toBeInTheDocument();
    });

    it("counts what the user selected", async () => {
      const user = userEvent.setup();
      renderVault({
        models: [
          aModelListItem({ id: 1, name: "Benchy" }),
          aModelListItem({ id: 2, name: "Cube" }),
        ],
      });
      await within(screen.getByRole("main")).findByText("Benchy");
      await waitForLibraryActions();

      await user.click(screen.getByRole("checkbox", { name: "Select Benchy" }));

      // The count renders in both the desktop toolbar and the mobile bar.
      expect(await screen.findAllByText(/1 selected/)).not.toHaveLength(0);
    });
  });

  describe("recent folders", () => {
    it("remembers a visited folder by its names", async () => {
      renderVault({
        auth: adminSession({ verified: true }),
        at: "/?c=parts%2Fbrackets",
        collections: [
          aCollection({ id: 1, name: "Parts", path: "parts" }),
          aCollection({ id: 2, name: "Brackets", path: "parts/brackets", parent_id: 1 }),
        ],
      });

      await waitFor(() =>
        expect(window.localStorage.getItem("ps-recent-folders-identified.1")).toBe(
          JSON.stringify([[2, "parts/brackets", "Parts/Brackets"]]),
        ),
      );
    });

    it("still offers folders an older version remembered", async () => {
      // Those were stored as bare paths, before labels were kept (#295).
      const user = userEvent.setup();
      window.localStorage.setItem("ps-recent-folders", JSON.stringify(["parts"]));
      renderVault({
        auth: adminSession({ verified: true }),
        models: [aModelListItem({ name: "Benchy" })],
        collections: [aCollection()],
      });
      await within(screen.getByRole("main")).findByText("Benchy");

      await user.click(screen.getAllByRole("button", { name: /Recent/ }).at(-1)!);

      expect(
        await screen.findByRole("menuitem", { name: "Parts" }, { timeout: 5000 }),
      ).toBeInTheDocument();
    });

    it("ignores a stored list that is not an array", async () => {
      // The value is a UI convenience written by this component, but a user can
      // edit it — a crash here would take the whole vault page down.
      window.localStorage.setItem("ps-recent-folders", '{"not":"an array"}');

      renderVault({
        auth: adminSession({ verified: true }),
        models: [aModelListItem({ name: "Benchy" })],
      });

      expect(await within(screen.getByRole("main")).findByText("Benchy")).toBeInTheDocument();
    });

    it("ignores a stored list that is not JSON", async () => {
      window.localStorage.setItem("ps-recent-folders", "broken");

      renderVault({
        auth: adminSession({ verified: true }),
        models: [aModelListItem({ name: "Benchy" })],
      });

      expect(await within(screen.getByRole("main")).findByText("Benchy")).toBeInTheDocument();
    });
  });

  describe("new collection deep link", () => {
    it("consumes the request in the same replacement as filter normalization", async () => {
      const onReplace = vi.fn<(href: string) => void>();
      const app = renderVault({
        at: "/?c=parts&tag=a&tag=b&file_type=gcode&file_type=bogus&newCollection=1&cid=1",
        collections: [aCollection()],
        historyProbe: true,
        onReplace,
      });

      expect(await screen.findByRole("dialog", { name: "New collection" })).toBeVisible();
      await waitFor(() => expect(lastModelsQuery(app.requests).get("collection")).toBe("parts"));
      expect(lastModelsQuery(app.requests).getAll("file_type")).toEqual(["gcode"]);
      expect(onReplace.mock.calls).toEqual([
        ["/?c=parts&tag=a&tag=b&type=all&sort=date-desc&file_type=gcode&cid=1"],
      ]);
    });

    it("keeps the dialog closed when the collection identity resolves late", async () => {
      const lookup = Promise.withResolvers<void>();
      const user = userEvent.setup();
      const onReplace = vi.fn<(href: string) => void>();
      renderVault({
        at: "/?c=parts&newCollection=1&file_type=gcode",
        collections: [aCollection()],
        historyProbe: true,
        onReplace,
        routes: {
          "GET /api/v1/collections/lookup": () =>
            lookup.promise.then(() => json({ collection: aCollectionNode(), ancestors: [] })),
        },
      });

      const dialog = await screen.findByRole("dialog", { name: "New collection" });
      await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
      lookup.resolve();
      const filtered = "/?c=parts&file_type=gcode&type=all&sort=date-desc";
      await waitFor(() =>
        expect(screen.getByTestId("vault-location")).toHaveTextContent(`${filtered}&cid=1`),
      );
      expect(onReplace.mock.calls).toEqual([[filtered], [`${filtered}&cid=1`]]);
      expect(screen.queryByRole("dialog")).toBeNull();
    });

    it("keeps a dismissed request out of history", async () => {
      const user = userEvent.setup();
      renderVault({
        at: "/?c=parts&newCollection=1&file_type=gcode&sort=name-desc",
        collections: [aCollection()],
        historyProbe: true,
      });
      const dialog = await screen.findByRole("dialog", { name: "New collection" });
      await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
      // The closed dialog remains mounted during its exit transition.
      // Any dialog after Back must belong to the restored entry.
      await waitFor(() => expect(dialog).not.toBeInTheDocument());
      const location = screen.getByTestId("vault-location");
      await waitFor(() => expect(location).toHaveTextContent("cid=1"));
      const origin = location.textContent;
      expect(origin).toContain("file_type=gcode");
      expect(origin).not.toContain("newCollection");
      await user.click(screen.getByRole("button", { name: "Open multipart location" }));
      expect(location).toHaveTextContent("type=multipart");
      await user.click(screen.getByRole("button", { name: "History back" }));
      expect(location.textContent).toBe(origin);
      expect(screen.queryByRole("dialog")).toBeNull();
      await user.click(screen.getByRole("button", { name: "History forward" }));
      expect(location).toHaveTextContent("type=multipart");
      expect(screen.queryByRole("dialog")).toBeNull();
    });
  });

  describe("upload deep link", () => {
    it("opens the upload dialog for ?upload=1", async () => {
      renderVault({ at: "/?upload=1" });

      expect(await screen.findByRole("dialog")).toBeInTheDocument();
    });

    it("rejects an upload intent without verified edit access", async () => {
      const permission = Promise.withResolvers<Response>();
      const onReplace = vi.fn<(href: string) => void>();
      const app = renderVault({
        at: "/?upload=1&file_type=gcode&printer_id=7",
        auth: memberSession(),
        historyProbe: true,
        onReplace,
        routes: { "GET /api/v1/collections/search": () => permission.promise },
      });

      await waitFor(() =>
        expect(app.requests().some((request) => request.url.includes("/collections/search"))).toBe(
          true,
        ),
      );
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
      await act(async () => permission.resolve(json({ items: [], next_cursor: null })));
      await waitFor(() =>
        expect(screen.getByTestId("vault-location")).not.toHaveTextContent("upload=1"),
      );
      expect(onReplace.mock.calls).toEqual([
        ["/?upload=1&file_type=gcode&type=all&sort=date-desc"],
        ["/?file_type=gcode&type=all&sort=date-desc"],
      ]);
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    });

    it("reports a failed access check once while withdrawing the upload intent", async () => {
      const onReplace = vi.fn<(href: string) => void>();
      renderVault({
        at: "/?upload=1&type=all&sort=date-desc",
        auth: memberSession(),
        historyProbe: true,
        onReplace,
        routes: { "GET /api/v1/collections/search": json({ detail: "access_check_down" }, 500) },
      });

      await waitFor(() =>
        expect(screen.getByTestId("vault-location")).toHaveTextContent("/?type=all&sort=date-desc"),
      );
      expect(onReplace.mock.calls).toEqual([["/?type=all&sort=date-desc"]]);
      await waitFor(() => expect(document.querySelectorAll("[data-sonner-toast]")).toHaveLength(1));
      expect(screen.getByTestId("history-length")).toHaveTextContent(/^1$/);
    });

    it("opens an upload intent for a member with an editable collection", async () => {
      renderVault({
        at: "/?upload=1",
        auth: memberSession(),
        collections: [aCollection({ effective_role: "edit" })],
      });

      expect(await screen.findByRole("dialog")).toBeInTheDocument();
    });
  });

  describe("tag filtering", () => {
    it("keeps a tag from the URL in the active filters", async () => {
      renderVault({
        at: "/?tag=functional",
        models: [aModelListItem({ name: "Benchy" })],
        tags: [aTag({ name: "functional", slug: "functional" })],
      });

      await within(screen.getByRole("main")).findByText("Benchy");
      // The chip is the only way back out of a tag that arrived in the URL, so
      // losing it strands the user in a filtered view they cannot widen.
      expect(screen.getByRole("button", { name: /Clear all/ })).toBeInTheDocument();
    });
  });

  describe("creating a folder", () => {
    it("waits for the selected parent before offering collection creation", async () => {
      const pending = Promise.withResolvers<Response>();
      const { requests } = renderVault({
        at: "/?c=parts&cid=1",
        collections: [aCollection()],
        routes: {
          "GET /api/v1/collections/lookup": () =>
            pending.promise.then((response) => response.clone()),
        },
      });
      await waitFor(() =>
        expect(
          requests().some((request) => request.url.startsWith("/api/v1/collections/lookup")),
        ).toBe(true),
      );
      const create = within(screen.getByRole("main")).getByRole("button", {
        name: "New collection",
      });
      expect(create).toBeDisabled();

      pending.resolve(json({ collection: aCollectionNode(), ancestors: [] }));

      await waitFor(() => expect(create).toBeEnabled());
    });

    it("POSTs the folder under the one the user is in", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderVault({
        at: "/?c=parts",
        collections: [aCollection()],
        models: [aModelListItem({ name: "Benchy" })],
        routes: { "POST /api/v1/collections": json(aCollection({ id: 9, name: "Bolts" })) },
      });
      await within(screen.getByRole("main")).findByText("Benchy");

      await waitForLibraryActions();
      await user.click(
        within(screen.getByRole("main")).getByRole("button", { name: "New collection" }),
      );
      await user.type(
        within(screen.getByRole("dialog", { name: "New collection" })).getByRole("textbox", {
          name: "Name",
        }),
        "Bolts",
      );
      await user.click(screen.getByRole("button", { name: "Create collection" }));

      await waitFor(() =>
        expect(
          requestsWithMethod("POST").find((request) => request.url === "/api/v1/collections")?.url,
        ).toBe("/api/v1/collections"),
      );
      // The parent travels as an id, not as a path prefix, so renaming the parent
      // cannot orphan a folder created under its old name.
      expect(
        JSON.parse(
          requestsWithMethod("POST").find((request) => request.url === "/api/v1/collections")
            ?.body ?? "{}",
        ),
      ).toMatchObject({
        name: "Bolts",
        parent_id: 1,
      });
    });

    it("creates at the root when no folder is selected", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderVault({
        models: [aModelListItem({ name: "Benchy" })],
        routes: { "POST /api/v1/collections": json(aCollection({ id: 9, name: "Bolts" })) },
      });
      await within(screen.getByRole("main")).findByText("Benchy");

      await waitForLibraryActions();
      await user.click(
        within(screen.getByRole("main")).getByRole("button", { name: "New collection" }),
      );
      await user.type(
        within(screen.getByRole("dialog", { name: "New collection" })).getByRole("textbox", {
          name: "Name",
        }),
        "Bolts",
      );
      await user.click(screen.getByRole("button", { name: "Create collection" }));

      await waitFor(() =>
        expect(
          JSON.parse(
            requestsWithMethod("POST").find((request) => request.url === "/api/v1/collections")
              ?.body ?? "{}",
          ),
        ).toMatchObject({
          name: "Bolts",
          parent_id: null,
        }),
      );
    });

    it("refuses to create a folder with no name", async () => {
      const user = userEvent.setup();
      renderVault({ models: [aModelListItem({ name: "Benchy" })] });
      await within(screen.getByRole("main")).findByText("Benchy");

      await waitForLibraryActions();
      await user.click(
        within(screen.getByRole("main")).getByRole("button", { name: "New collection" }),
      );

      await user.click(screen.getByRole("button", { name: "Create collection" }));

      expect(await screen.findByText("Enter a collection name.")).toBeVisible();
    });

    it("abandons the form on cancel", async () => {
      const user = userEvent.setup();
      renderVault({ models: [aModelListItem({ name: "Benchy" })] });
      await within(screen.getByRole("main")).findByText("Benchy");
      await waitForLibraryActions();
      await user.click(
        within(screen.getByRole("main")).getByRole("button", { name: "New collection" }),
      );

      await user.click(screen.getByRole("button", { name: "Cancel" }));

      expect(screen.queryByPlaceholderText("Collection name...")).toBeNull();
    });
  });

  describe("acting on several models at once", () => {
    async function selectBoth(user: ReturnType<typeof userEvent.setup>) {
      await within(screen.getByRole("main")).findByText("Benchy");
      await waitForLibraryActions();
      await user.keyboard("s");
      await user.click(screen.getByRole("button", { name: /Select all on screen/ }));
    }

    it("moves the selection in one request", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderVault({
        collections: [aCollection()],
        models: [
          aModelListItem({ id: 1, name: "Benchy" }),
          aModelListItem({ id: 2, name: "Cube" }),
        ],
        routes: {
          "POST /api/v1/models/batch/move": json({
            succeeded_ids: [1, 2],
            succeeded_versions: {
              1: anEditingBase({ edit_version: 9 }),
              2: anEditingBase({ edit_version: 9 }),
            },
            succeeded_count: 2,
            failed: [],
            failed_count: 0,
          }),
        },
      });
      await selectBoth(user);

      await user.click(await screen.findByRole("button", { name: "Move" }));
      const dialog = await screen.findByRole("dialog");
      await user.click(await within(dialog).findByRole("option", { name: "None (root)" }));
      await user.click(within(dialog).getByRole("button", { name: "Move here" }));

      await waitFor(() =>
        expect(requestsWithMethod("POST").some((call) => call.url.includes("/batch/move"))).toBe(
          true,
        ),
      );
    });

    it("keeps Undo while the folder a Model left is read again", async () => {
      const SLOW_PAGE_MS = 200;
      const user = userEvent.setup();
      const folders = collectionTreeRoutes([aCollection()]);
      const lookup = Promise.withResolvers<void>();
      let moved = false;
      const authority = () => ({
        browse_revision: moved ? "r2" : "r1",
        authorization_revision: moved ? "a2" : "a1",
      });
      renderVault({
        at: "/?c=parts&cid=1",
        collections: [aCollection()],
        routes: {
          "GET /api/v1/models/browse/revision": () =>
            json({ ...authority(), geometry_revision: "g1" }),
          "GET /api/v1/models/browse": async () => {
            if (moved) await new Promise((resolve) => setTimeout(resolve, SLOW_PAGE_MS));
            return json({
              items: moved
                ? []
                : [{ kind: "model", model: aModelListItem({ id: 1, name: "Benchy" }) }],
              total: moved ? 0 : 1,
              next_cursor: null,
              ...authority(),
              geometry_revision: null,
            });
          },
          "GET /api/v1/collections/lookup": async (url, init) => {
            if (moved) await lookup.promise;
            const answer = folders["GET /api/v1/collections/lookup"];
            return answer instanceof Function ? answer(url, init) : answer!;
          },
          "POST /api/v1/models/batch/move": () => {
            moved = true;
            return json({
              succeeded_ids: [1],
              succeeded_versions: { 1: anEditingBase({ edit_version: 9 }) },
              succeeded_count: 1,
              failed: [],
              failed_count: 0,
            });
          },
        },
      });
      await selectBoth(user);
      await user.click(await screen.findByRole("button", { name: "Move" }));
      const dialog = await screen.findByRole("dialog");
      await user.click(await within(dialog).findByRole("option", { name: "None (root)" }));
      await user.click(within(dialog).getByRole("button", { name: "Move here" }));

      expect(await screen.findByRole("button", { name: "Undo" })).toBeVisible();
      lookup.resolve();

      await waitFor(() =>
        expect(within(screen.getByRole("main")).queryByText("Benchy")).not.toBeInTheDocument(),
      );
      expect(screen.getByRole("button", { name: "Undo" })).toBeVisible();
    });

    it("deletes the selection in one request", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderVault({
        models: [
          aModelListItem({ id: 1, name: "Benchy" }),
          aModelListItem({ id: 2, name: "Cube" }),
        ],
        routes: { "POST /api/v1/models/batch/delete": json({ succeeded_ids: [1, 2] }) },
      });
      await selectBoth(user);

      await user.click(await screen.findByRole("button", { name: "Delete" }));
      const dialog = await screen.findByRole("dialog");
      await user.click(within(dialog).getByRole("button", { name: /Delete|Move to trash/ }));

      await waitFor(() =>
        expect(requestsWithMethod("POST").some((call) => call.url.includes("/batch/delete"))).toBe(
          true,
        ),
      );
    });

    it("leaves select mode when the user is done", async () => {
      // Done clears the choices and restores browsing; the checkboxes remain
      // available for starting another selection directly.
      const user = userEvent.setup();
      renderVault({
        models: [
          aModelListItem({ id: 1, name: "Benchy" }),
          aModelListItem({ id: 2, name: "Cube" }),
        ],
      });
      await within(screen.getByRole("main")).findByText("Benchy");
      await waitForLibraryActions();
      await user.click(screen.getByRole("checkbox", { name: "Select Benchy" }));

      await user.click(screen.getByRole("button", { name: "Done" }));

      expect(screen.getByRole("checkbox", { name: "Select Benchy" })).not.toBeChecked();
      expect(screen.queryByRole("button", { name: "Done" })).not.toBeInTheDocument();
    });
  });

  describe("selecting everything the filters match", () => {
    const SELECTION = "GET /api/v1/models/browse/selection";
    const benchy = aModelListItem({ id: 1, name: "Benchy", collection: "parts", tags: ["draft"] });
    const cube = aModelListItem({ id: 2, name: "Cube", collection: "tools", edit_version: 4 });
    const matchingButton = () => screen.getByRole("button", { name: /Select all matching items/ });
    const searchOf = (url: string) => new URL(url, "http://test").searchParams;

    async function startSelecting(user: ReturnType<typeof userEvent.setup>) {
      await within(screen.getByRole("main")).findByText("Benchy");
      await waitForLibraryActions();
      await user.keyboard("s");
    }
    function selectionReads(app: ReturnType<typeof renderVault>) {
      return app.requests().filter((call) => call.url.includes("/models/browse/selection"));
    }

    it("asks once for a library many screens long", async () => {
      const user = userEvent.setup();
      const library = Array.from({ length: 1200 }, (_, index) =>
        aModelListItem({ id: index + 1, name: index === 0 ? "Benchy" : `Model ${index + 1}` }),
      );
      let selecting = false;
      const app = renderVault({
        models: library.slice(0, 1),
        routes: {
          "GET /api/v1/models/browse": (url) => {
            const search = searchOf(url);
            const start = Number(search.get("cursor") ?? 0);
            const end = selecting ? start + Number(search.get("limit")) : 1;
            return json({
              items: library.slice(start, end).map((model) => ({ kind: "model", model })),
              total: selecting ? library.length : 1,
              next_cursor: selecting && end < library.length ? String(end) : null,
              browse_revision: "r1",
              authorization_revision: "a1",
              geometry_revision: null,
            });
          },
          [SELECTION]: json(aLibrarySelectionPage(library)),
        },
      });
      await startSelecting(user);
      const before = app.requests().length;
      selecting = true;

      await user.click(matchingButton());

      expect(await screen.findAllByText("1200 selected")).not.toHaveLength(0);
      expect(
        app
          .requests()
          .slice(before)
          .filter((call) => call.url.includes("/models/browse")),
      ).toHaveLength(1);
      expect(searchOf(selectionReads(app)[0]!.url).has("limit")).toBe(false);
    });

    it("asks for the filters on screen", async () => {
      const user = userEvent.setup();
      const app = renderVault({ at: "/?q=bench&tag=draft&fav=1", models: [benchy] });
      await startSelecting(user);

      await user.click(matchingButton());

      expect(await screen.findAllByText("1 selected")).not.toHaveLength(0);
      const cards = app
        .requests()
        .findLast((call) => call.url.startsWith("/api/v1/models/browse?"));
      const shown = searchOf(cards!.url);
      shown.delete("limit");
      expect([...searchOf(selectionReads(app)[0]!.url)]).toEqual([...shown]);
    });

    it("joins the answers of a view longer than one", async () => {
      const user = userEvent.setup();
      const app = renderVault({
        models: [benchy],
        routes: {
          [SELECTION]: (url) => {
            const cursor = searchOf(url).get("cursor");
            if (cursor === null)
              return json(aLibrarySelectionPage([benchy], { total: 3, next_cursor: "empty" }));
            if (cursor === "empty")
              return json(aLibrarySelectionPage([], { total: 3, next_cursor: "last" }));
            return json(
              aLibrarySelectionPage([cube], {
                total: 3,
                multipart: [{ id: 40, name: "Dragon figure" }],
              }),
            );
          },
        },
      });
      await startSelecting(user);

      await user.click(matchingButton());

      expect(await screen.findAllByText("3 selected")).not.toHaveLength(0);
      expect(selectionReads(app).map((call) => searchOf(call.url).get("cursor"))).toEqual([
        null,
        "empty",
        "last",
      ]);
      expect(screen.getByRole("checkbox", { name: "Select Benchy" })).toBeChecked();
    });

    it("stops on cancel, after showing how far it got", async () => {
      const user = userEvent.setup();
      let signal: AbortSignal | null | undefined;
      renderVault({
        models: [benchy, cube],
        routes: {
          [SELECTION]: (url, init) => {
            if (!searchOf(url).has("cursor"))
              return json(aLibrarySelectionPage([benchy], { total: 20_000, next_cursor: "next" }));
            signal = init?.signal;
            return new Promise(() => {});
          },
        },
      });
      await startSelecting(user);
      await user.click(screen.getByRole("checkbox", { name: "Select Cube" }));

      await user.click(matchingButton());
      const progress = await screen.findByRole("button", { name: "Selecting… 1 of 20,000" });
      expect(progress).toHaveAttribute("aria-disabled", "true");
      await user.click(progress);
      await user.click(screen.getByRole("button", { name: "Cancel" }));

      expect(signal?.aborted).toBe(true);
      expect(matchingButton()).toBeEnabled();
      expect(screen.getAllByText("1 selected")).not.toHaveLength(0);
      expect(screen.getByRole("checkbox", { name: "Select Cube" })).toBeChecked();
      expect(screen.getByRole("checkbox", { name: "Select Benchy" })).not.toBeChecked();
    });

    it("stays empty when the user is done before the answer arrives", async () => {
      const user = userEvent.setup();
      const slow = Promise.withResolvers<Response>();
      renderVault({ models: [benchy], routes: { [SELECTION]: () => slow.promise } });
      await startSelecting(user);
      await user.click(matchingButton());

      await user.click(screen.getByRole("button", { name: "Done" }));
      await act(async () => {
        slow.resolve(json(aLibrarySelectionPage([benchy])));
        await slow.promise;
      });
      await act(() => new Promise((resolve) => setTimeout(resolve, 50)));

      expect(screen.queryAllByText("1 selected")).toHaveLength(0);
      expect(screen.getByRole("checkbox", { name: "Select Benchy" })).not.toBeChecked();
    });

    it.each([
      { failure: "a dropped connection", answer: () => Promise.reject(new TypeError("Failed")) },
      { failure: "a server restart", answer: () => json({ detail: "unavailable" }, 503) },
    ])("goes on from where $failure stopped it", async ({ answer }) => {
      const user = userEvent.setup();
      let connected = false;
      const app = renderVault({
        models: [benchy],
        routes: {
          [SELECTION]: (url) => {
            if (!searchOf(url).has("cursor"))
              return json(aLibrarySelectionPage([benchy], { total: 2, next_cursor: "next" }));
            return connected ? json(aLibrarySelectionPage([cube], { total: 2 })) : answer();
          },
        },
      });
      await startSelecting(user);

      await user.click(matchingButton());
      expect(await screen.findByText("Selection stopped at 1 of 2")).toBeVisible();
      expect(screen.getByRole("checkbox", { name: "Select Benchy" })).not.toBeChecked();
      connected = true;
      await user.click(screen.getByRole("button", { name: "Continue" }));

      expect(await screen.findAllByText("2 selected")).not.toHaveLength(0);
      expect(selectionReads(app).map((call) => searchOf(call.url).get("cursor"))).toEqual([
        null,
        "next",
        "next",
      ]);
    });

    it("keeps the earlier selection when access changes during the read", async () => {
      const user = userEvent.setup();
      const app = renderVault({
        models: [benchy, cube],
        routes: {
          [SELECTION]: (url) =>
            searchOf(url).has("cursor")
              ? json({ detail: "browse_refresh_required" }, 409)
              : json(aLibrarySelectionPage([benchy], { total: 2, next_cursor: "stale" })),
        },
      });
      await startSelecting(user);
      await user.click(screen.getByRole("checkbox", { name: "Select Cube" }));

      await user.click(matchingButton());

      await waitFor(() => expect(selectionReads(app)).toHaveLength(2));
      await waitFor(() => expect(matchingButton()).toBeEnabled());
      expect(screen.queryByRole("button", { name: "Continue" })).toBeNull();
      expect(screen.getByRole("checkbox", { name: "Select Cube" })).toBeChecked();
      expect(screen.getByRole("checkbox", { name: "Select Benchy" })).not.toBeChecked();
    });

    it("asks to narrow a view beyond the ceiling", async () => {
      const user = userEvent.setup();
      const app = renderVault({
        models: [benchy],
        routes: {
          [SELECTION]: json(
            aLibrarySelectionPage([benchy], { total: 250_001, next_cursor: "next" }),
          ),
        },
      });
      await startSelecting(user);

      await user.click(matchingButton());

      expect(await screen.findByText(/250,001.*250,000/)).toBeVisible();
      expect(selectionReads(app)).toHaveLength(1);
      expect(matchingButton()).toBeEnabled();
      expect(screen.getByRole("checkbox", { name: "Select Benchy" })).not.toBeChecked();
    });

    it("starts over for a filter changed during the read", async () => {
      const user = userEvent.setup();
      const slow = Promise.withResolvers<Response>();
      renderVault({
        historyProbe: true,
        models: [benchy],
        multipartModels: [aMultipartSet()],
        routes: {
          [SELECTION]: (url) =>
            searchOf(url).get("view") === "multipart"
              ? json(aLibrarySelectionPage([], { multipart: [{ id: 40, name: "Dragon figure" }] }))
              : slow.promise,
        },
      });
      await startSelecting(user);
      await user.click(matchingButton());

      fireEvent.click(screen.getByText("Open multipart location"));
      await waitFor(() => expect(matchingButton()).toBeEnabled());
      await user.click(matchingButton());
      expect(await screen.findAllByText("1 selected")).not.toHaveLength(0);
      await act(async () => {
        slow.resolve(json(aLibrarySelectionPage([benchy, cube])));
        await slow.promise;
      });
      await act(() => new Promise((resolve) => setTimeout(resolve, 50)));

      expect(screen.getAllByText("1 selected")).not.toHaveLength(0);
      expect(screen.queryAllByText("2 selected")).toHaveLength(0);
    });

    it("offers a fresh read after coming back to the folder it was left in", async () => {
      const user = userEvent.setup();
      renderVault({
        historyProbe: true,
        models: [benchy],
        routes: { [SELECTION]: () => new Promise(() => {}) },
      });
      await startSelecting(user);
      await user.click(matchingButton());
      await screen.findByRole("button", { name: "Selecting…" });

      fireEvent.click(screen.getByText("Open multipart location"));
      await waitFor(() => expect(matchingButton()).toBeEnabled());
      fireEvent.click(screen.getByText("History back"));
      await within(screen.getByRole("main")).findByText("Benchy");

      expect(matchingButton()).toBeEnabled();
      expect(screen.queryByRole("button", { name: "Selecting…" })).toBeNull();
    });

    it("puts every moved item back where it came from, without the unticked one", async () => {
      const user = userEvent.setup();
      const plate = aModelListItem({ id: 3, name: "Plate", collection: "parts", edit_version: 7 });
      const moved = (init?: RequestInit) => {
        // SAFETY: batchMoveModels always sends the versions it was given.
        const body = JSON.parse(String(init?.body)) as {
          model_ids: number[];
          expected_versions: Record<string, { edit_version: number }>;
        };
        return json({
          succeeded_ids: body.model_ids,
          succeeded_versions: Object.fromEntries(
            Object.entries(body.expected_versions).map(([id, { edit_version }]) => [
              id,
              anEditingBase({ edit_version: edit_version + 10 }),
            ]),
          ),
          succeeded_count: body.model_ids.length,
          failed: [],
          failed_count: 0,
        });
      };
      const app = renderVault({
        collections: [aCollection({ id: 2, name: "Spares", path: "spares" })],
        models: [benchy],
        routes: {
          [SELECTION]: json(aLibrarySelectionPage([benchy, cube, plate])),
          "POST /api/v1/models/batch/move": (_url, init) => moved(init),
        },
      });
      await startSelecting(user);
      await user.click(matchingButton());
      expect(await screen.findAllByText("3 selected")).not.toHaveLength(0);

      await user.click(screen.getByRole("checkbox", { name: "Select Benchy" }));
      await user.click(await screen.findByRole("button", { name: /Move/ }));
      const dialog = await screen.findByRole("dialog");
      await user.click(await within(dialog).findByRole("option", { name: /Spares/ }));
      await user.click(within(dialog).getByRole("button", { name: /^Move/ }));
      await user.click(await screen.findByRole("button", { name: "Undo" }));

      await waitFor(() =>
        expect(
          app
            .requestsWithMethod("POST")
            .filter((call) => call.url.endsWith("/batch/move"))
            .map((call) => JSON.parse(call.body)),
        ).toEqual([
          {
            model_ids: [2, 3],
            collection: "spares",
            expected_versions: {
              2: anEditingBase({ edit_version: 4 }),
              3: anEditingBase({ edit_version: 7 }),
            },
          },
          {
            model_ids: [2],
            collection: "tools",
            expected_versions: { 2: anEditingBase({ edit_version: 14 }) },
          },
          {
            model_ids: [3],
            collection: "parts",
            expected_versions: { 3: anEditingBase({ edit_version: 17 }) },
          },
        ]),
      );
    });

    it("restores the tags of a Model that had no card", async () => {
      const user = userEvent.setup();
      const app = renderVault({
        models: [benchy],
        tags: [aTag()],
        routes: {
          [SELECTION]: json(
            aLibrarySelectionPage([{ ...cube, tags: ["draft", "spare"] }], { total: 1 }),
          ),
          "POST /api/v1/models/batch/tags": json({
            succeeded_ids: [2],
            succeeded_versions: { 2: anEditingBase({ edit_version: 9 }) },
            succeeded_count: 1,
            failed: [],
            failed_count: 0,
          }),
          "PATCH /api/v1/models/2": json({ id: 2, tags: ["draft", "spare"], edit_version: 12 }),
        },
      });
      await startSelecting(user);
      await user.click(matchingButton());
      await screen.findAllByText("1 selected");
      await user.click(await screen.findByRole("button", { name: "Tag" }));
      const dialog = await screen.findByRole("dialog");
      await user.type(within(dialog).getAllByRole("combobox")[0]!, "functional{Enter}");
      await user.click(within(dialog).getByRole("button", { name: /Apply/ }));

      await user.click(await screen.findByRole("button", { name: "Undo" }));

      await waitFor(() =>
        expect(JSON.parse(app.requestsWithMethod("PATCH").at(-1)?.body ?? "{}")).toMatchObject({
          tags: ["draft", "spare"],
        }),
      );
    });
  });

  describe("renaming the open collection", () => {
    it("keeps a single heading click in browse mode", async () => {
      const user = userEvent.setup();
      renderVault({ at: "/?c=parts", collections: [aCollectionNode()] });

      await user.click(
        await screen.findByRole("heading", { name: "Parts", level: 1 }, { timeout: 3000 }),
      );

      expect(screen.queryByRole("dialog")).toBeNull();
    });

    it("opens the collection name on double-click", async () => {
      const user = userEvent.setup();
      renderVault({ at: "/?c=parts", collections: [aCollectionNode()] });

      await user.dblClick(
        await screen.findByRole("heading", { name: "Parts", level: 1 }, { timeout: 3000 }),
      );

      const name = await screen.findByRole("textbox", { name: "Collection name" });
      expect(name).toHaveValue("Parts");
      expect(name).toHaveFocus();
      expect(screen.queryByRole("dialog")).toBeNull();
      expect(screen.getByRole("heading", { name: "Parts", level: 1 })).toBeVisible();
    });

    describe("when someone else renamed the folder first", () => {
      async function draftOver(saved: { name: string; path: string }) {
        const user = userEvent.setup();
        const collection = aCollectionNode();
        const versions: (string | null)[] = [];
        const app = renderVault({
          at: "/?c=parts&cid=1",
          collections: [collection],
          historyProbe: true,
          routes: {
            "PATCH /api/v1/collections/1": (_url, init) => {
              versions.push(new Headers(init?.headers).get("If-Match"));
              if (versions.length === 1) return json({ detail: "edit_conflict" }, 412);
              Object.assign(collection, { name: "Mine", path: "mine", edit_version: 6 });
              return json(collection);
            },
          },
        });
        await user.dblClick(
          await screen.findByRole("heading", { name: "Parts", level: 1 }, { timeout: 3000 }),
        );
        const name = await screen.findByRole("textbox", { name: "Collection name" });
        await user.clear(name);
        await user.type(name, "Mine");
        const drafted = collection.edit_version;
        Object.assign(collection, { ...saved, slug: saved.path, edit_version: 5 });
        return { user, app, versions, drafted };
      }

      it("saves the typed name over the reviewed one", async () => {
        const { user, versions, drafted } = await draftOver({ name: "Theirs", path: "parts" });
        await user.keyboard("{Enter}");
        await user.click(await screen.findByRole("button", { name: "Review latest version" }));
        const latest = await screen.findByRole("region", { name: "Latest saved version" });
        expect(within(latest).getByText("Theirs")).toBeVisible();
        expect(screen.getByRole("textbox", { name: "Collection name" })).toHaveValue("Mine");

        await user.click(screen.getByRole("button", { name: /Save my draft/ }));

        expect(await pageHeading("Mine")).toBeVisible();
        expect(versions).toEqual([
          expect.stringMatching(new RegExp(`-v${drafted}"$`)),
          expect.stringMatching(/-v5"$/),
        ]);
      });

      it("returns to the typed name without saving it", async () => {
        const { user, versions } = await draftOver({ name: "Theirs", path: "parts" });
        await user.keyboard("{Enter}");
        await user.click(await screen.findByRole("button", { name: "Review latest version" }));
        expect(await screen.findByRole("region", { name: "Your version" })).toHaveTextContent(
          "Mine",
        );

        await user.click(screen.getByRole("button", { name: "Keep editing" }));

        expect(screen.getByRole("textbox", { name: "Collection name" })).toHaveValue("Mine");
        expect(screen.queryByRole("alert")).toBeNull();
        expect(versions).toHaveLength(1);
      });

      it("gives up the typed name for the latest one", async () => {
        const { user, versions } = await draftOver({ name: "Theirs", path: "parts" });
        await user.keyboard("{Enter}");
        await user.click(await screen.findByRole("button", { name: "Review latest version" }));

        await user.click(await screen.findByRole("button", { name: "Use latest version" }));

        expect(await pageHeading("Theirs")).toBeVisible();
        expect(screen.queryByRole("textbox", { name: "Collection name" })).toBeNull();
        expect(versions).toHaveLength(1);
      });

      it("keeps the typed name while the page follows the folder to its new path", async () => {
        const { user, app, versions, drafted } = await draftOver({
          name: "Theirs",
          path: "theirs",
        });

        await act(() => app.client.invalidateQueries({ queryKey: queryKeys.collections }));
        await waitFor(() =>
          expect(screen.getByTestId("vault-location")).toHaveTextContent("c=theirs"),
        );
        const name = screen.getByRole("textbox", { name: "Collection name" });
        expect(name).toHaveValue("Mine");
        await user.type(name, "{Enter}");

        expect(await screen.findByRole("button", { name: "Review latest version" })).toBeVisible();
        expect(versions).toEqual([expect.stringMatching(new RegExp(`-v${drafted}"$`))]);
      });
    });

    it("follows the acknowledged renamed collection path", async () => {
      const user = userEvent.setup();
      const collection = aCollectionNode();
      const app = renderVault({
        at: "/?c=parts&sort=name-asc",
        collections: [collection],
        historyProbe: true,
        routes: {
          "PATCH /api/v1/collections/1": () => {
            Object.assign(collection, {
              name: "Spare parts",
              path: "spare-parts",
              slug: "spare-parts",
              edit_version: collection.edit_version + 1,
            });
            return json(collection);
          },
        },
      });
      const pencil = await screen.findByRole("button", { name: "Rename Parts" }, { timeout: 3000 });
      pencil.focus();
      await user.keyboard("{Enter}");
      const name = await screen.findByRole("textbox", { name: "Collection name" });
      await user.clear(name);
      await user.type(name, "  Spare parts  {Enter}");

      expect(await pageHeading("Spare parts")).toBeVisible();
      expect(screen.getByTestId("vault-location")).toHaveTextContent(
        "/?c=spare-parts&sort=name-asc",
      );
      const writes = app.requestsWithMethod("PATCH");
      expect(writes).toHaveLength(1);
      expect(writes[0].url).toContain("/api/v1/collections/1");
      expect(JSON.parse(writes[0].body ?? "{}")).toEqual({ name: "Spare parts" });
    });

    it.each([
      ["collection_already_exists", "A collection with that name is already in this folder."],
      ["collection_name_in_trash", "A collection in the Trash still holds that name"],
      ["collection_path_conflict", "A subfolder of this collection would clash"],
    ])("says why the server refused the name (%s)", async (code, sentence) => {
      const user = userEvent.setup();
      renderVault({
        at: "/?c=parts",
        collections: [aCollectionNode()],
        routes: { "PATCH /api/v1/collections/1": json({ detail: code }, 409) },
      });
      await user.click(
        await screen.findByRole("button", { name: "Rename Parts" }, { timeout: 3000 }),
      );
      const name = screen.getByRole("textbox", { name: "Collection name" });
      await user.clear(name);
      await user.type(name, "Brackets{Enter}");

      expect(await screen.findByText(new RegExp(sentence))).toBeInTheDocument();
      expect(screen.queryByText(/could not be completed/)).toBeNull();
      expect(screen.getByRole("textbox", { name: "Collection name" })).toHaveValue("Brackets");
    });

    it("keeps recent descendants reachable after renaming their parent", async () => {
      const user = userEvent.setup();
      const parent = aCollectionNode();
      const child = aCollectionNode({
        id: 2,
        name: "Brackets",
        slug: "brackets",
        path: "parts/brackets",
        parent_id: 1,
      });
      window.localStorage.setItem(
        "ps-recent-folders-identified",
        JSON.stringify([[2, "parts/brackets", "Parts/Brackets"]]),
      );
      renderVault({
        auth: adminSession({ verified: true }),
        at: "/?c=parts",
        collections: [parent, child],
        routes: {
          "PATCH /api/v1/collections/1": () => {
            Object.assign(parent, {
              name: "Spares",
              path: "spares",
              slug: "spares",
              edit_version: 2,
            });
            child.path = "spares/brackets";
            return json(parent);
          },
        },
      });
      await user.click(
        await screen.findByRole("button", { name: "Rename Parts" }, { timeout: 3000 }),
      );
      await user.clear(screen.getByRole("textbox", { name: "Collection name" }));
      await user.type(screen.getByRole("textbox", { name: "Collection name" }), "Spares{Enter}");
      await pageHeading("Spares");
      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

      await user.click(screen.getByRole("button", { name: "Recent" }));
      await user.click(
        await screen.findByRole("menuitem", { name: "Spares/Brackets" }, { timeout: 5000 }),
      );

      expect(await pageHeading("Brackets")).toBeVisible();
      expect(
        JSON.parse(window.localStorage.getItem("ps-recent-folders-identified.1") ?? "[]"),
      ).toContainEqual([2, "spares/brackets", "Spares/Brackets"]);
    });

    it("retires the rename draft when navigation changes", async () => {
      const user = userEvent.setup();
      renderVault({ at: "/?c=parts", collections: [aCollectionNode()], historyProbe: true });
      await user.click(
        await screen.findByRole("button", { name: "Rename Parts" }, { timeout: 3000 }),
      );
      await user.clear(screen.getByRole("textbox", { name: "Collection name" }));
      await user.type(screen.getByRole("textbox", { name: "Collection name" }), "Private draft");

      fireEvent.click(screen.getByRole("button", { name: "Open multipart location" }));

      expect(screen.queryByDisplayValue("Private draft")).toBeNull();
      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    });

    it("retires the rename draft with its session", async () => {
      const user = userEvent.setup();
      renderVault({ at: "/?c=parts", collections: [aCollectionNode()] });
      await user.click(
        await screen.findByRole("button", { name: "Rename Parts" }, { timeout: 3000 }),
      );
      await user.clear(screen.getByRole("textbox", { name: "Collection name" }));
      await user.type(screen.getByRole("textbox", { name: "Collection name" }), "Private draft");

      act(() => clearLogin());

      expect(screen.queryByDisplayValue("Private draft")).toBeNull();
    });

    it("does not navigate after a rename outlives the library", async () => {
      const user = userEvent.setup();
      const pending = Promise.withResolvers<Response>();
      const app = renderVault({
        at: "/?c=parts",
        collections: [aCollectionNode()],
        routes: { "PATCH /api/v1/collections/1": () => pending.promise },
      });
      await user.click(
        await screen.findByRole("button", { name: "Rename Parts" }, { timeout: 3000 }),
      );
      await user.clear(screen.getByRole("textbox", { name: "Collection name" }));
      await user.type(screen.getByRole("textbox", { name: "Collection name" }), "Spares{Enter}");
      await waitFor(() => expect(app.requestsWithMethod("PATCH")).toHaveLength(1));
      app.rerender(<HistoryProbe />);
      await user.click(screen.getByRole("button", { name: "Open multipart location" }));

      await act(async () => {
        pending.resolve(
          json(
            aCollectionNode({ name: "Spares", slug: "spares", path: "spares", edit_version: 2 }),
          ),
        );
        await pending.promise;
      });

      expect(screen.getByTestId("vault-location")).toHaveTextContent(
        "/?type=multipart&sort=name-asc",
      );
      expect(screen.queryByText("Renamed 1 folder")).toBeNull();
    });

    it("can rename after returning from a retired pending save", async () => {
      const user = userEvent.setup();
      const pending = Promise.withResolvers<Response>();
      const nextPending = Promise.withResolvers<Response>();
      let attempts = 0;
      const app = renderVault({
        at: "/?c=parts",
        collections: [aCollectionNode()],
        historyProbe: true,
        routes: {
          "PATCH /api/v1/collections/1": () =>
            ++attempts === 1 ? pending.promise : nextPending.promise,
        },
      });
      await user.click(
        await screen.findByRole("button", { name: "Rename Parts" }, { timeout: 3000 }),
      );
      await user.clear(screen.getByRole("textbox", { name: "Collection name" }));
      await user.paste("Spares");
      await user.keyboard("{Enter}");
      await waitFor(() => expect(app.requestsWithMethod("PATCH")).toHaveLength(1));
      await user.click(screen.getByRole("button", { name: "Open multipart location" }));
      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

      await user.click(screen.getByRole("button", { name: "History back" }));
      await user.click(
        await screen.findByRole("button", { name: "Rename Parts" }, { timeout: 3000 }),
      );

      const name = await screen.findByRole("textbox", { name: "Collection name" });
      expect(name).toBeEnabled();
      expect(name).toHaveValue("Parts");
      await user.clear(name);
      await user.paste("New draft");
      await user.keyboard("{Enter}");
      await waitFor(() => expect(app.requestsWithMethod("PATCH")).toHaveLength(2));
      await act(async () => {
        pending.resolve(json({ detail: "collection_already_exists" }, 409));
        await pending.promise;
      });
      expect(name).toHaveAttribute("readonly");
      expect(name).toHaveValue("New draft");
      await act(async () => {
        nextPending.resolve(json({ detail: "collection_already_exists" }, 409));
        await nextPending.promise;
      });
      await waitFor(() => expect(name).not.toHaveAttribute("readonly"));
      expect(name).toHaveValue("New draft");
    });

    it("retires a pending collection receipt when edit access is lost", async () => {
      const user = userEvent.setup();
      const pending = Promise.withResolvers<Response>();
      const collection = aCollectionNode();
      const app = renderVault({
        at: "/?c=parts",
        collections: [collection],
        auth: memberSession(),
        historyProbe: true,
        routes: { "PATCH /api/v1/collections/1": () => pending.promise },
      });
      await user.click(
        await screen.findByRole("button", { name: "Rename Parts" }, { timeout: 3000 }),
      );
      await user.clear(screen.getByRole("textbox", { name: "Collection name" }));
      await user.type(screen.getByRole("textbox", { name: "Collection name" }), "Spares{Enter}");
      await waitFor(() => expect(app.requestsWithMethod("PATCH")).toHaveLength(1));
      collection.effective_role = "view";
      await act(async () => {
        await app.client.invalidateQueries({ queryKey: queryKeys.collections });
      });
      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
      collection.effective_role = "admin";
      await act(async () => {
        await app.client.invalidateQueries({ queryKey: queryKeys.collections });
      });
      await user.click(
        await screen.findByRole("button", { name: "Rename Parts" }, { timeout: 3000 }),
      );
      const name = screen.getByRole("textbox", { name: "Collection name" });
      await user.clear(name);
      await user.type(name, "New draft");

      await act(async () => {
        pending.resolve(
          json(
            aCollectionNode({ name: "Spares", slug: "spares", path: "spares", edit_version: 2 }),
          ),
        );
        await pending.promise;
      });

      expect(name).toBeEnabled();
      expect(name).toHaveValue("New draft");
      expect(screen.getByTestId("vault-location")).not.toHaveTextContent("spares");
    });

    it("discards a cancelled collection name draft", async () => {
      const user = userEvent.setup();
      const app = renderVault({ at: "/?c=parts", collections: [aCollectionNode()] });
      const pencil = await screen.findByRole("button", { name: "Rename Parts" }, { timeout: 3000 });
      await user.click(pencil);
      await user.clear(screen.getByRole("textbox", { name: "Collection name" }));
      await user.type(screen.getByRole("textbox", { name: "Collection name" }), "Discard me");

      await user.keyboard("{Escape}");
      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
      await user.click(pencil);

      expect(screen.getByRole("textbox", { name: "Collection name" })).toHaveValue("Parts");
      expect(app.requestsWithMethod("PATCH")).toHaveLength(0);
    });

    it("closes an unchanged inline collection name without writing", async () => {
      const user = userEvent.setup();
      const app = renderVault({ at: "/?c=parts", collections: [aCollectionNode()] });
      const pencil = await screen.findByRole("button", { name: "Rename Parts" }, { timeout: 3000 });
      await user.click(pencil);
      await user.keyboard("{Enter}");
      expect(screen.queryByRole("textbox", { name: "Collection name" })).toBeNull();
      expect(pencil).toHaveFocus();
      expect(app.requestsWithMethod("PATCH")).toHaveLength(0);
    });

    it("saves an inline collection name on blur", async () => {
      const user = userEvent.setup();
      const collection = aCollectionNode();
      const app = renderVault({
        at: "/?c=parts",
        collections: [collection],
        routes: {
          "PATCH /api/v1/collections/1": () => {
            Object.assign(collection, {
              name: "Spares",
              path: "spares",
              slug: "spares",
              edit_version: 2,
            });
            return json(collection);
          },
        },
      });
      await user.click(
        await screen.findByRole("button", { name: "Rename Parts" }, { timeout: 3000 }),
      );
      await user.clear(screen.getByRole("textbox", { name: "Collection name" }));
      await user.type(screen.getByRole("textbox", { name: "Collection name" }), "Spares");
      await user.click(document.body);
      expect(await pageHeading("Spares")).toBeVisible();
      expect(app.requestsWithMethod("PATCH")).toHaveLength(1);
    });

    it("refuses a blank collection name", async () => {
      const user = userEvent.setup();
      const app = renderVault({ at: "/?c=parts", collections: [aCollectionNode()] });
      await user.click(
        await screen.findByRole("button", { name: "Rename Parts" }, { timeout: 3000 }),
      );
      const name = screen.getByRole("textbox", { name: "Collection name" });
      await user.clear(name);
      await user.type(name, "   {Enter}");

      expect(screen.getByRole("alert")).toHaveTextContent("Enter a name.");
      expect(screen.getByRole("textbox", { name: "Collection name" })).toBeVisible();
      expect(app.requestsWithMethod("PATCH")).toHaveLength(0);
    });

    it("keeps a pending collection rename locked on repeated activation", async () => {
      const user = userEvent.setup();
      const pending = Promise.withResolvers<Response>();
      const app = renderVault({
        at: "/?c=parts",
        collections: [aCollectionNode()],
        routes: { "PATCH /api/v1/collections/1": () => pending.promise },
      });
      const pencil = await screen.findByRole("button", { name: "Rename Parts" }, { timeout: 3000 });
      await user.click(pencil);
      const name = screen.getByRole("textbox", { name: "Collection name" });
      await user.clear(name);
      await user.type(name, "Spares{Enter}");
      await waitFor(() => expect(app.requestsWithMethod("PATCH")).toHaveLength(1));

      await user.keyboard("{Enter}{Escape}");
      fireEvent.blur(name);

      expect(name).toHaveAttribute("readonly");
      expect(name).toHaveValue("Spares");
      expect(app.requestsWithMethod("PATCH")).toHaveLength(1);
      await act(async () => {
        pending.resolve(json({ detail: "collection_already_exists" }, 409));
        await pending.promise;
      });
      await waitFor(() => expect(name).not.toHaveAttribute("readonly"));
    });

    it("retains the collection name after a rejected rename", async () => {
      const user = userEvent.setup();
      const app = renderVault({
        at: "/?c=parts",
        collections: [aCollectionNode()],
        routes: {
          "PATCH /api/v1/collections/1": json({ detail: "collection_already_exists" }, 409),
        },
      });
      await user.click(
        await screen.findByRole("button", { name: "Rename Parts" }, { timeout: 3000 }),
      );
      const name = screen.getByRole("textbox", { name: "Collection name" });
      await user.clear(name);
      await user.type(name, "Duplicate{Enter}");

      await waitFor(() => expect(app.requestsWithMethod("PATCH")).toHaveLength(1));
      await waitFor(() => expect(name).not.toHaveAttribute("readonly"));
      expect(name).toHaveValue("Duplicate");
      expect(name).toHaveFocus();
      expect(screen.queryByRole("dialog")).toBeNull();
    });

    it.each(["view", "edit"] as const)("hides collection rename from %s members", async (role) => {
      const user = userEvent.setup();
      renderVault({
        at: "/?c=parts",
        collections: [aCollectionNode({ effective_role: role })],
        auth: memberSession(),
      });
      await user.dblClick(
        await screen.findByRole("heading", { name: "Parts", level: 1 }, { timeout: 3000 }),
      );

      expect(screen.queryByRole("button", { name: "Rename Parts" })).toBeNull();
      expect(screen.queryByRole("dialog")).toBeNull();
    });

    it("offers no rename for the library root", async () => {
      const user = userEvent.setup();
      renderVault();
      await user.dblClick(await pageHeading("Library"));

      expect(screen.queryByRole("button", { name: "Rename Library" })).toBeNull();
      expect(screen.queryByRole("dialog")).toBeNull();
    });
  });

  describe("acting on several folders at once", () => {
    /** Turn on select mode and tick the folder card. */
    async function selectFolder(user: ReturnType<typeof userEvent.setup>, name = "Parts") {
      await screen.findAllByText(name);
      await waitForLibraryActions();
      await user.keyboard("s");
      await user.click(await screen.findByLabelText(`Select folder ${name}`));
    }

    it("renames the folders the user picked", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderVault({
        collections: [aCollection()],
        routes: {
          "PATCH /api/v1/collections/1": json(aCollection({ name: "Spares", edit_version: 2 })),
        },
      });
      await selectFolder(user);
      await user.click(await screen.findByRole("button", { name: /Rename/ }));
      const dialog = await screen.findByRole("dialog");
      await user.clear(within(dialog).getByRole("textbox"));
      await user.type(within(dialog).getByRole("textbox"), "Spares");

      await user.click(within(dialog).getByRole("button", { name: /Rename/ }));

      await waitFor(() =>
        expect(JSON.parse(requestsWithMethod("PATCH").at(-1)?.body ?? "{}")).toMatchObject({
          name: "Spares",
        }),
      );
      expect(await screen.findByText("Renamed 1 folder")).toBeInTheDocument();
    });

    it("sends only the folder names the user changed", async () => {
      vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(1440);
      const user = userEvent.setup();
      const { requestsWithMethod } = renderVault({
        collections: [aCollection(), aCollection({ id: 2, name: "Tools", path: "tools" })],
        routes: {
          "PATCH /api/v1/collections/1": json(aCollection({ edit_version: 2 })),
          "PATCH /api/v1/collections/2": json(
            aCollection({ id: 2, name: "Jigs", path: "jigs", edit_version: 2 }),
          ),
        },
      });
      await selectFolder(user);
      await user.click(await screen.findByLabelText("Select folder Tools"));
      await user.click(await screen.findByRole("button", { name: /Rename/ }));
      const dialog = await screen.findByRole("dialog");
      const name = within(dialog).getByDisplayValue("Tools");
      await user.clear(name);
      await user.type(name, "Jigs");

      await user.click(within(dialog).getByRole("button", { name: /Rename/ }));

      expect(await screen.findByText("Renamed 1 folder")).toBeInTheDocument();
      expect(requestsWithMethod("PATCH").map(({ url }) => url)).toEqual([
        expect.stringContaining("/collections/2"),
      ]);
      await waitFor(() => expect(screen.queryByText(/ selected$/)).toBeNull());
    });

    it("offers no tagging when a folder is in the selection", async () => {
      // Tags belong to models; a folder has none, so the action would apply to
      // part of the selection and silently skip the rest.
      const user = userEvent.setup();
      renderVault({
        collections: [aCollection()],
        models: [aModelListItem({ id: 1, name: "Benchy" })],
      });
      await selectFolder(user);

      expect(screen.queryByRole("button", { name: /^Tag$/ })).toBeNull();
    });

    it("deletes a folder with everything inside it", async () => {
      // A folder is deleted with its contents; deleting only the row would leave
      // orphaned models with no way back to them.
      const user = userEvent.setup();
      const { requests } = renderVault({
        collections: [aCollection()],
        routes: { "DELETE /api/v1/collections/1": json(null, 204) },
      });
      await selectFolder(user);
      await user.click(await screen.findByRole("button", { name: /^Delete$/ }));

      await user.click(
        within(await screen.findByRole("dialog")).getByRole("button", {
          name: /Delete/,
        }),
      );

      await waitFor(() =>
        expect(
          requests().some(
            (call) => call.method === "DELETE" && call.url.includes("recursive=true"),
          ),
        ).toBe(true),
      );
    });

    it("moves a folder under the destination the user chose", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderVault({
        collections: [aCollection(), aCollection({ id: 2, name: "Spares", path: "spares" })],
        routes: { "PATCH /api/v1/collections/1": json(aCollection({ parent_id: 2 })) },
      });
      await selectFolder(user);
      await user.click(await screen.findByRole("button", { name: /Move/ }));
      const dialog = await screen.findByRole("dialog");

      await user.click(await within(dialog).findByRole("option", { name: /Spares/ }));
      await user.click(within(dialog).getByRole("button", { name: /^Move/ }));

      await waitFor(() =>
        expect(JSON.parse(requestsWithMethod("PATCH").at(-1)?.body ?? "{}")).toMatchObject({
          parent_id: 2,
        }),
      );
    });

    it("says why a folder could not move to the chosen destination", async () => {
      const user = userEvent.setup();
      renderVault({
        collections: [aCollection(), aCollection({ id: 2, name: "Spares", path: "spares" })],
        routes: {
          "PATCH /api/v1/collections/1": json({ detail: "collection_name_in_trash" }, 409),
        },
      });
      await selectFolder(user);
      await user.click(await screen.findByRole("button", { name: /Move/ }));
      const dialog = await screen.findByRole("dialog");
      await user.click(await within(dialog).findByRole("option", { name: /Spares/ }));

      await user.click(within(dialog).getByRole("button", { name: /^Move/ }));

      expect(await screen.findByText("1 skipped")).toBeInTheDocument();
      expect(
        screen.getByText(/^Folder Parts: A collection in the Trash still holds that name/),
      ).toBeInTheDocument();
    });

    it("says why a folder kept its old name", async () => {
      const user = userEvent.setup();
      renderVault({
        collections: [aCollection()],
        routes: {
          "PATCH /api/v1/collections/1": json({ detail: "collection_already_exists" }, 409),
        },
      });
      await selectFolder(user);
      await user.click(await screen.findByRole("button", { name: /Rename/ }));
      const dialog = await screen.findByRole("dialog");
      await user.clear(within(dialog).getByRole("textbox"));
      await user.type(within(dialog).getByRole("textbox"), "Spares");

      await user.click(within(dialog).getByRole("button", { name: /Rename/ }));

      expect(await screen.findByText("1 skipped")).toBeInTheDocument();
      expect(
        screen.getByText(/^Folder Parts: A collection with that name is already in this folder/),
      ).toBeInTheDocument();
    });

    it("reports the folders it could not act on", async () => {
      // A batch that half-succeeded and says "Renamed 1" hides the other one.
      const user = userEvent.setup();
      renderVault({
        collections: [aCollection()],
        routes: { "PATCH /api/v1/collections/1": json({ detail: "conflict" }, 409) },
      });
      await selectFolder(user);
      await user.click(await screen.findByRole("button", { name: /Rename/ }));
      const dialog = await screen.findByRole("dialog");
      await user.clear(within(dialog).getByRole("textbox"));
      await user.type(within(dialog).getByRole("textbox"), "Spares");

      await user.click(within(dialog).getByRole("button", { name: /Rename/ }));

      expect(await screen.findByText("1 skipped")).toBeInTheDocument();
    });
  });

  describe("batch outcomes", () => {
    async function selectOneModel(user: ReturnType<typeof userEvent.setup>) {
      await within(screen.getByRole("main")).findByText("Benchy");
      await waitForLibraryActions();
      await user.click(screen.getByRole("checkbox", { name: "Select Benchy" }));
    }

    it("tags the selection in one request", async () => {
      const user = userEvent.setup();
      const { requests } = renderVault({
        models: [aModelListItem({ id: 1, name: "Benchy" })],
        tags: [aTag()],
        routes: {
          "POST /api/v1/models/batch/tags": json({
            succeeded_ids: [1],
            succeeded_versions: { 1: anEditingBase({ edit_version: 9 }) },
            succeeded_count: 1,
            failed_count: 0,
            failed: [],
          }),
        },
      });
      await selectOneModel(user);

      await user.click(await screen.findByRole("button", { name: "Tag" }));
      const dialog = await screen.findByRole("dialog");
      await user.type(within(dialog).getAllByRole("combobox")[0], "functional{Enter}");
      await user.click(within(dialog).getByRole("button", { name: /Apply/ }));

      await waitFor(() =>
        expect(requests().some((call) => call.url.includes("/batch/tags"))).toBe(true),
      );
    });

    it("reports what a partial batch skipped", async () => {
      // A batch that half-succeeded must say so; reporting only the successes
      // leaves the user believing models moved that did not.
      const user = userEvent.setup();
      renderVault({
        models: [aModelListItem({ id: 1, name: "Benchy" })],
        routes: {
          "POST /api/v1/models/batch/delete": json({
            succeeded_ids: [],
            succeeded_count: 0,
            failed_count: 1,
            failed: [{ model_id: 1, reason: "forbidden" }],
          }),
        },
      });
      await selectOneModel(user);

      await user.click(await screen.findByRole("button", { name: "Delete" }));
      const dialog = await screen.findByRole("dialog");
      await user.click(within(dialog).getByRole("button", { name: /Delete|Move to trash/ }));

      expect(await screen.findByText(/1 skipped/)).toBeInTheDocument();
    });

    it("surfaces a batch that failed outright", async () => {
      const user = userEvent.setup();
      renderVault({
        models: [aModelListItem({ id: 1, name: "Benchy" })],
        routes: {
          "POST /api/v1/models/batch/delete": json({ detail: "forbidden" }, 403),
        },
      });
      await selectOneModel(user);

      await user.click(await screen.findByRole("button", { name: "Delete" }));
      const dialog = await screen.findByRole("dialog");
      await user.click(within(dialog).getByRole("button", { name: /Delete|Move to trash/ }));

      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    });
  });

  describe("dragging files onto the vault", () => {
    /**
     * The slice of `DataTransfer` the drop handlers read. jsdom cannot construct
     * a real one, and the handlers only ever touch these four members — a fuller
     * stand-in would assert nothing more.
     */
    interface DroppedPayload {
      types: string[];
      files: File[];
      items: DataTransferItem[];
      dropEffect: string;
    }

    function dataTransfer(files: File[]): DroppedPayload {
      return { types: ["Files"], files, items: [], dropEffect: "none" };
    }

    it("opens the upload dialog for a dropped mesh", async () => {
      renderVault({ models: [aModelListItem({ name: "Benchy" })] });
      const main = await within(screen.getByRole("main")).findByText("Benchy");

      fireEvent.drop(main, { dataTransfer: dataTransfer([new File(["x"], "cube.stl")]) });

      expect(await screen.findByRole("dialog")).toBeInTheDocument();
    });

    it("ignores a drop that carries nothing importable", async () => {
      renderVault({ models: [aModelListItem({ name: "Benchy" })] });
      const main = await within(screen.getByRole("main")).findByText("Benchy");

      fireEvent.drop(main, { dataTransfer: dataTransfer([new File(["x"], "notes.txt")]) });

      expect(screen.queryByRole("dialog")).toBeNull();
    });

    it("opens the upload dialog for a dropped archive", async () => {
      renderVault({ models: [aModelListItem({ name: "Benchy" })] });
      const main = await within(screen.getByRole("main")).findByText("Benchy");

      fireEvent.drop(main, { dataTransfer: dataTransfer([new File(["x"], "pack.zip")]) });

      expect(await screen.findByRole("dialog")).toBeInTheDocument();
    });

    it("opens the upload dialog for several dropped meshes", async () => {
      renderVault({ models: [aModelListItem({ name: "Benchy" })] });
      const main = await within(screen.getByRole("main")).findByText("Benchy");

      fireEvent.drop(main, {
        dataTransfer: dataTransfer([new File(["a"], "a.stl"), new File(["b"], "b.stl")]),
      });

      expect(await screen.findByRole("dialog")).toBeInTheDocument();
    });

    it("opens the upload dialog for a dropped G-code file", async () => {
      renderVault({ models: [aModelListItem({ name: "Benchy" })] });
      const main = await within(screen.getByRole("main")).findByText("Benchy");

      fireEvent.drop(main, { dataTransfer: dataTransfer([new File(["x"], "part.gcode")]) });

      expect(await screen.findByRole("dialog")).toBeInTheDocument();
    });

    it("opens the upload dialog for a dropped BGCODE file", async () => {
      renderVault({ models: [aModelListItem({ name: "Benchy" })] });
      const main = await within(screen.getByRole("main")).findByText("Benchy");

      fireEvent.drop(main, { dataTransfer: dataTransfer([new File(["GCDE"], "part.bgcode")]) });

      expect(await screen.findByRole("dialog")).toBeInTheDocument();
    });

    it("ignores a model being dragged between folders", async () => {
      // An internal model drag carries its own MIME type and is handled by the
      // folder drop targets; treating it as a file upload would open the dialog
      // on top of the move the user is doing.
      renderVault({ models: [aModelListItem({ name: "Benchy" })] });
      const main = await within(screen.getByRole("main")).findByText("Benchy");

      const modelDrag: DroppedPayload = {
        types: ["application/x-printstash-model"],
        files: [],
        items: [],
        dropEffect: "move",
      };

      fireEvent.drop(main, { dataTransfer: modelDrag });

      expect(screen.queryByRole("dialog")).toBeNull();
    });
  });

  describe("saved views of a collection", () => {
    const parts = aCollection();
    const ofParts = {
      ...EMPTY_VIEW_FILTERS,
      collection: "parts",
      collection_id: parts.id,
      section: "documents" as const,
      scope: "here" as const,
      q: "ajuste",
    };

    async function openViews(view: SavedViewRead, routes: RenderAppOptions["routes"] = {}) {
      const app = renderVault({
        historyProbe: true,
        models: [aModelListItem({ name: "Benchy" })],
        collections: [parts],
        routes: { "GET /api/v1/saved-views": json([view]), ...routes },
      });
      await within(screen.getByRole("main")).findByText("Benchy");
      await waitForLibraryActions();
      await userEvent.click(screen.getByRole("button", { name: /Saved views/ }));
      return app;
    }

    it("opens the documents of its collection with their scope", async () => {
      await openViews(aSavedView({ filters: ofParts, destination: "collection" }));

      await userEvent.click(await screen.findByRole("button", { name: /^PETG only/ }));

      await waitFor(() => expect(vaultParams().get("v")).toBe("docs"));
      const at = vaultParams();
      expect(at.get("cid")).toBe(String(parts.id));
      expect(at.get("scope")).toBe("here");
      expect(at.get("q")).toBe("ajuste");
    });

    it("duplicates the section with everything else it holds", async () => {
      const app = await openViews(aSavedView({ filters: ofParts, destination: "collection" }), {
        "POST /api/v1/saved-views": json(aSavedView({ id: 2 }), 201),
      });

      await userEvent.click(await screen.findByRole("button", { name: "Duplicate PETG only" }));

      const copies = () =>
        app.requestsWithMethod("POST").filter(({ url }) => url === "/api/v1/saved-views");
      await waitFor(() => expect(copies()).toHaveLength(1));
      expect(JSON.parse(String(copies()[0].body))).toMatchObject({
        name: "PETG only copy",
        filters: {
          section: "documents",
          scope: "here",
          collection_id: parts.id,
          q: "ajuste",
        },
      });
    });

    it("asks which collection an unconfirmed view means before it opens", async () => {
      const unconfirmed = aSavedView({
        filters: { ...ofParts, collection: "alfa", collection_id: null },
        destination: "unconfirmed",
      });
      const app = await openViews(unconfirmed, {
        "PATCH /api/v1/saved-views/1": json(
          aSavedView({ filters: ofParts, destination: "collection" }),
        ),
      });

      await userEvent.click(await screen.findByRole("button", { name: /^PETG only/ }));
      const dialog = await screen.findByRole("dialog", { name: "Choose where this view looks" });
      expect(vaultParams().get("c")).toBeNull();
      await userEvent.click(await within(dialog).findByRole("option", { name: /^parts/i }));

      await waitFor(() => expect(vaultParams().get("cid")).toBe(String(parts.id)));
      expect(JSON.parse(String(app.requestsWithMethod("PATCH")[0].body)).filters).toMatchObject({
        collection_id: parts.id,
        section: "documents",
      });
    });

    it("does not say which collection an unavailable view had", async () => {
      await openViews(
        aSavedView({
          filters: { ...ofParts, collection: null, collection_id: null },
          destination: "unavailable",
        }),
      );

      await userEvent.click(await screen.findByRole("button", { name: "PETG only" }));

      expect(
        await screen.findByRole("dialog", { name: "Choose where this view looks" }),
      ).toHaveTextContent("The collection of “PETG only” is not available.");
    });
  });

  describe("saved views", () => {
    it("retires the rename draft after a denied list refresh", async () => {
      const user = userEvent.setup();
      const app = renderVault({
        models: [aModelListItem({ name: "Benchy" })],
        routes: { "GET /api/v1/saved-views": json([aSavedView()]) },
      });
      await within(screen.getByRole("main")).findByText("Benchy");
      await waitForLibraryActions();
      await user.click(screen.getByRole("button", { name: /Saved views/ }));
      await user.click(await screen.findByRole("button", { name: "Rename PETG only" }));
      expect(screen.getByDisplayValue("PETG only")).toBeVisible();
      app.route({ "GET /api/v1/saved-views": json({ detail: "not_authenticated" }, 401) });

      await act(async () => {
        await app.client.invalidateQueries({ queryKey: ["saved-views"] });
      });

      expect(screen.queryByDisplayValue("PETG only")).toBeNull();
      expect(screen.queryByRole("button", { name: "PETG only" })).toBeNull();
      expect(
        app.requestsWithMethod("GET").filter((request) => request.url === "/api/v1/saved-views"),
      ).toHaveLength(2);
    });

    it("focuses the saved-view name when creating a view", async () => {
      const user = userEvent.setup();
      renderVault({ models: [aModelListItem({ name: "Benchy" })] });
      await within(screen.getByRole("main")).findByText("Benchy");
      await waitForLibraryActions();
      await user.click(screen.getByRole("button", { name: /Saved views/ }));
      await user.click(await screen.findByRole("button", { name: /Save current view/ }));
      const input = screen.getByRole("textbox", { name: "View name" });
      expect(input).toHaveFocus();
      await user.keyboard("Keyboard view");
      expect(input).toHaveValue("Keyboard view");
      await user.keyboard("{Escape}");
      await waitFor(() =>
        expect(screen.queryByRole("dialog", { name: "Save current view" })).toBeNull(),
      );
    });

    it("immediately retires the private create draft with its session", async () => {
      const user = userEvent.setup();
      renderVault({ models: [aModelListItem({ name: "Benchy" })] });
      await within(screen.getByRole("main")).findByText("Benchy");
      await waitForLibraryActions();
      await user.click(screen.getByRole("button", { name: /Saved views/ }));
      await user.click(await screen.findByRole("button", { name: /Save current view/ }));
      const dialog = await screen.findByRole("dialog");
      await user.type(within(dialog).getByRole("textbox"), "Private draft");

      act(() => clearLogin());

      expect(screen.queryByDisplayValue("Private draft")).toBeNull();
    });

    it("recovers the list after retry", async () => {
      const user = userEvent.setup();
      const app = renderVault({
        models: [aModelListItem({ name: "Benchy" })],
        routes: { "GET /api/v1/saved-views": json({ detail: "temporary_failure" }, 503) },
      });
      await within(screen.getByRole("main")).findByText("Benchy");
      await waitForLibraryActions();
      await user.click(screen.getByRole("button", { name: /Saved views/ }));
      await screen.findByText("Could not load saved views");
      expect(screen.queryByText("No saved views yet")).toBeNull();
      app.route({ "GET /api/v1/saved-views": json([aSavedView()]) });

      await user.click(screen.getByRole("button", { name: "Retry saved views" }));

      expect(await screen.findByRole("button", { name: "PETG only" })).toBeVisible();
    });

    it("preserves a newer create name after acknowledgement", async () => {
      const pending = Promise.withResolvers<Response>();
      const user = userEvent.setup();
      const app = renderVault({
        models: [aModelListItem({ name: "Benchy" })],
        routes: { "POST /api/v1/saved-views": () => pending.promise },
      });
      await within(screen.getByRole("main")).findByText("Benchy");
      await waitForLibraryActions();
      await user.click(screen.getByRole("button", { name: /Saved views/ }));
      await user.click(await screen.findByRole("button", { name: /Save current view/ }));
      const dialog = await screen.findByRole("dialog");
      await user.type(within(dialog).getByRole("textbox"), "First name");
      await user.click(within(dialog).getByRole("button", { name: "Save view" }));
      await waitFor(() =>
        expect(
          app.requestsWithMethod("POST").filter((request) => request.url === "/api/v1/saved-views"),
        ).toHaveLength(1),
      );
      await user.clear(within(dialog).getByRole("textbox"));
      await user.type(within(dialog).getByRole("textbox"), "Next draft");

      await act(async () => pending.resolve(json(aSavedView({ name: "First name" }))));

      expect(screen.getByRole("dialog", { name: "Save current view" })).toBeVisible();
      expect(within(dialog).getByRole("textbox")).toHaveValue("Next draft");
    });

    it("saves the library mode", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderVault({
        at: "/?type=multipart",
        multipartModels: [aMultipartSet()],
        routes: { "POST /api/v1/saved-views": json(aSavedView()) },
      });
      await screen.findByRole("link", { name: /Dragon figure/ });
      await waitForLibraryActions();
      await user.click(screen.getByRole("button", { name: /Saved views/ }));
      await user.click(await screen.findByRole("button", { name: /Save current view/ }));
      const dialog = await screen.findByRole("dialog");
      await user.type(within(dialog).getByRole("textbox"), "Sets");

      await user.click(within(dialog).getByRole("button", { name: "Save view" }));

      await waitFor(() =>
        expect(JSON.parse(requestsWithMethod("POST").at(-1)?.body ?? "{}")).toMatchObject({
          filters: { library_view: "multipart" },
        }),
      );
    });

    it("restores the saved library mode", async () => {
      const user = userEvent.setup();
      renderVault({
        at: "/?type=all",
        models: [aModelListItem({ name: "Benchy" })],
        multipartModels: [aMultipartSet()],
        routes: {
          "GET /api/v1/saved-views": json([
            aSavedView({ filters: { ...EMPTY_VIEW_FILTERS, library_view: "multipart" } }),
          ]),
        },
      });
      await within(screen.getByRole("main")).findByText("Benchy");
      await waitForLibraryActions();
      await user.click(screen.getByRole("button", { name: /Saved views/ }));

      await user.click(await screen.findByRole("button", { name: "PETG only" }));

      expect(screen.getAllByRole("button", { name: "Multipart sets only" })[0]).toHaveAttribute(
        "aria-pressed",
        "true",
      );
    });

    it("saves the current filters under a name", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderVault({
        at: "/?tag=functional",
        models: [aModelListItem({ name: "Benchy" })],
        routes: { "POST /api/v1/saved-views": json(aSavedView({ name: "PETG" })) },
      });
      await within(screen.getByRole("main")).findByText("Benchy");

      await waitForLibraryActions();
      await user.click(screen.getByRole("button", { name: /Saved views/ }));
      await user.click(await screen.findByRole("button", { name: /Save current view/ }));
      const dialog = await screen.findByRole("dialog");
      await user.type(within(dialog).getByRole("textbox"), "PETG");
      await user.click(within(dialog).getByRole("button", { name: "Save view" }));

      await waitFor(() =>
        expect(requestsWithMethod("POST").some((call) => call.url.includes("saved-views"))).toBe(
          true,
        ),
      );
    });

    it("saves the filters that are actually on screen", async () => {
      // A view that stores something other than what the user was looking at is
      // worse than no view: it silently reproduces the wrong search later.
      const user = userEvent.setup();
      const { requestsWithMethod } = renderVault({
        at: "/?tag=functional&favorites=true",
        models: [aModelListItem({ name: "Benchy" })],
        tags: [aTag()],
        routes: { "POST /api/v1/saved-views": json(aSavedView()) },
      });
      await within(screen.getByRole("main")).findByText("Benchy");
      await user.click(screen.getByRole("button", { name: /Saved views/ }));
      await user.click(await screen.findByRole("button", { name: /Save current view/ }));
      const dialog = await screen.findByRole("dialog");
      await user.type(within(dialog).getByRole("textbox"), "PETG");

      await user.click(within(dialog).getByRole("button", { name: "Save view" }));

      await waitFor(() =>
        expect(JSON.parse(requestsWithMethod("POST").at(-1)?.body ?? "{}")).toMatchObject({
          name: "PETG",
          filters: { tag: ["functional"], favorites: true },
        }),
      );
    });

    it("will not save a view with no name", async () => {
      const user = userEvent.setup();
      renderVault({ models: [aModelListItem({ name: "Benchy" })] });
      await within(screen.getByRole("main")).findByText("Benchy");

      await waitForLibraryActions();
      await user.click(screen.getByRole("button", { name: /Saved views/ }));
      await user.click(await screen.findByRole("button", { name: /Save current view/ }));

      expect(
        within(await screen.findByRole("dialog")).getByRole("button", { name: "Save view" }),
      ).toBeDisabled();
    });

    it("lists the views already saved", async () => {
      const user = userEvent.setup();
      renderVault({
        models: [aModelListItem({ name: "Benchy" })],
        routes: { "GET /api/v1/saved-views": json([aSavedView({ name: "Ready to print" })]) },
      });
      await within(screen.getByRole("main")).findByText("Benchy");

      await waitForLibraryActions();
      await user.click(screen.getByRole("button", { name: /Saved views/ }));

      expect(await screen.findByRole("button", { name: /Rename Ready to print/ })).toBeVisible();
    });

    it("says so when no view has been saved", async () => {
      const user = userEvent.setup();
      renderVault({ models: [aModelListItem({ name: "Benchy" })] });
      await within(screen.getByRole("main")).findByText("Benchy");

      await waitForLibraryActions();
      await user.click(screen.getByRole("button", { name: /Saved views/ }));

      expect(await screen.findByText("No saved views yet")).toBeInTheDocument();
    });

    it("puts the view's filters into the URL when it is chosen", async () => {
      // The URL is the filter state, so a view that only updates React would be
      // lost on reload and unshareable.
      const user = userEvent.setup();
      const { requests } = renderVault({
        models: [aModelListItem({ name: "Benchy" })],
        tags: [aTag()],
        routes: {
          "GET /api/v1/saved-views": json([
            aSavedView({ filters: { ...EMPTY_VIEW_FILTERS, tag: ["functional"] } }),
          ]),
        },
      });
      await within(screen.getByRole("main")).findByText("Benchy");
      await waitForLibraryActions();
      await user.click(screen.getByRole("button", { name: /Saved views/ }));

      await user.click(await screen.findByRole("button", { name: "PETG only" }));

      await waitFor(() => expect(lastModelsQuery(requests).getAll("tag")).toEqual(["functional"]));
    });

    it("updates a view to the filters now on screen", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderVault({
        at: "/?favorites=true",
        models: [aModelListItem({ name: "Benchy" })],
        routes: {
          "GET /api/v1/saved-views": json([aSavedView()]),
          "PATCH /api/v1/saved-views/1": json(aSavedView()),
        },
      });
      await within(screen.getByRole("main")).findByText("Benchy");
      await user.click(screen.getByRole("button", { name: /Saved views/ }));
      await user.click(await screen.findByTitle("Update with current filters"));

      await waitFor(() =>
        expect(JSON.parse(requestsWithMethod("PATCH").at(-1)?.body ?? "{}")).toMatchObject({
          filters: { favorites: true },
        }),
      );
    });

    it("renames a view", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderVault({
        models: [aModelListItem({ name: "Benchy" })],
        routes: {
          "GET /api/v1/saved-views": json([aSavedView()]),
          "PATCH /api/v1/saved-views/1": json(aSavedView({ name: "PLA only" })),
        },
      });
      await within(screen.getByRole("main")).findByText("Benchy");
      await waitForLibraryActions();
      await user.click(screen.getByRole("button", { name: /Saved views/ }));
      await user.click(await screen.findByRole("button", { name: "Rename PETG only" }));
      const dialog = await screen.findByRole("dialog");
      await user.clear(within(dialog).getByRole("textbox"));
      await user.type(within(dialog).getByRole("textbox"), "PLA only");

      await user.click(within(dialog).getByRole("button", { name: /Save|Rename/ }));

      await waitFor(() =>
        expect(JSON.parse(requestsWithMethod("PATCH").at(-1)?.body ?? "{}")).toMatchObject({
          name: "PLA only",
        }),
      );
      expect(await screen.findByText("Saved view renamed")).toBeInTheDocument();
    });

    it("duplicates a view under a name nobody is using", async () => {
      // Two views with the same name are indistinguishable in the picker, which
      // is the only place they are ever chosen from.
      const user = userEvent.setup();
      const { requestsWithMethod } = renderVault({
        models: [aModelListItem({ name: "Benchy" })],
        routes: {
          "GET /api/v1/saved-views": json([
            aSavedView(),
            aSavedView({ id: 2, name: "PETG only copy" }),
          ]),
          "POST /api/v1/saved-views": json(aSavedView({ id: 3 })),
        },
      });
      await within(screen.getByRole("main")).findByText("Benchy");
      await waitForLibraryActions();
      await user.click(screen.getByRole("button", { name: /Saved views/ }));

      await user.click(await screen.findByRole("button", { name: "Duplicate PETG only" }));

      await waitFor(() =>
        expect(JSON.parse(requestsWithMethod("POST").at(-1)?.body ?? "{}")).toMatchObject({
          name: "PETG only copy 2",
        }),
      );
    });

    it("asks before deleting a view", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderVault({
        models: [aModelListItem({ name: "Benchy" })],
        routes: { "GET /api/v1/saved-views": json([aSavedView()]) },
      });
      await within(screen.getByRole("main")).findByText("Benchy");
      await waitForLibraryActions();
      await user.click(screen.getByRole("button", { name: /Saved views/ }));

      await user.click(await screen.findByRole("button", { name: "Delete PETG only" }));

      expect(requestsWithMethod("DELETE").some((call) => call.url.includes("saved-views"))).toBe(
        false,
      );
    });

    it("deletes the view once confirmed", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderVault({
        models: [aModelListItem({ name: "Benchy" })],
        routes: {
          "GET /api/v1/saved-views": json([aSavedView()]),
          "DELETE /api/v1/saved-views/1": json(null, 204),
        },
      });
      await within(screen.getByRole("main")).findByText("Benchy");
      await waitForLibraryActions();
      await user.click(screen.getByRole("button", { name: /Saved views/ }));
      await user.click(await screen.findByRole("button", { name: "Delete PETG only" }));

      await user.click(await screen.findByRole("button", { name: /^Delete$/ }));

      await waitFor(() =>
        expect(
          requestsWithMethod("DELETE").some((call) => call.url.endsWith("/saved-views/1")),
        ).toBe(true),
      );
    });

    it("offers no saved views to a signed-out visitor", async () => {
      // Views belong to an account, so a session without one simply has none —
      // rather than showing somebody else's.
      renderVault({
        auth: signedOutSession(),
        models: [aModelListItem({ name: "Benchy" })],
        routes: { "GET /api/v1/saved-views": json([aSavedView()]) },
      });

      await within(screen.getByRole("main")).findByText("Benchy");
      expect(screen.queryByRole("button", { name: /Saved views/ })).toBeNull();
    });
  });

  describe("clearing filters", () => {
    it.each([
      { control: "Clear all", at: "/?c=parts&cid=1&v=docs&scope=here&q=mount&tag=functional" },
      { control: "Clear all", at: "/?c=parts&cid=1&q=mount&tag=functional&type=multipart" },
    ])(
      "$control keeps the collection, its scope and the section of $at",
      async ({ control, at }) => {
        renderVault({ at, historyProbe: true, collections: [aCollection()] });
        const before = new URLSearchParams(at.slice(2));

        await userEvent.click(await screen.findByRole("button", { name: control }));

        await waitFor(() => expect(vaultParams().get("tag")).toBeNull());
        const after = vaultParams();
        expect(after.get("q")).toBeNull();
        expect(after.get("type")).not.toBe("multipart");
        for (const key of ["c", "cid", "v", "scope"]) expect(after.get(key)).toBe(before.get(key));
      },
    );

    it("shows that only multipart sets are listed until its chip is removed", async () => {
      renderVault({
        at: "/?type=multipart",
        historyProbe: true,
        multipartModels: [aMultipartSet()],
      });

      await userEvent.click(await screen.findByTitle("Remove Multipart sets only"));

      await waitFor(() => expect(vaultParams().get("type")).toBe("all"));
      expect(screen.queryByTitle("Remove Multipart sets only")).toBeNull();
    });

    it("clears all filters while retaining sort", async () => {
      localStorage.setItem("ps-vault-sort", "name-asc");
      const { requests } = renderVault({
        at: "/?file_type=stl&tag=functional&favorites=true&sort=name-asc",
        models: [aModelListItem({ name: "Benchy" })],
      });
      await within(screen.getByRole("main")).findByText("Benchy");
      await userEvent.setup().click(screen.getAllByRole("button", { name: /Clear all/ })[0]);
      await waitFor(() => {
        const query = lastModelsQuery(requests);
        expect(query.get("file_type")).toBeNull();
        expect(query.get("tag")).toBeNull();
        expect(query.get("favorites")).toBeNull();
        expect(query.get("sort")).toBe("name-asc");
      });
    });
    it("keeps active tag chips available when controls are collapsed", async () => {
      renderVault({ at: "/?tag=functional", tags: [aTag()] });
      await screen.findByTitle("Remove Tag: functional");
      await userEvent.setup().click(screen.getAllByRole("button", { name: "Filters" }).at(-1)!);
      expect(screen.getByTitle("Remove Tag: functional")).toBeVisible();
      expect(screen.getAllByRole("button", { name: /Clear all/ })[0]).toBeVisible();
    });
    it("drops every active filter in one action", async () => {
      // Undoing them one at a time is the difference between "start over" and a
      // chore, and a filter left behind quietly narrows every later search.
      const user = userEvent.setup();
      const { requests } = renderVault({
        at: "/?tag=functional&favorites=true&q=bracket",
        models: [aModelListItem({ name: "Benchy" })],
      });
      await within(screen.getByRole("main")).findByText("Benchy");

      await user.click(await screen.findByRole("button", { name: /Clear all/ }));

      await waitFor(() => {
        const query = lastModelsQuery(requests);
        expect(query.getAll("tag")).toEqual([]);
        expect(query.get("favorites")).toBeNull();
      });
    });
  });

  describe("the documents tab", () => {
    it("offers a way to write a new document", async () => {
      renderVault({ at: "/?v=docs" });

      expect(await screen.findByRole("button", { name: /New document/ })).toBeInTheDocument();
    });

    it("offers a way to upload one", async () => {
      renderVault({ at: "/?v=docs" });

      expect(await screen.findByRole("button", { name: "Upload file" })).toBeInTheDocument();
    });

    it("remembers the tab for the next visit", async () => {
      const user = userEvent.setup();
      renderVault({
        auth: adminSession({ verified: true }),
        models: [aModelListItem({ name: "Benchy" })],
      });
      await within(screen.getByRole("main")).findByText("Benchy");

      await user.click(screen.getAllByRole("button", { name: "More" }).at(-1)!);
      await user.click(screen.getByRole("menuitem", { name: "Documents" }));

      expect(window.localStorage.getItem("printstash.last.view.1")).toBe("docs");
    });
  });

  describe("pagination", () => {
    it("retries a failed continuation without discarding read pages", async () => {
      const nextPage = observePagination();
      const user = userEvent.setup();
      const first = aModelListItem({ id: 1, name: "Already read" });
      const later = aModelListItem({ id: 2, name: "Next page" });
      let rateLimited = true;
      renderVault({
        models: [first],
        routes: {
          "GET /api/v1/models/browse": (url) => {
            const continuation = new URL(url, "http://test").searchParams.has("cursor");
            if (continuation && rateLimited) return json({ detail: "rate_limited" }, 429);
            return json({
              items: [{ kind: "model", model: continuation ? later : first }],
              total: 2,
              next_cursor: continuation ? null : "next",
              browse_revision: "r1",
              authorization_revision: "a1",
              geometry_revision: null,
            });
          },
        },
      });
      expect(await screen.findByText("Already read")).toBeVisible();
      await nextPage();
      expect(await screen.findByText("[429] rate_limited")).toBeVisible();
      expect(screen.getByText("Already read")).toBeVisible();
      expect(screen.queryByText("Next page")).not.toBeInTheDocument();
      rateLimited = false;
      await user.click(screen.getByRole("button", { name: "Retry" }));
      expect(await screen.findByText("Next page")).toBeVisible();
      expect(screen.getByText("Already read")).toBeVisible();
      expect(screen.queryByText("[429] rate_limited")).not.toBeInTheDocument();
    });

    it("keeps a wide folder level to one page until more is requested", async () => {
      vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(1440);
      const nextPage = observePagination();
      const first = aCollectionNode();
      const second = aCollectionNode({
        id: 2,
        name: "Tools",
        slug: "tools",
        path: "tools",
        display_path: "Tools",
      });
      const { requests } = renderVault({
        routes: {
          "GET /api/v1/collections/children": (url) =>
            new URL(url, "http://test").searchParams.has("cursor")
              ? json({ items: [second], next_cursor: null })
              : json({ items: [first], next_cursor: "next" }),
        },
      });

      const main = within(screen.getByRole("main"));
      expect(await main.findByText("Parts")).toBeInTheDocument();
      expect(main.queryByText("Tools")).not.toBeInTheDocument();
      expect(
        requests().filter((call) => call.url.startsWith("/api/v1/collections/children")),
      ).toHaveLength(1);

      await nextPage("folders");
      expect(await main.findByText("Tools")).toBeInTheDocument();
      expect(
        requests().filter((call) => call.url.startsWith("/api/v1/collections/children")),
      ).toHaveLength(2);
    });

    it("preserves server order when another mixed page arrives", async () => {
      const nextPage = observePagination();
      renderVault({
        at: "/?type=all&sort=name-asc",
        routes: {
          "GET /api/v1/models/browse": (url) =>
            json({
              items: url.includes("cursor=")
                ? [{ kind: "model", model: aModelListItem({ id: 2, name: "Älpha" }) }]
                : [{ kind: "multipart", multipart: aMultipartSet({ name: "Zeta" }) }],
              total: 2,
              next_cursor: url.includes("cursor=") ? null : "next",
              browse_revision: "r1",
              authorization_revision: "a1",
              geometry_revision: null,
            }),
        },
      });
      const first = await screen.findByRole("link", { name: /Zeta/ });

      await nextPage();

      const second = await screen.findByText("Älpha");
      expect(first.compareDocumentPosition(second) & Node.DOCUMENT_POSITION_FOLLOWING).not.toBe(0);
    });

    it("reaches matching results after an empty browse page", async () => {
      const nextPage = observePagination();
      renderVault({
        at: "/?file_type=stl",
        routes: {
          "GET /api/v1/models/browse": (url) =>
            json({
              items: url.includes("cursor=")
                ? [{ kind: "model", model: aModelListItem({ name: "Match" }) }]
                : [],
              total: 1,
              next_cursor: url.includes("cursor=") ? null : "next",
              browse_revision: "r1",
              authorization_revision: "a1",
              geometry_revision: null,
            }),
        },
      });

      await nextPage();

      expect(await screen.findByText("Match")).toBeVisible();
    });

    it("removes a confirmed favorite from the displayed grid", async () => {
      const pending = Promise.withResolvers<Response>();
      const user = userEvent.setup();
      renderVault({
        at: "/?favorites=true",
        models: [aModelListItem({ name: "Favorite bracket", starred: true })],
        routes: {
          "DELETE /api/v1/models/1/star": () => pending.promise,
        },
      });
      await within(screen.getByRole("main")).findByText("Favorite bracket");

      fireEvent.contextMenu(screen.getByRole("link", { name: /Favorite bracket/ }));
      await user.click(
        await screen.findByRole("menuitem", { name: "Remove Favorite bracket from favorites" }),
      );
      expect(within(screen.getByRole("main")).getByText("Favorite bracket")).toBeVisible();
      pending.resolve(json({ model_id: 1, starred: false }));

      await waitFor(() =>
        expect(
          within(screen.getByRole("main")).queryByText("Favorite bracket"),
        ).not.toBeInTheDocument(),
      );
    });

    it("offers more when the page reports a cursor", async () => {
      renderVault({
        models: [aModelListItem({ name: "Benchy" })],
        routes: {
          "GET /api/v1/models/browse": json({
            items: [{ kind: "model", model: aModelListItem({ name: "Benchy" }) }],
            browse_revision: "r1",
            authorization_revision: "a1",
            geometry_revision: null,
            total: 40,
            next_cursor: "next",
          }),
        },
      });

      await within(screen.getByRole("main")).findByText("Benchy");
      await waitFor(() =>
        expect(document.querySelector('[data-library-pagination="models"]')).toBeInTheDocument(),
      );
    });
  });
  describe("Library refresh projection", () => {
    const changedRevision = json({
      browse_revision: "r2",
      authorization_revision: "a1",
      geometry_revision: "g1",
    });
    function modelPage(name: string) {
      return json({
        items: [{ kind: "model", model: aModelListItem({ name }) }],
        next_cursor: null,
        total: 1,
        browse_revision: "r2",
        authorization_revision: "a1",
        geometry_revision: null,
      });
    }
    function folderPage(name: string, id = 1) {
      return json({
        items: [aCollectionNode({ id, name, path: name.toLowerCase(), model_count: 7 })],
        next_cursor: null,
      });
    }
    function mainHas(name: string) {
      return within(screen.getByRole("main")).queryByText(name);
    }

    // A change applies by itself shortly after it is noticed, so the routes for
    // the new data are put in place as soon as the probe has been read.
    async function changeNoticed(app: { requests(): { url: string }[] }) {
      await waitFor(() =>
        expect(app.requests().some((call) => call.url.includes("/browse/revision"))).toBe(true),
      );
    }
    async function refreshStarted(app: { requests(): { url: string }[] }) {
      await waitFor(() =>
        expect(
          app
            .requests()
            .filter(
              (call) => new URL(call.url, "http://test").pathname === "/api/v1/models/browse",
            ),
        ).toHaveLength(2),
      );
    }

    it.each(["first visit", "new destination"] as const)(
      "recovers a rejected first page automatically (%s)",
      async (visit) => {
        const user = userEvent.setup();
        const rejected = () => json({ detail: "browse_refresh_required" }, 409);
        const moving = visit === "new destination";
        const app = renderVault({
          collections: moving ? [aCollection()] : [],
          at: moving ? "/?c=parts&type=all&sort=date-desc" : "/",
          routes: {
            "GET /api/v1/models/browse": moving ? modelPage("Previous destination") : rejected,
            "GET /api/v1/models/browse/revision": changedRevision,
          },
        });
        if (moving) {
          await within(screen.getByRole("main")).findByText("Previous destination");
          app.route({ "GET /api/v1/models/browse": rejected });
          await user.click(
            within(screen.getByRole("complementary")).getByRole("button", {
              name: "Library",
            }),
          );
        }
        await waitFor(() =>
          expect(
            app
              .requests()
              .filter(
                (call) => new URL(call.url, "http://test").pathname === "/api/v1/models/browse",
              ).length,
          ).toBeGreaterThanOrEqual(moving ? 3 : 2),
        );
        expect(screen.queryByRole("button", { name: "Refresh library" })).toBeNull();
        expect(mainHas("Current first page")).not.toBeInTheDocument();
        app.route({ "GET /api/v1/models/browse": modelPage("Current first page") });

        expect(
          await within(screen.getByRole("main")).findByText("Current first page"),
        ).toBeVisible();
        expect(mainHas("Previous destination")).not.toBeInTheDocument();
        expect(screen.queryByRole("button", { name: "Refresh library" })).toBeNull();
      },
    );

    describe("cards on screen", () => {
      const printed = aModelListItem({ id: 1, name: "Printed bracket", gcode_file_count: 1 });
      const outcome = (state: CardPrintOutcome["state"]) =>
        json({
          items: [aCardRevision({ outcomes: [{ state, printer_name: "Workshop", count: 1 }] })],
        });
      const revision = (browse_revision: string) =>
        json({ browse_revision, authorization_revision: "a1", geometry_revision: "g1" });
      const page = (browse_revision: string) =>
        json({
          items: [{ kind: "model", model: printed }],
          next_cursor: null,
          total: 1,
          browse_revision,
          authorization_revision: "a1",
          geometry_revision: null,
        });

      async function openedTab() {
        let socket: EventSocket | null = null;
        setEventSocketFactory(async () => {
          socket = { onopen: null, onclose: null, onmessage: null, send() {}, close() {} };
          return socket;
        });
        onTestFinished(() => setEventSocketFactory(() => new Promise(() => {})));
        const app = renderVault({
          models: [printed],
          routes: { "GET /api/v1/models/browse/card-revisions": outcome("printing") },
        });
        expect(await screen.findByTitle("In progress 1× on Workshop")).toBeInTheDocument();
        await waitFor(() => expect(socket).not.toBeNull());
        app.route({
          "GET /api/v1/models/browse/revision": revision("r2"),
          "GET /api/v1/models/browse": page("r2"),
          "GET /api/v1/models/browse/card-revisions": outcome("completed"),
        });
        return socket!;
      }

      it("show a print that ended while the live connection was down", async () => {
        const socket = await openedTab();

        act(() => {
          socket.onopen?.();
          socket.onmessage?.({ data: JSON.stringify({ type: "resync" }) });
        });

        expect(
          await screen.findByTitle("OK 1× on Workshop", {}, { timeout: 8000 }),
        ).toBeInTheDocument();
      }, 15_000);

      it("show a print that ended while the browser was offline", async () => {
        await openedTab();

        act(() => onlineManager.setOnline(false));
        act(() => onlineManager.setOnline(true));

        expect(
          await screen.findByTitle("OK 1× on Workshop", {}, { timeout: 8000 }),
        ).toBeInTheDocument();
      }, 15_000);
    });

    it("keeps automatic refresh quiet while its next page is pending", async () => {
      const pending = Promise.withResolvers<Response>();
      const app = renderVault({
        models: [aModelListItem({ name: "Original model" })],
        routes: { "GET /api/v1/models/browse/revision": changedRevision },
      });
      await changeNoticed(app);
      app.route({ "GET /api/v1/models/browse": () => pending.promise });

      await refreshStarted(app);

      expect(mainHas("Original model")).toBeVisible();
      expect(screen.queryByRole("button", { name: "Refresh library" })).not.toBeInTheDocument();
      pending.resolve(modelPage("Current model"));
      expect(await within(screen.getByRole("main")).findByText("Current model")).toBeVisible();
    });

    it.each([
      { label: "a fresh replacement", conflicts: 0 },
      { label: "a conflicting replacement", conflicts: 2 },
    ])(
      "recovers an interrupted import refresh with $label",
      async ({ conflicts }) => {
        const pending = Promise.withResolvers<Response>();
        const app = renderVault({
          routes: { "GET /api/v1/models/browse/revision": changedRevision },
        });
        await changeNoticed(app);
        app.route({ "GET /api/v1/models/browse": () => pending.promise });
        await refreshStarted(app);
        let reads = 0;
        app.route({
          "GET /api/v1/models/browse": () =>
            reads++ < conflicts
              ? json({ detail: "browse_refresh_required" }, 409)
              : modelPage("Imported bracket"),
        });

        await act(async () => {
          await refreshVaultAfterIngest();
          pending.resolve(modelPage("Outdated bracket"));
        });

        expect(
          await within(screen.getByRole("main")).findByText(
            "Imported bracket",
            {},
            { timeout: 6000 },
          ),
        ).toBeVisible();
        expect(mainHas("Outdated bracket")).not.toBeInTheDocument();
        expect(screen.queryByText("This request could not be completed. Try again.")).toBeNull();
        expect(
          screen.queryByText(
            "Your previous reading position could not be restored. Showing the start of this view.",
          ),
        ).toBeNull();
        expect(screen.queryByRole("button", { name: "Refresh library" })).toBeNull();
      },
      10_000,
    );

    it("recovers when archive completion interrupts a folder refresh", async () => {
      const pending = Promise.withResolvers<Response>();
      const app = renderVault({
        models: [aModelListItem({ name: "Original model" })],
        routes: { "GET /api/v1/models/browse/revision": changedRevision },
      });
      await changeNoticed(app);
      app.route({
        "GET /api/v1/models/browse": modelPage("Imported bracket"),
        "GET /api/v1/collections/children": () => pending.promise,
      });
      await waitFor(() =>
        expect(
          app.requests().filter((call) => call.url.includes("/collections/children")),
        ).toHaveLength(2),
      );
      app.route({ "GET /api/v1/collections/children": folderPage("Imported folder") });

      await act(async () => {
        await refreshVaultAfterIngest();
        pending.resolve(folderPage("Outdated folder"));
      });

      expect(
        await within(screen.getByRole("main")).findByText(
          "Imported bracket",
          {},
          { timeout: 6000 },
        ),
      ).toBeVisible();
      expect(mainHas("Imported folder")).toBeVisible();
      expect(mainHas("Outdated folder")).not.toBeInTheDocument();
      expect(screen.queryByText("This request could not be completed. Try again.")).toBeNull();
    }, 10_000);

    it("waits for refreshed folders before replacing models", async () => {
      const pending = Promise.withResolvers<Response>();
      const app = renderVault({
        models: [aModelListItem({ name: "Original model" })],
        collections: [aCollection({ name: "Original folder" })],
        routes: { "GET /api/v1/models/browse/revision": changedRevision },
      });
      await changeNoticed(app);
      app.route({
        "GET /api/v1/models/browse": modelPage("Current model"),
        "GET /api/v1/collections/children": () => pending.promise,
      });
      await waitFor(() =>
        expect(
          app.requests().filter((call) => call.url.includes("/collections/children")),
        ).toHaveLength(2),
      );
      expect(mainHas("Original model")).toBeVisible();
      expect(mainHas("Original folder")).toBeVisible();
      expect(mainHas("Current model")).not.toBeInTheDocument();
      pending.resolve(folderPage("Current folder"));
      expect(await within(screen.getByRole("main")).findByText("Current folder")).toBeVisible();
      expect(mainHas("Current model")).toBeVisible();
      expect(mainHas("Original folder")).not.toBeInTheDocument();
    });

    it("waits for refreshed models before replacing folders", async () => {
      const pending = Promise.withResolvers<Response>();
      const app = renderVault({
        models: [aModelListItem({ name: "Original model" })],
        collections: [aCollection({ name: "Original folder" })],
        routes: { "GET /api/v1/models/browse/revision": changedRevision },
      });
      await changeNoticed(app);
      app.route({
        "GET /api/v1/models/browse": () => pending.promise,
        "GET /api/v1/collections/children": folderPage("Current folder"),
      });
      await waitFor(() =>
        expect(
          app.requests().filter((call) => call.url.includes("/collections/children")),
        ).toHaveLength(2),
      );
      expect(mainHas("Original model")).toBeVisible();
      expect(mainHas("Original folder")).toBeVisible();
      expect(mainHas("Current folder")).not.toBeInTheDocument();
      pending.resolve(modelPage("Current model"));
      expect(await screen.findByText("Current model")).toBeVisible();
      expect(mainHas("Current folder")).toBeVisible();
    });

    it("refreshes the selected folder lookup", async () => {
      const original = [
        aCollection({ id: 1, name: "Original parent", path: "parts" }),
        aCollection({ id: 2, name: "Original child", path: "parts/child", parent_id: 1 }),
      ];
      const app = renderVault({
        at: "/?c=parts/child",
        models: [aModelListItem({ name: "Original model" })],
        collections: original,
        routes: { "GET /api/v1/models/browse/revision": changedRevision },
      });
      await changeNoticed(app);
      app.route({
        ...collectionTreeRoutes([
          aCollection({ ...original[0], name: "Current parent" }),
          aCollection({ ...original[1], name: "Current child", model_count: 9 }),
        ]),
        "GET /api/v1/models/browse": modelPage("Current model"),
      });
      expect(await pageHeading("Current child")).toBeVisible();
      expect(
        within(screen.getByRole("main")).getByRole("button", { name: "Current parent" }),
      ).toBeVisible();
      expect(mainHas("Current model")).toBeVisible();
    });

    it("keeps folder metadata with the displayed snapshot", async () => {
      const pending = Promise.withResolvers<Response>();
      const app = renderVault({
        at: "/?c=parts",
        models: [aModelListItem({ name: "Original model" })],
        collections: [aCollection({ tags: ["original-tag"] })],
        routes: { "GET /api/v1/models/browse/revision": changedRevision },
      });
      await changeNoticed(app);
      app.route({
        ...collectionTreeRoutes([aCollection({ tags: ["current-tag"] })]),
        "GET /api/v1/models/browse": () => pending.promise,
      });
      await waitFor(() =>
        expect(
          app
            .requests()
            .filter(
              (call) => new URL(call.url, "http://test").pathname === "/api/v1/models/browse",
            ),
        ).toHaveLength(2),
      );
      expect(mainHas("original-tag")).toBeVisible();
      expect(mainHas("current-tag")).not.toBeInTheDocument();
      pending.resolve(modelPage("Current model"));
      expect(await within(screen.getByRole("main")).findByText("current-tag")).toBeVisible();
      expect(mainHas("Current model")).toBeVisible();
    });

    it("does not switch to a replacement collection reusing the saved path", async () => {
      const app = renderVault({
        at: "/?c=parts",
        models: [aModelListItem({ name: "Original model" })],
        collections: [aCollection()],
        routes: { "GET /api/v1/models/browse/revision": changedRevision },
      });
      await changeNoticed(app);
      app.route({
        ...collectionTreeRoutes([
          aCollection({ id: 7, name: "Replacement", path: "parts" }),
          aCollection({ id: 8, name: "Replacement child", path: "parts/child", parent_id: 7 }),
        ]),
        "GET /api/v1/models/browse": modelPage("Current model"),
      });
      expect(
        await within(screen.getByRole("main")).findByRole("heading", {
          name: "Collection unavailable",
        }),
      ).toBeVisible();
      expect(mainHas("Original model")).not.toBeInTheDocument();
      expect(mainHas("Current model")).not.toBeInTheDocument();
      expect(mainHas("Replacement child")).not.toBeInTheDocument();
      expect(
        app
          .requests()
          .some(
            (call) =>
              call.url.includes("/collections/children") &&
              new URL(call.url, "http://test").searchParams.get("parent_id") === "7",
          ),
      ).toBe(false);
    });

    it("refreshes active folder search results", async () => {
      const app = renderVault({
        at: "/?q=gear",
        models: [aModelListItem({ name: "Original model" })],
        collections: [aCollection({ name: "Gear original" })],
        routes: { "GET /api/v1/models/browse/revision": changedRevision },
      });
      await changeNoticed(app);
      app.route({
        "GET /api/v1/models/browse": modelPage("Current model"),
        "GET /api/v1/collections/search": folderPage("Gear current"),
      });
      expect(await within(screen.getByRole("main")).findByText("Current model")).toBeVisible();
      // Search keeps the collection strip hidden, but its active query must
      // still refresh with the Models instead of retaining stale folder data.
      await waitFor(() =>
        expect(app.client.getQueryData(queryKeys.collectionSearch("gear", "view"))).toMatchObject({
          pages: [{ items: [{ name: "Gear current" }] }],
        }),
      );
      expect(mainHas("Gear original")).not.toBeInTheDocument();
    });

    it("restarts refreshed folder pagination automatically", async () => {
      vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(1440);
      const nextPage = observePagination();
      const app = renderVault({
        models: [aModelListItem({ name: "Original model" })],
        routes: {
          "GET /api/v1/models/browse/revision": changedRevision,
          "GET /api/v1/collections/children": (url) =>
            json({
              items: [
                aCollectionNode({
                  id: url.includes("cursor=") ? 2 : 1,
                  name: url.includes("cursor=") ? "Second folder" : "First folder",
                  path: url.includes("cursor=") ? "second" : "first",
                }),
              ],
              next_cursor: url.includes("cursor=") ? null : "old-cursor",
            }),
        },
      });
      await nextPage("folders");
      await within(screen.getByRole("main")).findByText("Second folder");
      app.route({
        "GET /api/v1/models/browse": modelPage("Current model"),
        "GET /api/v1/collections/children": folderPage("Fresh first"),
      });
      expect(await within(screen.getByRole("main")).findByText("Fresh first")).toBeVisible();
      expect(screen.queryByRole("button", { name: "Refresh library" })).toBeNull();
      expect(mainHas("Second folder")).not.toBeInTheDocument();
      const childrenReads = app
        .requests()
        .filter((call) => call.url.includes("/collections/children"));
      expect(childrenReads.filter((call) => call.url.includes("cursor="))).toHaveLength(1);
      expect(childrenReads.at(-1)?.url).not.toContain("cursor=");
    });

    it("retries a failed folder refresh", async () => {
      const user = userEvent.setup();
      const app = renderVault({
        models: [aModelListItem({ name: "Original model" })],
        collections: [aCollection({ name: "Original folder" })],
        routes: { "GET /api/v1/models/browse/revision": changedRevision },
      });
      await changeNoticed(app);
      app.route({
        "GET /api/v1/models/browse": modelPage("Current model"),
        "GET /api/v1/collections/children": json({ detail: "folder unavailable" }, 503),
      });
      await screen.findByRole("button", { name: "Retry" }, { timeout: 5000 });
      expect(mainHas("Original model")).toBeVisible();
      expect(mainHas("Original folder")).toBeVisible();
      expect(mainHas("Current model")).not.toBeInTheDocument();
      app.route({ "GET /api/v1/collections/children": folderPage("Current folder") });
      await user.click(screen.getByRole("button", { name: "Retry" }));
      expect(await within(screen.getByRole("main")).findByText("Current folder")).toBeVisible();
      expect(mainHas("Current model")).toBeVisible();
    });

    it("retries a failed lookup refresh", async () => {
      const user = userEvent.setup();
      const app = renderVault({
        at: "/?c=parts",
        models: [aModelListItem({ name: "Original model" })],
        collections: [aCollection()],
        routes: { "GET /api/v1/models/browse/revision": changedRevision },
      });
      await changeNoticed(app);
      app.route({
        "GET /api/v1/models/browse": modelPage("Current model"),
        "GET /api/v1/collections/lookup": json({ detail: "lookup unavailable" }, 503),
      });
      await screen.findByRole("button", { name: "Retry" }, { timeout: 5000 });
      expect(screen.getByRole("heading", { name: "Parts" })).toBeVisible();
      expect(mainHas("Original model")).toBeVisible();
      app.route(collectionTreeRoutes([aCollection({ name: "Current folder" })]));
      await user.click(screen.getByRole("button", { name: "Retry" }));
      expect(await pageHeading("Current folder")).toBeVisible();
      expect(mainHas("Current model")).toBeVisible();
    });

    it("retires a missing folder snapshot", async () => {
      const user = userEvent.setup();
      const retry = Promise.withResolvers<Response>();
      const app = renderVault({
        at: "/?c=parts",
        models: [aModelListItem({ name: "Private model" })],
        collections: [aCollection({ name: "Private folder", tags: ["private-tag"] })],
        routes: { "GET /api/v1/models/browse/revision": changedRevision },
      });
      await changeNoticed(app);
      expect(screen.getByRole("heading", { name: "Private folder" })).toBeVisible();
      app.route({
        "GET /api/v1/collections/lookup": json({ detail: "collection_not_found" }, 404),
      });
      await screen.findByRole("button", { name: "Retry" }, { timeout: 5000 });
      expect(mainHas("Private model")).not.toBeInTheDocument();
      expect(mainHas("private-tag")).not.toBeInTheDocument();
      expect(
        within(screen.getByRole("main")).queryByRole("heading", { name: "Private folder" }),
      ).not.toBeInTheDocument();
      expect(
        within(screen.getByRole("main")).queryByRole("button", { name: "Private folder" }),
      ).not.toBeInTheDocument();
      app.route({ "GET /api/v1/collections/lookup": () => retry.promise });
      await user.click(screen.getByRole("button", { name: "Retry" }));
      expect(mainHas("Private model")).not.toBeInTheDocument();
      expect(mainHas("private-tag")).not.toBeInTheDocument();
      expect(
        within(screen.getByRole("main")).queryByRole("heading", { name: "Private folder" }),
      ).not.toBeInTheDocument();
      expect(
        within(screen.getByRole("main")).queryByRole("button", { name: "Private folder" }),
      ).not.toBeInTheDocument();
      retry.resolve(json({ detail: "collection_not_found" }, 404));
      await screen.findByRole("button", { name: "Retry" });
    });

    it("ignores a refresh across rapid destinations", async () => {
      vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(1440);
      const user = userEvent.setup();
      const pending = Promise.withResolvers<Response>();
      const middle = Promise.withResolvers<Response>();
      const app = renderVault({
        models: [aModelListItem({ name: "Original model" })],
        collections: [
          aCollection(),
          aCollection({ id: 2, name: "Tools", path: "tools", slug: "tools" }),
        ],
        routes: { "GET /api/v1/models/browse/revision": changedRevision },
      });
      await changeNoticed(app);
      app.route({
        "GET /api/v1/models/browse": (url) => {
          const collection = new URL(url, "http://test").searchParams.get("collection");
          return collection === "parts"
            ? middle.promise
            : collection === "tools"
              ? modelPage("Destination model")
              : pending.promise;
        },
      });
      await refreshStarted(app);
      await user.click(within(screen.getByRole("main")).getByRole("button", { name: /Parts/ }));
      await waitFor(() =>
        expect(
          app
            .requests()
            .some(
              (call) =>
                new URL(call.url, "http://test").pathname === "/api/v1/models/browse" &&
                new URL(call.url, "http://test").searchParams.get("collection") === "parts",
            ),
        ).toBe(true),
      );
      await user.click(within(screen.getByRole("main")).getByRole("button", { name: /Tools/ }));
      await screen.findByText("Destination model");
      middle.resolve(modelPage("Middle model"));
      pending.resolve(modelPage("Retired model"));
      await act(async () => {
        await Promise.all([pending.promise, middle.promise]);
      });
      expect(mainHas("Destination model")).toBeVisible();
      expect(screen.getByRole("heading", { name: "Tools" })).toBeVisible();
      expect(mainHas("Middle model")).not.toBeInTheDocument();
      expect(mainHas("Retired model")).not.toBeInTheDocument();
    });

    it("retires a refresh with its session", async () => {
      const pending = Promise.withResolvers<Response>();
      const app = renderVault({
        models: [aModelListItem({ name: "Private model" })],
        routes: { "GET /api/v1/models/browse/revision": changedRevision },
      });
      await changeNoticed(app);
      app.route({ "GET /api/v1/models/browse": () => pending.promise });
      await refreshStarted(app);
      act(() => clearLogin());
      pending.resolve(modelPage("Retired model"));
      await act(async () => {
        await pending.promise;
      });
      expect(screen.queryByText("Private model")).not.toBeInTheDocument();
      expect(screen.queryByText("Retired model")).not.toBeInTheDocument();
    });
  });

  describe("loading the next page by scrolling", () => {
    function pagedRoutes(rateLimited: () => boolean) {
      return {
        "GET /api/v1/models/browse": (url: string) => {
          const continuation = new URL(url, "http://test").searchParams.has("cursor");
          if (continuation && rateLimited()) return json({ detail: "rate_limited" }, 429);
          return json({
            items: [
              {
                kind: "model",
                model: aModelListItem({
                  id: continuation ? 902 : 901,
                  name: continuation ? "Next page" : "First page",
                }),
              },
            ],
            total: 2,
            next_cursor: continuation ? null : "next",
            browse_revision: "r1",
            authorization_revision: "a1",
            geometry_revision: null,
          });
        },
      };
    }

    it("loads the next page automatically without a pagination button", async () => {
      const nextPage = observePagination();
      renderVault({ routes: pagedRoutes(() => false) });
      expect(await screen.findByText("First page")).toBeVisible();
      expect(screen.queryByRole("button", { name: /Load more/ })).not.toBeInTheDocument();
      expect(screen.queryByText("Next page")).not.toBeInTheDocument();

      await nextPage();

      expect(await screen.findByText("Next page")).toBeVisible();
    });

    it("loads a page after scrollbar-driven scrolling", async () => {
      const nextPage = observePagination();
      renderVault({ routes: pagedRoutes(() => false) });
      expect(await screen.findByText("First page")).toBeVisible();
      await nextPage();
      expect(await screen.findByText("Next page")).toBeVisible();
    });

    it("keeps explicit retry after a continuation fails", async () => {
      const nextPage = observePagination();
      renderVault({ routes: pagedRoutes(() => true) });
      expect(await screen.findByText("First page")).toBeVisible();

      await nextPage();

      expect(await screen.findByRole("button", { name: "Retry" })).toBeVisible();
    });
  });

  describe("Library authority", () => {
    it.each([0, 1])(
      "refreshes a paged Model view automatically (%s conflicts)",
      async (conflicts) => {
        const nextPage = observePagination();
        const revision = Promise.withResolvers<Response>();
        let changed = false;
        let remainingConflicts = conflicts;
        renderVault({
          routes: {
            "GET /api/v1/models/browse/revision": () => revision.promise,
            "GET /api/v1/models/browse": (url) => {
              const continuation = url.includes("cursor=");
              if (changed && continuation && remainingConflicts > 0) {
                remainingConflicts--;
                return json({ detail: "browse_refresh_required" }, 409);
              }
              return json({
                items: [
                  {
                    kind: "model",
                    model: aModelListItem({
                      id: continuation ? 2 : 1,
                      name: `${changed ? "Current" : "Original"} ${continuation ? "second" : "first"}`,
                    }),
                  },
                ],
                next_cursor: continuation ? null : changed ? "new" : "old",
                total: 2,
                browse_revision: changed ? "r2" : "r1",
                authorization_revision: "a1",
                geometry_revision: null,
              });
            },
          },
        });
        await screen.findByText("Original first");
        await nextPage();
        await screen.findByText("Original second");

        changed = true;
        await act(async () => {
          revision.resolve(
            json({ browse_revision: "r2", authorization_revision: "a1", geometry_revision: "g1" }),
          );
        });

        expect(await screen.findByText("Current second", {}, { timeout: 7000 })).toBeVisible();
        expect(screen.getByText("Current first")).toBeVisible();
        expect(screen.queryByText("Original second")).toBeNull();
        expect(screen.queryByRole("button", { name: "Refresh library" })).toBeNull();
        expect(
          screen.queryByText(
            "Your previous reading position could not be restored. Showing the start of this view.",
          ),
        ).toBeNull();
      },
      10_000,
    );

    it("keeps scrolling while only the catalog changes", async () => {
      const nextPage = observePagination();
      const revision = Promise.withResolvers<Response>();
      const app = renderVault({
        routes: {
          "GET /api/v1/models/browse/revision": () => revision.promise,
          "GET /api/v1/models/browse": (url) => {
            const continuation = url.includes("cursor=");
            return json({
              items: continuation
                ? [
                    { kind: "model", model: aModelListItem({ id: 2, name: "Scanned next" }) },
                    // Renamed past the position during the scan: shown once.
                    { kind: "model", model: aModelListItem({ id: 1, name: "Renamed first" }) },
                  ]
                : [{ kind: "model", model: aModelListItem({ id: 1, name: "Shown first" }) }],
              next_cursor: continuation ? null : "after-first",
              total: 2,
              browse_revision: continuation ? "r2" : "r1",
              authorization_revision: "a1",
              geometry_revision: null,
            });
          },
        },
      });
      await screen.findByText("Shown first");
      await act(async () => {
        revision.resolve(
          json({ browse_revision: "r2", authorization_revision: "a1", geometry_revision: "g1" }),
        );
      });

      await nextPage();

      expect(await screen.findByText("Scanned next")).toBeVisible();
      expect(screen.getByText("Shown first")).toBeVisible();
      expect(screen.queryByText("Renamed first")).toBeNull();
      // The continuation is served before any background refresh rereads the
      // first page: the stale catalog did not hold the reader back.
      const pages = app
        .requests()
        .filter(
          (request) => new URL(request.url, "http://test").pathname === "/api/v1/models/browse",
        )
        .map((request) => new URL(request.url, "http://test").searchParams.get("cursor"));
      expect(pages.slice(0, 2)).toEqual([null, "after-first"]);
    });

    it("keeps displayed rows until a change settles on its own", async () => {
      const app = renderVault({
        models: [aModelListItem({ name: "Original bracket" })],
        routes: {
          "GET /api/v1/models/browse/revision": json({
            browse_revision: "r2",
            authorization_revision: "a1",
            geometry_revision: "g1",
          }),
        },
      });
      await waitFor(() =>
        expect(app.requests().some((call) => call.url.includes("/browse/revision"))).toBe(true),
      );
      expect(screen.getByText("Original bracket")).toBeVisible();
      expect(
        app
          .requests()
          .filter(
            (request) => new URL(request.url, "http://test").pathname === "/api/v1/models/browse",
          ),
      ).toHaveLength(1);
      app.route({
        "GET /api/v1/models/browse": json({
          items: [{ kind: "model", model: aModelListItem({ name: "Current bracket" }) }],
          next_cursor: null,
          total: 1,
          browse_revision: "r2",
          authorization_revision: "a1",
          geometry_revision: null,
        }),
      });

      expect(await screen.findByText("Current bracket")).toBeVisible();
      expect(screen.queryByText("Original bracket")).not.toBeInTheDocument();
      expect(
        screen.queryByText("The library has changed. Refresh before loading more results."),
      ).not.toBeInTheDocument();
    });

    it("defers automatic refresh until selection ends", async () => {
      const user = userEvent.setup();
      const revision = Promise.withResolvers<Response>();
      const app = renderVault({
        models: [aModelListItem({ name: "Original bracket" })],
        routes: { "GET /api/v1/models/browse/revision": () => revision.promise },
      });
      await user.click(await screen.findByRole("checkbox", { name: "Select Original bracket" }));
      app.route({
        "GET /api/v1/models/browse": json({
          items: [{ kind: "model", model: aModelListItem({ name: "Current bracket" }) }],
          next_cursor: null,
          total: 1,
          browse_revision: "r2",
          authorization_revision: "a1",
          geometry_revision: null,
        }),
      });
      await act(async () => {
        revision.resolve(
          json({ browse_revision: "r2", authorization_revision: "a1", geometry_revision: "g1" }),
        );
      });
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 1000));
      });
      expect(screen.getByRole("checkbox", { name: "Select Original bracket" })).toBeChecked();
      expect(screen.queryByText("Current bracket")).toBeNull();
      expect(screen.queryByRole("button", { name: "Refresh library" })).toBeNull();

      await user.click(screen.getByRole("checkbox", { name: "Select Original bracket" }));

      expect(await screen.findByText("Current bracket")).toBeVisible();
      expect(screen.queryByRole("button", { name: "Refresh library" })).toBeNull();
    });

    it("retries a failed library refresh", async () => {
      const user = userEvent.setup();
      const app = renderVault({
        models: [aModelListItem({ name: "Original bracket" })],
        routes: {
          "GET /api/v1/models/browse/revision": json({
            browse_revision: "r2",
            authorization_revision: "a1",
            geometry_revision: "g1",
          }),
        },
      });
      await screen.findByText("Original bracket");
      app.route({
        "GET /api/v1/models/browse": json({ detail: "unavailable" }, 503),
      });

      expect(await screen.findByRole("button", { name: "Retry" }, { timeout: 3000 })).toBeVisible();
      expect(screen.getByText("Original bracket")).toBeVisible();
      app.route({
        "GET /api/v1/models/browse": json({
          items: [{ kind: "model", model: aModelListItem({ name: "Current bracket" }) }],
          next_cursor: null,
          total: 1,
          browse_revision: "r2",
          authorization_revision: "a1",
          geometry_revision: null,
        }),
      });
      await user.click(screen.getByRole("button", { name: "Retry" }));
      expect(await screen.findByText("Current bracket")).toBeVisible();
      expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
    }, 10_000);

    it("restarts a rejected continuation automatically", async () => {
      const nextPage = observePagination();
      const app = renderVault({
        routes: {
          "GET /api/v1/models/browse": (url) =>
            url.includes("cursor=")
              ? json({ detail: "browse_refresh_required" }, 409)
              : json({
                  items: [{ kind: "model", model: aModelListItem({ name: "Original bracket" }) }],
                  next_cursor: "old",
                  total: 2,
                  browse_revision: "r1",
                  authorization_revision: "a1",
                  geometry_revision: null,
                }),
        },
      });
      await nextPage();
      expect(screen.queryByRole("button", { name: "Refresh library" })).toBeNull();
      expect(screen.getByText("Original bracket")).toBeVisible();
      app.route({
        "GET /api/v1/models/browse": json({
          items: [{ kind: "model", model: aModelListItem({ name: "Current bracket" }) }],
          next_cursor: null,
          total: 1,
          browse_revision: "r1",
          authorization_revision: "a1",
          geometry_revision: null,
        }),
      });

      expect(await screen.findByText("Current bracket")).toBeVisible();
      const reads = app
        .requests()
        .filter(
          (request) => new URL(request.url, "http://test").pathname === "/api/v1/models/browse",
        );
      expect(reads.filter((request) => request.url.includes("cursor="))).toHaveLength(1);
      expect(reads.at(-1)?.url).not.toContain("cursor=");
    });

    it("hides private content when authorization changes", async () => {
      const authority = Promise.withResolvers<Response>();
      renderVault({
        auth: adminSession({ refresh: async () => {} }),
        models: [aModelListItem({ name: "Private bracket" })],
        collections: [aCollection({ name: "Private folder" })],
        routes: { "GET /api/v1/models/browse/revision": () => authority.promise },
      });
      await screen.findByText("Private bracket");
      authority.resolve(
        json({ browse_revision: "r2", authorization_revision: "a2", geometry_revision: "g1" }),
      );
      await waitFor(() => expect(screen.queryByText("Private bracket")).not.toBeInTheDocument());
      expect(screen.queryByText("Private folder")).not.toBeInTheDocument();
    });

    it("retries an unavailable authority check", async () => {
      const user = userEvent.setup();
      const app = renderVault({
        models: [aModelListItem({ name: "Original bracket" })],
        routes: { "GET /api/v1/models/browse/revision": json({ detail: "unavailable" }, 503) },
      });
      await screen.findByText("Could not check whether the library is up to date.");
      expect(screen.getByText("Original bracket")).toBeVisible();
      app.route({
        "GET /api/v1/models/browse/revision": json({
          browse_revision: "r1",
          authorization_revision: "a1",
          geometry_revision: "g1",
        }),
      });

      await user.click(screen.getByRole("button", { name: "Check again" }));

      await waitFor(() =>
        expect(
          screen.queryByText("Could not check whether the library is up to date."),
        ).not.toBeInTheDocument(),
      );
      expect(
        app
          .requests()
          .filter(
            (request) => new URL(request.url, "http://test").pathname === "/api/v1/models/browse",
          ),
      ).toHaveLength(1);
    });
  });
  describe("acting on a folder from the sidebar", () => {
    it("deletes the folder the sidebar asked to delete", async () => {
      // The sidebar owns the gesture; the vault owns the request. A folder that
      // disappears from the tree without a DELETE is a folder that comes back
      // on reload.
      const user = userEvent.setup();
      const { requestsWithMethod } = renderVault({
        collections: [aCollection()],
        routes: { "DELETE /api/v1/collections/1": json(null, 204) },
      });
      await screen.findAllByText("Parts");
      await user.click(screen.getAllByTitle("Delete collection")[0]);

      await user.click(await screen.findByRole("button", { name: "Delete" }));

      await waitFor(() =>
        expect(
          requestsWithMethod("DELETE").some((call) => call.url.includes("/collections/1")),
        ).toBe(true),
      );
    });

    it("reports a folder the server would not delete", async () => {
      const user = userEvent.setup();
      renderVault({
        collections: [aCollection()],
        routes: { "DELETE /api/v1/collections/1": json({ detail: "collection_not_empty" }, 409) },
      });
      await screen.findAllByText("Parts");
      await user.click(screen.getAllByTitle("Delete collection")[0]);

      await user.click(await screen.findByRole("button", { name: "Delete" }));

      expect(
        await screen.findByText("Cannot delete: collection still has models assigned."),
      ).toBeInTheDocument();
    });
  });

  describe("creating a folder without the rights for it", () => {
    const viewer = {
      at: "/?c=parts",
      auth: memberSession(),
      collections: [aCollection({ effective_role: "view" })],
      models: [aModelListItem({ name: "Benchy" })],
    };

    it("invites a reader of the folder to neither create nor upload", async () => {
      renderVault(viewer);
      await within(screen.getByRole("main")).findByText("Benchy");

      expect(await screen.findByText("View only")).toBeVisible();
      const main = within(screen.getByRole("main"));
      expect(main.queryByRole("button", { name: "New collection" })).not.toBeInTheDocument();
      expect(main.queryByRole("button", { name: "Upload" })).not.toBeInTheDocument();
    });

    it("says who can give access", async () => {
      renderVault(viewer);
      await within(screen.getByRole("main")).findByText("Benchy");

      expect(await screen.findByText("View only")).toHaveAccessibleDescription(
        "You can open and download what is here. Ask an administrator for edit access to add to it.",
      );
    });

    it("keeps uploading for an editor who cannot create folders", async () => {
      renderVault({ ...viewer, collections: [aCollection({ effective_role: "edit" })] });
      await within(screen.getByRole("main")).findByText("Benchy");
      await waitForLibraryActions();

      const main = within(screen.getByRole("main"));
      expect(main.getByRole("button", { name: "Upload" })).toBeEnabled();
      expect(main.queryByRole("button", { name: "New collection" })).not.toBeInTheDocument();
      expect(screen.queryByText("View only")).not.toBeInTheDocument();
    });

    it("explains an empty library to a reader without a writable folder", async () => {
      renderVault({ auth: memberSession() });

      expect(
        await screen.findByText(
          "Nothing has been shared with you yet, and you have no folder to add files to. Ask an administrator for access.",
        ),
      ).toBeVisible();
      expect(screen.queryByRole("button", { name: "Upload files" })).not.toBeInTheDocument();
      expect(screen.queryByRole("link", { name: "Import from URL" })).not.toBeInTheDocument();
    });

    it("explains a new collection link that the reader cannot use", async () => {
      renderVault({ ...viewer, at: "/?c=parts&newCollection=1" });

      const dialog = await screen.findByRole("dialog", { name: "New collection" });

      expect(
        await within(dialog).findByText("Admin access required for this collection"),
      ).toBeVisible();
      expect(within(dialog).getByRole("button", { name: "Create collection" })).toBeDisabled();
    });
  });

  describe("undoing a batch", () => {
    it("retains an interrupted tag intent for explicit review", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderVault({
        models: [aModelListItem({ id: 1, name: "Benchy" })],
        tags: [aTag()],
        routes: { "POST /api/v1/models/batch/tags": json({ detail: "unavailable" }, 503) },
      });
      await within(screen.getByRole("main")).findByText("Benchy");
      await waitForLibraryActions();
      await user.click(screen.getByRole("checkbox", { name: "Select Benchy" }));
      await user.click(await screen.findByRole("button", { name: "Tag" }));
      const editor = await screen.findByRole("dialog");
      await user.type(within(editor).getAllByRole("combobox")[0], "functional{Enter}");

      await user.click(within(editor).getByRole("button", { name: /Apply/ }));

      const recovery = await screen.findByRole("dialog", { name: "Batch needs review" });
      expect(within(recovery).getByText("Add tags: functional")).toBeVisible();
      expect(within(recovery).getByRole("link", { name: "Benchy" })).toHaveAttribute(
        "href",
        "/models/1",
      );
      expect(within(recovery).getByText("1 unconfirmed")).toBeVisible();
      expect(
        requestsWithMethod("POST").filter((request) => request.url.endsWith("/batch/tags")),
      ).toHaveLength(1);
      await user.click(within(recovery).getByRole("button", { name: "Discard remaining batch" }));
      await waitFor(() => expect(screen.queryByText("1 selected")).toBeNull());
    });

    it("offers to undo a tag change", async () => {
      // Tagging fifty models is one click and fifty writes; without an undo the
      // only way back is fifty more.
      const user = userEvent.setup();
      renderVault({
        models: [aModelListItem({ id: 1, name: "Benchy" })],
        tags: [aTag()],
        routes: {
          "POST /api/v1/models/batch/tags": json({
            succeeded_ids: [1],
            succeeded_versions: { 1: anEditingBase({ edit_version: 9 }) },
            succeeded_count: 1,
            failed: [],
            failed_count: 0,
          }),
        },
      });
      await within(screen.getByRole("main")).findByText("Benchy");
      await waitForLibraryActions();
      await user.click(screen.getByRole("checkbox", { name: "Select Benchy" }));
      await user.click(await screen.findByRole("button", { name: "Tag" }));
      const dialog = await screen.findByRole("dialog");
      await user.type(within(dialog).getAllByRole("combobox")[0], "functional{Enter}");

      await user.click(within(dialog).getByRole("button", { name: /Apply/ }));

      expect(await screen.findByRole("button", { name: "Undo" })).toBeInTheDocument();
    });

    it("puts the original tags back when the undo is taken", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderVault({
        models: [aModelListItem({ id: 1, name: "Benchy", tags: ["draft"] })],
        tags: [aTag()],
        routes: {
          "POST /api/v1/models/batch/tags": json({
            succeeded_ids: [1],
            succeeded_versions: { 1: anEditingBase({ edit_version: 9 }) },
            succeeded_count: 1,
            failed: [],
            failed_count: 0,
          }),
          "PATCH /api/v1/models/1": json({ id: 1, tags: ["draft"], edit_version: 12 }),
        },
      });
      await within(screen.getByRole("main")).findByText("Benchy");
      await waitForLibraryActions();
      await user.click(screen.getByRole("checkbox", { name: "Select Benchy" }));
      await user.click(await screen.findByRole("button", { name: "Tag" }));
      const dialog = await screen.findByRole("dialog");
      await user.type(within(dialog).getAllByRole("combobox")[0], "functional{Enter}");
      await user.click(within(dialog).getByRole("button", { name: /Apply/ }));

      await user.click(await screen.findByRole("button", { name: "Undo" }));

      await waitFor(() =>
        expect(JSON.parse(requestsWithMethod("PATCH").at(-1)?.body ?? "{}")).toMatchObject({
          tags: ["draft"],
        }),
      );
    });
  });
  describe("the active-filter chips", () => {
    it("names the printer being filtered on", async () => {
      // The filter is invisible otherwise: the grid just looks short, and the
      // user reports missing models.
      renderVault({
        at: "/?printer_id=4",
        seed: [[queryKeys.printers, [aPrinter({ id: 4, name: "Voron" })]]],
        routes: { "GET /api/v1/printers": json([aPrinter({ id: 4, name: "Voron" })]) },
      });

      expect(await screen.findByText("Printer: Voron")).toBeInTheDocument();
    });

    it("falls back to the id for a printer that is gone", async () => {
      // A deleted printer leaves its id in bookmarks; a blank chip hides an
      // active filter entirely.
      renderVault({ at: "/?printer_id=99" });

      expect(await screen.findByText("Printer: 99")).toBeInTheDocument();
    });

    it("drops the printer filter when its chip is removed", async () => {
      const user = userEvent.setup();
      const { requests } = renderVault({
        at: "/?printer_id=4",
        seed: [[queryKeys.printers, [aPrinter({ id: 4, name: "Voron" })]]],
        routes: { "GET /api/v1/printers": json([aPrinter({ id: 4, name: "Voron" })]) },
      });
      await screen.findByText("Printer: Voron");

      await user.click(screen.getByTitle("Remove Printer: Voron"));

      await waitFor(() => expect(lastModelsQuery(requests).get("printer_id")).toBeNull());
    });

    it("names a vault-only filter in words", async () => {
      // "printer_presence=none" means nothing to the person reading the chip.
      renderVault({ at: "/?printer_presence=none" });

      expect(
        await within(screen.getByRole("main")).findByRole("button", { name: "Not on a printer" }),
      ).toBeInTheDocument();
    });

    it("names an on-a-printer filter in words", async () => {
      renderVault({ at: "/?printer_presence=any" });

      expect(
        await within(screen.getByRole("main")).findByRole("button", { name: "On a printer" }),
      ).toBeInTheDocument();
    });

    it("names a structured filter readably", async () => {
      // The raw key is `revision_status=needs_test`; the chip has to read as
      // English or the user cannot tell which filter to drop.
      renderVault({ at: "/?revision_status=needs_test" });

      expect(await screen.findByText("Revision: Needs test")).toBeInTheDocument();
    });

    it("names a file-type filter as the filter panel does", async () => {
      renderVault({ at: "/?file_type=gcode" });

      expect(await screen.findByText("File type: G-code")).toBeInTheDocument();
    });

    it("names an upload-date filter", async () => {
      renderVault({ at: "/?uploaded_after=2026-01-01" });

      expect(await screen.findByText("Uploaded after: 2026-01-01")).toBeInTheDocument();
    });

    it("names the search term", async () => {
      renderVault({ at: "/?q=bracket" });

      expect(await screen.findByText("Search: bracket")).toBeInTheDocument();
    });
  });

  describe("dragging a model onto a folder", () => {
    /**
     * The folder card in the grid. The drop handlers sit on the card, and the
     * folder name also appears in the sidebar tree, so the grid one is found by
     * walking up from the name inside the card.
     */
    async function folderCard() {
      await screen.findAllByText("Parts");
      // SAFETY: the grid renders one card per collection and the fixture has
      // exactly one; the sidebar tree uses list rows, not this attribute.
      return document.querySelector('[data-collection-path="parts"]') as HTMLElement;
    }

    /** A model drag carries a MIME nobody else sets, so file drags pass through. */
    function modelDrag(id: number) {
      return {
        types: [MODEL_DND_MIME],
        getData: () => JSON.stringify(captureModelDrag(aModelListItem({ id }))),
        dropEffect: "",
      };
    }

    it("moves the model into the folder it was dropped on", async () => {
      const { requestsWithMethod } = renderVault({
        collections: [aCollection()],
        models: [aModelListItem({ id: 1, name: "Benchy" })],
        routes: { "PATCH /api/v1/models/1": json({ id: 1, collection: "parts" }) },
      });
      const folder = await folderCard();

      fireEvent.drop(folder, { dataTransfer: modelDrag(1) });

      await waitFor(() =>
        expect(JSON.parse(requestsWithMethod("PATCH").at(-1)?.body ?? "{}")).toMatchObject({
          collection: "parts",
        }),
      );
    });

    it.each(["1", "{", "null", JSON.stringify({ id: 1, edit_version: 0 })])(
      "ignores malformed native drag data %s",
      async (raw) => {
        const view = renderVault({
          collections: [aCollection()],
          models: [aModelListItem({ id: 1 })],
        });
        const folder = await folderCard();
        fireEvent.drop(folder, { dataTransfer: { types: [MODEL_DND_MIME], getData: () => raw } });
        expect(view.requestsWithMethod("PATCH")).toHaveLength(0);
      },
    );

    it("ignores a file drag over a folder", async () => {
      // An OS file drag carries no model id; treating it as one would move a
      // random model every time somebody dragged a file across the tree.
      const { requestsWithMethod } = renderVault({
        collections: [aCollection()],
        models: [aModelListItem({ id: 1, name: "Benchy" })],
      });
      const folder = await folderCard();

      fireEvent.drop(folder, { dataTransfer: { types: ["Files"], files: [] } });

      expect(requestsWithMethod("PATCH")).toHaveLength(0);
    });
  });
  describe("the drop-to-upload overlay", () => {
    /** A drag carrying OS files, which is what the vault-wide zone reacts to. */
    function fileDrag() {
      return { types: ["Files"], dropEffect: "" };
    }

    it("invites the drop once a file drag enters the vault", async () => {
      // Without the overlay a user dragging a file over the page has no way to
      // know the page will take it, and drops it on the desktop instead.
      renderVault({ models: [aModelListItem({ name: "Benchy" })] });
      const main = await within(screen.getByRole("main")).findByText("Benchy");

      fireEvent.dragEnter(main, { dataTransfer: fileDrag() });

      expect(await screen.findByText("Drop to upload")).toBeInTheDocument();
    });

    it("ignores a model drag, which the folders handle", async () => {
      // The folder cards are the drop targets for a model; lighting the whole
      // vault up would suggest dropping anywhere works.
      renderVault({ models: [aModelListItem({ name: "Benchy" })] });
      const main = await within(screen.getByRole("main")).findByText("Benchy");

      fireEvent.dragEnter(main, { dataTransfer: { types: [MODEL_DND_MIME] } });

      expect(screen.queryByText("Drop to upload")).toBeNull();
    });

    it("keeps the invitation up while the drag crosses child elements", async () => {
      // A drag over a grid fires leave/enter pairs constantly as it passes
      // between cards; a naive handler flickers the overlay on every one.
      renderVault({ models: [aModelListItem({ name: "Benchy" })] });
      const main = await within(screen.getByRole("main")).findByText("Benchy");
      fireEvent.dragEnter(main, { dataTransfer: fileDrag() });
      fireEvent.dragEnter(main, { dataTransfer: fileDrag() });

      fireEvent.dragLeave(main, { dataTransfer: fileDrag() });

      expect(screen.getByText("Drop to upload")).toBeInTheDocument();
    });

    it("takes the invitation down when the drag really leaves", async () => {
      renderVault({ models: [aModelListItem({ name: "Benchy" })] });
      const main = await within(screen.getByRole("main")).findByText("Benchy");
      fireEvent.dragEnter(main, { dataTransfer: fileDrag() });

      fireEvent.dragLeave(main, { dataTransfer: fileDrag() });

      await waitFor(() => expect(screen.queryByText("Drop to upload")).toBeNull());
    });
  });

  describe("undoing a deletion", () => {
    const outcome = (failed: { model_id: number; reason: string }[]) => ({
      succeeded_ids: failed.length ? [] : [1],
      succeeded_count: failed.length ? 0 : 1,
      failed,
      failed_count: failed.length,
    });
    async function deleteThenUndo(answer: RouteTable[string]) {
      const user = userEvent.setup();
      const app = renderVault({
        models: [aModelListItem({ id: 1, name: "Benchy" })],
        routes: {
          "POST /api/v1/models/batch/delete": json(outcome([])),
          "POST /api/v1/models/batch/restore": answer,
        },
      });
      await within(screen.getByRole("main")).findByText("Benchy");
      await waitForLibraryActions();
      await user.click(screen.getByRole("checkbox", { name: "Select Benchy" }));
      await user.click(await screen.findByRole("button", { name: "Delete" }));
      const dialog = await screen.findByRole("dialog");
      await user.click(within(dialog).getByRole("button", { name: /Delete|Move to trash/ }));
      await user.click(await screen.findByRole("button", { name: "Undo" }));
      const pagesReadAfterUndo = () => {
        const calls = app.requests();
        const undone = calls.findIndex((call) => call.url.endsWith("/batch/restore"));
        return calls.slice(undone).filter((call) => call.url.includes("/models/browse?"));
      };
      return { ...app, pagesReadAfterUndo };
    }

    it("says that the Models are back", async () => {
      const app = await deleteThenUndo(json(outcome([])));

      expect(await screen.findByText("Models restored")).toBeInTheDocument();
      const sent = app
        .requestsWithMethod("POST")
        .find((call) => call.url.endsWith("/models/batch/restore"));
      expect(JSON.parse(sent?.body ?? "{}")).toEqual({ model_ids: [1] });
    });

    it.each([
      { reason: "model_not_found", message: "This model no longer exists." },
      { reason: "collection_permission_denied", message: /permission/ },
      { reason: "root_collection_admin_required", message: /^Only an administrator can use/ },
      {
        reason: "storage_cleanup_blocked",
        message: /^The server had a problem\. Try again in a moment\./,
      },
    ])("gives the reason for a refusal: $reason", async ({ reason, message }) => {
      await deleteThenUndo(json(outcome([{ model_id: 1, reason }])));

      expect(await screen.findByText(message)).toBeInTheDocument();
      expect(screen.queryByText("Models restored")).toBeNull();
    });

    it("shows what came back when one Model is refused", async () => {
      const app = await deleteThenUndo(json(outcome([{ model_id: 1, reason: "model_not_found" }])));

      await waitFor(() => expect(app.pagesReadAfterUndo()).not.toEqual([]));
    });

    describe("whose answer was lost", () => {
      const lost = () => {
        throw new TypeError("Failed to fetch");
      };

      it("says that the server was not reached", async () => {
        await deleteThenUndo(lost);

        expect(await screen.findByText(/^Couldn't reach the server\./)).toBeInTheDocument();
        expect(screen.queryByText("Models restored")).toBeNull();
      });

      it("reads the library again", async () => {
        const app = await deleteThenUndo(lost);

        await waitFor(() => expect(app.pagesReadAfterUndo()).not.toEqual([]));
      });
    });
  });

  describe("undoing a move", () => {
    it("retains an interrupted move destination for explicit review", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderVault({
        collections: [aCollection({ id: 2, name: "Spares", path: "spares" })],
        models: [aModelListItem({ id: 1, name: "Benchy", collection: "parts" })],
        routes: { "POST /api/v1/models/batch/move": json({ detail: "unavailable" }, 503) },
      });

      await selectAndMove(user);

      const recovery = await screen.findByRole("dialog", { name: "Batch needs review" });
      expect(within(recovery).getByText("Move to: spares")).toBeVisible();
      expect(within(recovery).getByRole("link", { name: "Benchy" })).toHaveAttribute(
        "href",
        "/models/1",
      );
      expect(
        requestsWithMethod("POST").filter((request) => request.url.endsWith("/batch/move")),
      ).toHaveLength(1);
    });

    async function selectAndMove(user: ReturnType<typeof userEvent.setup>) {
      await within(screen.getByRole("main")).findByText("Benchy");
      await waitForLibraryActions();
      await user.click(screen.getByLabelText("Select Benchy"));
      await user.click(await screen.findByRole("button", { name: /Move/ }));
      const dialog = await screen.findByRole("dialog");
      await user.click(await within(dialog).findByRole("option", { name: /Spares/ }));
      await user.click(within(dialog).getByRole("button", { name: /^Move/ }));
    }

    it("offers to undo the move", async () => {
      // Moving fifty models is one click and one request; without an undo the
      // only way back is remembering where every one of them came from.
      const user = userEvent.setup();
      renderVault({
        collections: [aCollection({ id: 2, name: "Spares", path: "spares" })],
        models: [aModelListItem({ id: 1, name: "Benchy", collection: "parts" })],
        routes: {
          "POST /api/v1/models/batch/move": json({
            succeeded_ids: [1],
            succeeded_versions: { 1: anEditingBase({ edit_version: 9 }) },
            succeeded_count: 1,
            failed: [],
            failed_count: 0,
          }),
        },
      });

      await selectAndMove(user);

      expect(await screen.findByRole("button", { name: "Undo" })).toBeInTheDocument();
    });

    it("puts each model back where it came from", async () => {
      // The models in one move can come from different folders, so the undo has
      // to group them by origin rather than send them all to one place.
      const user = userEvent.setup();
      const { requestsWithMethod } = renderVault({
        collections: [aCollection({ id: 2, name: "Spares", path: "spares" })],
        models: [aModelListItem({ id: 1, name: "Benchy", collection: "parts" })],
        routes: {
          "POST /api/v1/models/batch/move": json({
            succeeded_ids: [1],
            succeeded_versions: { 1: anEditingBase({ edit_version: 9 }) },
            succeeded_count: 1,
            failed: [],
            failed_count: 0,
          }),
        },
      });
      await selectAndMove(user);

      const undoButton = await screen.findByRole("button", { name: "Undo" });
      expect(undoButton.closest("li")).toHaveTextContent("Moved 1");
      await user.click(undoButton);

      await waitFor(() =>
        expect(
          requestsWithMethod("POST")
            .filter((request) => request.url.endsWith("/models/batch/move"))
            .map((request) => JSON.parse(request.body)),
        ).toEqual([
          {
            model_ids: [1],
            collection: "spares",
            expected_versions: { 1: anEditingBase({ edit_version: 1 }) },
          },
          {
            model_ids: [1],
            collection: "parts",
            expected_versions: { 1: anEditingBase({ edit_version: 9 }) },
          },
        ]),
      );
    });

    it("reports the models the move skipped", async () => {
      // A move that half-succeeded and says "Moved 1" leaves the user believing
      // models are somewhere they are not.
      const user = userEvent.setup();
      renderVault({
        collections: [aCollection({ id: 2, name: "Spares", path: "spares" })],
        models: [aModelListItem({ id: 1, name: "Benchy", collection: "parts" })],
        routes: {
          "POST /api/v1/models/batch/move": json({
            succeeded_ids: [],
            succeeded_versions: {},
            succeeded_count: 0,
            failed: [{ model_id: 1, reason: "forbidden" }],
            failed_count: 1,
          }),
        },
      });

      await selectAndMove(user);

      expect(await screen.findByText("1 skipped")).toBeInTheDocument();
    });
  });

  describe("return address", () => {
    const nested = "/?c=parts%2Fbrackets&type=all&sort=date-desc&file_type=gcode&cid=2";
    const collections = [
      aCollection(),
      aCollection({ id: 2, name: "Brackets", path: "parts/brackets", parent_id: 1 }),
    ];
    const models = [
      aModelListItem({ name: "Benchy", collection: "parts/brackets", collection_id: 2 }),
    ];

    it.each([
      { tab: "Models", at: nested, content: "Benchy" },
      {
        tab: "Documents",
        at: "/?c=parts%2Fbrackets&v=docs&type=all&sort=date-desc&file_type=gcode&cid=2",
        content: "No documents here yet.",
      },
    ])("reloads a nested filtered $tab address unchanged", async ({ at, content }) => {
      const onReplace = vi.fn<(href: string) => void>();
      const app = renderVault({ at, collections, models, historyProbe: true, onReplace });

      const main = await screen.findByRole("main");
      expect(await within(main).findByText(content)).toBeVisible();
      await waitFor(() => expect(app.client.isFetching()).toBe(0));
      expect(screen.getByTestId("vault-location")).toHaveTextContent(at);
      expect(onReplace).not.toHaveBeenCalled();
      expect(screen.getByTestId("history-length")).toHaveTextContent(/^1$/);
    });

    it("settles a renamed nested address within its own history entry", async () => {
      const onReplace = vi.fn<(href: string) => void>();
      renderVault({
        at: "/?c=old%2Fbrackets&file_type=gcode&cid=2",
        collections,
        models,
        historyProbe: true,
        onReplace,
      });

      const settled = "/?c=parts%2Fbrackets&file_type=gcode&type=all&sort=date-desc&cid=2";
      await waitFor(() => expect(screen.getByTestId("vault-location")).toHaveTextContent(settled));
      expect(onReplace.mock.calls).toEqual([[settled.replace("parts", "old")], [settled]]);
      expect(screen.getByTestId("history-length")).toHaveTextContent(/^1$/);
    });

    it.each([403, 404])("keeps the address of a destination refused with %s", async (status) => {
      const onReplace = vi.fn<(href: string) => void>();
      const app = renderVault({
        at: nested,
        historyProbe: true,
        onReplace,
        routes: {
          "GET /api/v1/collections/lookup": json({ detail: "collection_not_found" }, status),
        },
      });

      expect(await pageHeading("Collection unavailable")).toBeVisible();
      await waitFor(() => expect(app.client.isFetching()).toBe(0));
      expect(screen.getByTestId("vault-location")).toHaveTextContent(nested);
      expect(onReplace).not.toHaveBeenCalled();
      expect(screen.getByTestId("history-length")).toHaveTextContent(/^1$/);
    });

    it("reuses its history entry on every return from Model detail", async () => {
      const user = userEvent.setup();
      const onReplace = vi.fn<(href: string) => void>();
      renderVault({
        at: nested,
        collections,
        models,
        historyProbe: true,
        withDetailRoute: true,
        onReplace,
      });

      for (const visit of [1, 2]) {
        await user.click(await screen.findByRole("link", { name: "Open full page" }));
        await user.click(await screen.findByRole("link", { name: "Back" }));
        expect(await screen.findByRole("link", { name: "Benchy" })).toBeVisible();
        expect(screen.getByTestId("vault-location")).toHaveTextContent(nested);
        expect(screen.getByTestId("history-length"), `visit ${visit}`).toHaveTextContent(/^2$/);
      }
      expect(onReplace).not.toHaveBeenCalled();
    });

    it("opens the return address of a reloaded Model detail as one entry", async () => {
      const user = userEvent.setup();
      const onReplace = vi.fn<(href: string) => void>();
      renderVault({
        at: `/models/1?${new URLSearchParams({ return: nested })}`,
        collections,
        models,
        historyProbe: true,
        withDetailRoute: true,
        onReplace,
      });

      await user.click(await screen.findByRole("link", { name: "Back" }));
      expect(await screen.findByRole("link", { name: "Benchy" })).toBeVisible();
      expect(screen.getByTestId("vault-location")).toHaveTextContent(nested);
      expect(onReplace).not.toHaveBeenCalled();
      expect(screen.getByTestId("history-length")).toHaveTextContent(/^2$/);
    });

    it("adds one history entry when the same destination is requested twice", async () => {
      const user = userEvent.setup();
      renderVault({ at: nested, collections, models, historyProbe: true });
      await pageHeading("Brackets");

      for (const _ of [1, 2])
        await user.click(screen.getByRole("button", { name: "Open multipart location" }));

      expect(screen.getByTestId("history-length")).toHaveTextContent(/^2$/);
      await user.click(screen.getByRole("button", { name: "History back" }));
      expect(screen.getByTestId("vault-location")).toHaveTextContent(nested);
    });
  });

  describe("collection navigation identity", () => {
    it("resolves a renamed collection by its saved identity", async () => {
      const renamed = aCollectionNode({ id: 9, name: "Current", path: "current" });
      const app = renderVault({
        at: "/?c=old&cid=9",
        historyProbe: true,
        collections: [renamed, aCollectionNode({ id: 10, name: "Reused old path", path: "old" })],
        models: [aModelListItem({ name: "Kept Model", collection: "current", collection_id: 9 })],
      });
      expect(await pageHeading("Current")).toBeVisible();
      expect(screen.getByTestId("vault-location")).toHaveTextContent("c=current");
      expect(screen.getByTestId("vault-location")).toHaveTextContent("cid=9");
      expect(screen.queryByRole("heading", { name: "Reused old path", level: 1 })).toBeNull();
      expect(app.requests().some(({ url }) => url.includes("/collections/lookup?id=9"))).toBe(true);
      expect(app.requests().some(({ url }) => url.includes("/collections/lookup?path=old"))).toBe(
        false,
      );
    });

    it("reads a known folder's children alongside its lookup", async () => {
      const lookup = Promise.withResolvers<void>();
      const app = renderVault({
        at: "/?c=parts&cid=1",
        collections: [aCollection()],
        routes: {
          "GET /api/v1/collections/lookup": () =>
            lookup.promise.then(() => json({ collection: aCollectionNode(), ancestors: [] })),
        },
      });
      await waitFor(() =>
        expect(
          app
            .requests()
            .some(
              ({ url }) => url.includes("/collections/children?") && url.includes("parent_id=1"),
            ),
        ).toBe(true),
      );
      lookup.resolve();
      expect(await pageHeading("Parts")).toBeVisible();
    });

    it("waits for the lookup before reading the children of a folder named only by path", async () => {
      const lookup = Promise.withResolvers<void>();
      const app = renderVault({
        at: "/?c=parts",
        collections: [aCollection()],
        routes: {
          "GET /api/v1/collections/lookup": () =>
            lookup.promise.then(() => json({ collection: aCollectionNode(), ancestors: [] })),
        },
      });
      await waitFor(() =>
        expect(
          app.requests().some(({ url }) => url.includes("/collections/lookup?path=parts")),
        ).toBe(true),
      );
      expect(app.requests().some(({ url }) => url.includes("/collections/children?"))).toBe(false);
      lookup.resolve();
      expect(await pageHeading("Parts")).toBeVisible();
    });

    it.each([
      [403, "/?c=missing&cid=9"],
      [404, "/?c=missing&cid=9"],
      [404, "/?c=missing"],
    ] as const)(
      "shows an unavailable destination for collection lookup %s at %s",
      async (status, at) => {
        rememberLastCollection("missing", 1);
        renderVault({
          at,
          auth: adminSession({ verified: true }),
          routes: {
            "GET /api/v1/collections/lookup": json({ detail: "collection_not_found" }, status),
          },
        });
        expect(await pageHeading("Collection unavailable")).toBeVisible();
        expect(screen.queryByRole("heading", { name: "Library", level: 1 })).toBeNull();
        expect(screen.queryByText("0 items shown")).toBeNull();
        expect(screen.getByRole("button", { name: "Back to library" })).toBeVisible();
        expect(lastVaultHref(1)).toBe("/");
      },
    );

    it("resolves a persisted Recent identity after an external rename", async () => {
      const user = userEvent.setup();
      localStorage.setItem("ps-recent-folders-identified", JSON.stringify([[9, "old", "Old"]]));
      renderVault({
        auth: adminSession({ verified: true }),
        historyProbe: true,
        collections: [aCollectionNode({ id: 9, name: "Current", path: "current" })],
      });
      await user.click(await screen.findByRole("button", { name: "Recent" }));
      await user.click(await screen.findByRole("menuitem", { name: "Current" }, { timeout: 5000 }));
      expect(await pageHeading("Current")).toBeVisible();
      expect(screen.getByTestId("vault-location")).toHaveTextContent("cid=9");
      expect(
        JSON.parse(localStorage.getItem("ps-recent-folders-identified.1") ?? "[]"),
      ).toContainEqual([9, "current", "Current"]);
    });

    it("opens an explicitly selected Recent identity when the old path is reused", async () => {
      const user = userEvent.setup();
      localStorage.setItem(
        "ps-recent-folders-identified",
        JSON.stringify([[10, "parts", "Replacement"]]),
      );
      renderVault({
        auth: adminSession({ verified: true }),
        at: "/?c=parts&cid=9",
        historyProbe: true,
        collections: [aCollectionNode({ id: 10, name: "Replacement", path: "parts" })],
      });
      await pageHeading("Collection unavailable");
      await user.click(screen.getByRole("button", { name: "Recent" }));
      await user.click(
        await screen.findByRole("menuitem", { name: "Replacement" }, { timeout: 5000 }),
      );
      expect(await pageHeading("Replacement")).toBeVisible();
      expect(screen.getByTestId("vault-location")).toHaveTextContent("cid=10");
    });

    it("keeps an unavailable legacy Recent folder's label private", async () => {
      const user = userEvent.setup();
      const denied = Promise.withResolvers<Response>();
      localStorage.setItem(
        "ps-recent-folders-identified",
        JSON.stringify([[9, "gone", "Prior account private folder"]]),
      );
      renderVault({
        auth: adminSession({ verified: true }),
        routes: { "GET /api/v1/collections/lookup": () => denied.promise },
      });
      await user.click(await screen.findByRole("button", { name: "Recent" }));
      expect(screen.queryByText(/Prior account private folder/)).not.toBeInTheDocument();
      await act(async () => denied.resolve(json({}, 403)));
      expect(await screen.findByText("Unavailable")).toBeVisible();
      expect(screen.queryByText(/Prior account private folder/)).not.toBeInTheDocument();
      expect(screen.getByRole("menuitem", { name: "Clear recent folders" })).toBeEnabled();
    });

    it("replaces a failed destination without retaining the departing library results", async () => {
      const user = userEvent.setup();
      renderVault({ historyProbe: true, models: [aModelListItem({ name: "Root Model" })] });
      await pageHeading("Library");
      await user.click(screen.getByRole("button", { name: "Open missing collection" }));
      expect(await pageHeading("Collection unavailable")).toBeVisible();
      expect(screen.queryByText("Root Model")).toBeNull();
      await user.click(screen.getByRole("button", { name: "Back to library" }));
      expect(await pageHeading("Library")).toBeVisible();
    });
  });

  describe("what outlives a change of view", () => {
    const TWO_FOLDERS = [
      aCollection({ id: 1, name: "Parts", path: "parts" }),
      aCollection({ id: 2, name: "Tools", slug: "tools", path: "tools" }),
    ];
    const treeItem = (name: string) =>
      within(screen.getByRole("complementary")).findByRole("treeitem", { name });
    function stubScrollIntoView() {
      Object.defineProperty(Element.prototype, "scrollIntoView", {
        configurable: true,
        value: vi.fn<Element["scrollIntoView"]>(),
      });
    }
    afterEach(() => {
      Reflect.deleteProperty(Element.prototype, "scrollIntoView");
    });
    const findField = () => screen.queryByRole("textbox", { name: "Find in collection" });

    it("keeps a selected folder after another folder opens", async () => {
      const user = userEvent.setup();
      renderVault({ collections: TWO_FOLDERS, models: [aModelListItem({ name: "Benchy" })] });
      await user.click(await screen.findByRole("checkbox", { name: "Select folder Parts" }));
      await user.click(screen.getByRole("checkbox", { name: "Select Benchy" }));
      expect(screen.getAllByText("2 selected").length).toBeGreaterThan(0);

      await user.click(await treeItem("Tools"));

      expect(await pageHeading("Tools")).toBeVisible();
      expect(screen.getAllByText("1 selected").length).toBeGreaterThan(0);
    });

    it("keeps the find text after another folder opens", async () => {
      const user = userEvent.setup();
      stubScrollIntoView();
      renderVault({ collections: TWO_FOLDERS, models: [aModelListItem({ name: "Benchy" })] });
      await within(screen.getByRole("main")).findByText("Benchy");
      await user.keyboard("{Control>}f{/Control}");
      await user.type(await screen.findByRole("textbox", { name: "Find in collection" }), "Ben");

      await user.click(await treeItem("Tools"));

      expect(await pageHeading("Tools")).toBeVisible();
      expect(findField()).toHaveValue("Ben");
    });

    it("brings the find bar back when Documents closes", async () => {
      const user = userEvent.setup();
      renderVault({ historyProbe: true, models: [aModelListItem({ name: "Benchy" })] });
      await within(screen.getByRole("main")).findByText("Benchy");
      await user.keyboard("{Control>}f{/Control}");
      expect(findField()).toBeVisible();

      await user.click(screen.getByRole("button", { name: "Open documents location" }));
      await screen.findByRole("heading", { name: "Documents" });
      expect(findField()).toBeNull();
      await user.click(screen.getByRole("button", { name: "History back" }));

      await waitFor(() => expect(findField()).toBeVisible());
    });

    it("keeps an unfinished folder name across Documents", async () => {
      const user = userEvent.setup();
      renderVault({ historyProbe: true, models: [aModelListItem({ name: "Benchy" })] });
      await within(screen.getByRole("main")).findByText("Benchy");
      await user.click(
        within(screen.getByRole("main")).getByRole("button", { name: "New collection" }),
      );
      await user.type(within(await screen.findByRole("dialog")).getByRole("textbox"), "Half");

      fireEvent.click(screen.getByText("Open documents location"));

      await screen.findByRole("heading", { name: "Documents", hidden: true });
      expect(screen.getByDisplayValue("Half")).toBeInTheDocument();
    });

    it("starts a new saved view without the name of a cancelled one", async () => {
      const user = userEvent.setup();
      renderVault({ models: [aModelListItem({ name: "Benchy" })] });
      await within(screen.getByRole("main")).findByText("Benchy");
      await user.click(screen.getByRole("button", { name: /Saved views/ }));
      await user.click(await screen.findByRole("button", { name: /Save current view/ }));
      await user.type(screen.getByRole("textbox", { name: "View name" }), "Dropped");
      await user.click(screen.getByRole("button", { name: "Cancel" }));

      await user.click(screen.getByRole("button", { name: /Saved views/ }));
      await user.click(await screen.findByRole("button", { name: /Save current view/ }));

      expect(screen.getByRole("textbox", { name: "View name" })).toHaveValue("");
    });

    it("keeps an applied view chosen while its filters change", async () => {
      const user = userEvent.setup();
      renderVault({
        models: [aModelListItem({ name: "Benchy" })],
        routes: { "GET /api/v1/saved-views": json([aSavedView()]) },
      });
      await within(screen.getByRole("main")).findByText("Benchy");
      await user.click(screen.getByRole("button", { name: /Saved views/ }));
      await user.click(await screen.findByRole("button", { name: "PETG only" }));
      expect(screen.queryByLabelText("Modified saved view")).toBeNull();

      await user.click(screen.getByRole("radio", { name: /^Ready/ }));

      expect(
        await screen.findByRole("button", { name: /PETG only.*Modified saved view/ }),
      ).toBeVisible();
    });
  });

  describe("a command keeps to the folder and selection it started from", () => {
    const FOLDERS = [
      aCollection({ id: 1, name: "Parts", path: "parts" }),
      aCollection({ id: 2, name: "Tools", slug: "tools", path: "tools" }),
    ];
    async function openTools(user: ReturnType<typeof userEvent.setup>) {
      await user.click(
        await within(screen.getByRole("complementary")).findByRole("treeitem", { name: "Tools" }),
      );
      expect(await pageHeading("Tools")).toBeVisible();
    }

    it("stops deleting sets once another folder opens", async () => {
      const first = Promise.withResolvers<Response>();
      const app = renderVault({
        collections: FOLDERS,
        multipartModels: [aMultipartSet(), aMultipartSet({ id: 41, name: "Second set" })],
        routes: {
          "DELETE /api/v1/multipart-models/40": () => first.promise,
          "DELETE /api/v1/multipart-models/41": json(null, 204),
        },
      });
      fireEvent.click(await screen.findByRole("checkbox", { name: "Select Dragon figure" }));
      fireEvent.click(screen.getByRole("checkbox", { name: "Select Second set" }));
      fireEvent.click(await screen.findByRole("button", { name: "Delete" }, { timeout: 10_000 }));
      fireEvent.click(
        await within(await screen.findByRole("dialog")).findByRole("button", { name: "Delete" }),
      );
      await waitFor(() => expect(app.requestsWithMethod("DELETE")).toHaveLength(1));
      fireEvent.click(
        within(screen.getByRole("complementary", { hidden: true })).getByRole("treeitem", {
          name: "Tools",
          hidden: true,
        }),
      );
      await screen.findByRole("heading", { name: "Tools", level: 1, hidden: true });

      await act(async () => {
        first.resolve(json(null, 204));
        await first.promise;
      });
      await act(() => new Promise((resolve) => setTimeout(resolve, 50)));

      expect(app.requestsWithMethod("DELETE").map((call) => call.url)).toEqual([
        "/api/v1/multipart-models/40",
      ]);
    });

    it("drops a slow select-all answer once another folder opens", async () => {
      const user = userEvent.setup();
      const slow = Promise.withResolvers<Response>();
      renderVault({
        collections: FOLDERS,
        models: [aModelListItem({ id: 1, name: "Benchy" })],
        routes: { "GET /api/v1/models/browse/selection": () => slow.promise },
      });
      await within(screen.getByRole("main")).findByText("Benchy");
      await waitForLibraryActions();
      await user.keyboard("s");
      await user.click(screen.getByRole("button", { name: /Select all matching items/ }));
      await openTools(user);

      await act(async () => {
        slow.resolve(json(aLibrarySelectionPage([aModelListItem({ id: 1, name: "Benchy" })])));
        await slow.promise;
      });
      await act(() => new Promise((resolve) => setTimeout(resolve, 50)));

      expect(screen.queryAllByText("1 selected")).toHaveLength(0);
      expect(screen.queryByText("1 matching items selected")).toBeNull();
    });

    it("leaves the selection behind when a saved view applies", async () => {
      const user = userEvent.setup();
      renderVault({
        models: [aModelListItem({ name: "Benchy" })],
        routes: {
          "GET /api/v1/saved-views": json([
            aSavedView({ filters: { ...EMPTY_VIEW_FILTERS, material_type: ["PLA"] } }),
          ]),
        },
      });
      await user.click(await screen.findByRole("checkbox", { name: "Select Benchy" }));
      await user.click(screen.getByRole("button", { name: /Saved views/ }));

      await user.click(await screen.findByRole("button", { name: "PETG only" }));

      await waitFor(() => expect(screen.queryAllByText("1 selected")).toHaveLength(0));
    });

    it("leaves the selection behind when every filter is cleared", async () => {
      const user = userEvent.setup();
      renderVault({
        at: "/?material_type=PLA",
        models: [aModelListItem({ name: "Benchy" })],
      });
      await user.click(await screen.findByRole("checkbox", { name: "Select Benchy" }));

      await user.click(await screen.findByRole("button", { name: "Clear all" }));

      await waitFor(() => expect(screen.queryAllByText("1 selected")).toHaveLength(0));
    });

    it("forgets the folder of a dismissed drop before the next upload", async () => {
      const user = userEvent.setup();
      renderVault({ collections: FOLDERS, models: [aModelListItem({ name: "Benchy" })] });
      await screen.findByRole("checkbox", { name: "Select folder Parts" });
      fireEvent.drop(document.querySelector('main [data-collection-path="parts"]')!, {
        dataTransfer: {
          types: ["Files"],
          files: [new File(["x"], "cube.stl")],
          items: [],
          dropEffect: "none",
        },
      });
      const picker = () => screen.findByRole("button", { name: "Collection" }, { timeout: 10_000 });
      const dropped = await picker();
      await waitFor(() => expect(dropped).toHaveTextContent("Parts"));
      await user.keyboard("{Escape}");
      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

      await user.click(uploadButton());

      expect(await picker()).not.toHaveTextContent("Parts");
    });

    it("retires an interrupted batch review when another folder opens", async () => {
      const user = userEvent.setup();
      renderVault({
        collections: FOLDERS,
        models: [aModelListItem({ id: 1, name: "Benchy" })],
        tags: [aTag()],
        routes: { "POST /api/v1/models/batch/tags": json({ detail: "unavailable" }, 503) },
      });
      await user.click(await screen.findByRole("checkbox", { name: "Select Benchy" }));
      await user.click(await screen.findByRole("button", { name: "Tag" }));
      const editor = await screen.findByRole("dialog");
      await user.type(within(editor).getAllByRole("combobox")[0], "functional{Enter}");
      await user.click(within(editor).getByRole("button", { name: /Apply/ }));
      await screen.findByRole("dialog", { name: "Batch needs review" });

      fireEvent.click(
        within(screen.getByRole("complementary", { hidden: true })).getByRole("treeitem", {
          name: "Tools",
          hidden: true,
        }),
      );

      expect(await pageHeading("Tools")).toBeVisible();
      expect(screen.queryByRole("dialog", { name: "Batch needs review" })).toBeNull();
    });

    it("creates nothing while the open folder is still unknown", async () => {
      const user = userEvent.setup();
      const lookup = Promise.withResolvers<Response>();
      const app = renderVault({
        historyProbe: true,
        models: [aModelListItem({ name: "Benchy" })],
        routes: { "GET /api/v1/collections/lookup": () => lookup.promise },
      });
      await within(screen.getByRole("main")).findByText("Benchy");
      await user.click(
        within(screen.getByRole("main")).getByRole("button", { name: "New collection" }),
      );
      const name = within(await screen.findByRole("dialog")).getByRole("textbox");
      await user.type(name, "Stray");
      fireEvent.click(screen.getByText("Open missing collection"));
      await waitFor(() =>
        expect(screen.getByTestId("vault-location")).toHaveTextContent("c=missing"),
      );

      fireEvent.submit(name.closest("form")!);
      await act(() => new Promise((resolve) => setTimeout(resolve, 50)));

      expect(app.requestsWithMethod("POST").filter((c) => c.url.endsWith("/collections"))).toEqual(
        [],
      );
      expect(screen.getByDisplayValue("Stray")).toBeInTheDocument();
    });

    it("locks the batch tools while a batch is being written", async () => {
      const slow = Promise.withResolvers<Response>();
      const app = renderVault({
        models: [aModelListItem({ id: 1, name: "Benchy" })],
        routes: { "POST /api/v1/models/batch/delete": () => slow.promise },
      });
      fireEvent.click(await screen.findByRole("checkbox", { name: "Select Benchy" }));
      const remove = await screen.findByRole("button", { name: "Delete" }, { timeout: 10_000 });
      fireEvent.click(remove);
      fireEvent.click(
        await within(await screen.findByRole("dialog")).findByRole("button", {
          name: /Delete|Move to trash/,
        }),
      );

      await waitFor(() =>
        expect(app.requestsWithMethod("POST").some((c) => c.url.endsWith("/batch/delete"))).toBe(
          true,
        ),
      );
      expect(remove).toBeDisabled();

      slow.resolve(json({ succeeded_ids: [1], succeeded_count: 1, failed: [], failed_count: 0 }));
      await waitFor(() => expect(screen.queryAllByText("1 selected")).toHaveLength(0));
    });

    it("keeps a folder selected when its batch rename is refused", async () => {
      const user = userEvent.setup();
      renderVault({
        collections: FOLDERS,
        routes: {
          "PATCH /api/v1/collections/1": json({ detail: "edit_conflict" }, 412),
        },
      });
      await user.click(await screen.findByRole("checkbox", { name: "Select folder Parts" }));
      await user.click(await screen.findByRole("button", { name: /Rename$/ }, { timeout: 10_000 }));
      const dialog = await screen.findByRole("dialog");
      await user.type(within(dialog).getByRole("textbox"), " bin");
      await user.click(within(dialog).getByRole("button", { name: /Rename/ }));

      await waitFor(() =>
        expect(
          screen.getByRole("checkbox", { name: "Select folder Parts", hidden: true }),
        ).toBeEnabled(),
      );
      await act(() => new Promise((resolve) => setTimeout(resolve, 50)));
      expect(
        screen.getByRole("checkbox", { name: "Select folder Parts", hidden: true }),
      ).toBeChecked();
      expect(screen.getByDisplayValue("Parts bin")).toBeInTheDocument();
    });

    it("writes with the version of the Model that was picked", async () => {
      const user = userEvent.setup();
      let version = 1;
      const app = renderVault({
        tags: [aTag()],
        routes: {
          "GET /api/v1/models/browse": () =>
            json({
              items: [
                {
                  kind: "model",
                  model: aModelListItem({
                    id: 1,
                    name: version === 1 ? "Benchy" : "Benchy edited",
                    edit_version: version,
                  }),
                },
              ],
              total: 1,
              next_cursor: null,
              browse_revision: "r1",
              authorization_revision: "a1",
              geometry_revision: null,
            }),
          "POST /api/v1/models/batch/tags": json({ detail: "unavailable" }, 503),
        },
      });
      await user.click(await screen.findByRole("checkbox", { name: "Select Benchy" }));
      version = 2;
      await act(async () => {
        await app.client.refetchQueries({ queryKey: queryKeys.models });
      });
      expect(await screen.findByRole("checkbox", { name: "Select Benchy edited" })).toBeChecked();
      await user.click(await screen.findByRole("button", { name: "Tag" }, { timeout: 10_000 }));
      const editor = await screen.findByRole("dialog");
      await user.type(within(editor).getAllByRole("combobox")[0], "functional{Enter}");
      await user.click(within(editor).getByRole("button", { name: /Apply/ }));

      await waitFor(() =>
        expect(app.requestsWithMethod("POST").some((c) => c.url.endsWith("/batch/tags"))).toBe(
          true,
        ),
      );
      const sent = app.requestsWithMethod("POST").find((c) => c.url.endsWith("/batch/tags"));
      expect(JSON.parse(sent?.body ?? "{}").expected_versions["1"].edit_version).toBe(1);
    });

    it("ignores dropped files without a folder to upload into", async () => {
      renderVault({
        auth: memberSession(),
        collections: [aCollection({ effective_role: "view" })],
        models: [aModelListItem({ name: "Benchy" })],
      });
      const card = await within(screen.getByRole("main")).findByText("Benchy");
      expect(await screen.findByText("View only")).toBeVisible();

      fireEvent.drop(card, {
        dataTransfer: {
          types: ["Files"],
          files: [new File(["x"], "cube.stl")],
          items: [],
          dropEffect: "none",
        },
      });
      await act(() => new Promise((resolve) => setTimeout(resolve, 50)));

      expect(screen.queryByRole("dialog")).toBeNull();
    });
  });

  it("returns focus to the control that opened the toolbar menu from the keyboard", async () => {
    const user = userEvent.setup();
    renderVault({ models: [aModelListItem({ name: "Benchy" })] });
    await within(screen.getByRole("main")).findByText("Benchy");
    const sort = sortButton();
    act(() => sort.focus());

    await user.keyboard("{Shift>}{F10}{/Shift}");
    expect(await screen.findByRole("menu")).toBeVisible();
    await user.keyboard("{Escape}");

    await waitFor(() => expect(sort).toHaveFocus());
  });

  it("uploads into the folder card that receives the files", async () => {
    renderVault({ collections: [aCollection()], models: [aModelListItem({ name: "Benchy" })] });
    await screen.findByRole("checkbox", { name: "Select folder Parts" });
    const folder = document.querySelector('main [data-collection-path="parts"]')!;

    fireEvent.drop(folder, {
      dataTransfer: {
        types: ["Files"],
        files: [new File(["x"], "cube.stl")],
        items: [],
        dropEffect: "none",
      },
    });

    const picker = await screen.findByRole("button", { name: "Collection" }, { timeout: 10_000 });
    await waitFor(() => expect(picker).toHaveTextContent("Parts"));
  });
});

describe("OpenDesign Library strip", () => {
  it("filters revisions through an authoritative status shortcut", async () => {
    const user = userEvent.setup();
    const app = renderVault({
      models: [aModelListItem({ name: "Status shortcut Model" })],
      routes: {
        "GET /api/v1/models/facets": json({
          ...EMPTY_FACETS,
          revision_status: [{ value: "known_good", count: 6 }],
        }),
      },
    });
    await user.click(await screen.findByRole("radio", { name: /^Ready/ }));
    await waitFor(() =>
      expect(lastModelsQuery(app.requests).getAll("revision_status")).toEqual(["known_good"]),
    );
  });
  it("clears the revision shortcut while retaining another filter", async () => {
    const user = userEvent.setup();
    const app = renderVault({
      at: "/?revision_status=needs_test&tag=Workshop",
      models: [aModelListItem({ name: "Retained tag Model" })],
    });
    await screen.findByText("Retained tag Model");
    await user.click(screen.getByRole("radio", { name: /^All(?: \d+)?$/ }));
    await waitFor(() =>
      expect(lastModelsQuery(app.requests).getAll("revision_status")).toEqual([]),
    );
    expect(lastModelsQuery(app.requests).getAll("tag")).toEqual(["Workshop"]);
  });
  it("shows only gallery actions in the More menu", async () => {
    const user = userEvent.setup();
    renderVault({ models: [aModelListItem({ name: "Gallery model" })] });
    await screen.findByText("Gallery model");
    await user.click(within(screen.getByRole("main")).getByRole("button", { name: /^More$/ }));
    const menu = within(screen.getByRole("menu"));

    expect(menu.getByRole("menuitem", { name: "Similar models" })).toBeVisible();
    expect(menu.getByRole("menuitem", { name: "Documents" })).toBeVisible();
    expect(menu.queryByRole("menuitem", { name: "Display" })).not.toBeInTheDocument();
    expect(menu.queryByRole("menuitem", { name: /Saved views/ })).not.toBeInTheDocument();
    expect(menu.queryByRole("menuitemcheckbox", { name: "Favorites" })).not.toBeInTheDocument();
  });
});
