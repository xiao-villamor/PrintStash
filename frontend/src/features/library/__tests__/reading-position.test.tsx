/** A Library history entry owns its nested reading offsets for one session. */
import "@testing-library/jest-dom/vitest";
import { useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { useLocation } from "@tanstack/react-router";
import { Link } from "@/lib/link";
import { useRouter } from "@/lib/navigation";
import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { clearLogin } from "@/lib/auth-store";
import { json, renderApp } from "@/test-support/render";
import {
  acknowledgeFavoriteRemoval,
  useLibraryEntry,
  type LibraryLayout,
} from "../navigation-state";
import { getSessionVersion } from "@/lib/session-transport";
import { libraryReadingSelector, useLibraryReadingPosition } from "../reading-position";
import { useCollectionChildren } from "@/lib/queries";
import { queryKeys } from "@/lib/query-client";
import { aCollectionNode } from "@/test-support/factories";

function Library({ layout }: { layout: LibraryLayout }) {
  const entry = useLibraryEntry("/?type=all", true);
  const main = useRef<HTMLElement>(null);
  const list = useRef<HTMLDivElement>(null);
  useLibraryReadingPosition(entry, layout, main, list, true, {
    ready: true,
    models: { count: 1, more: false, pending: false, failed: false, next: () => {} },
    folders: { count: 1, more: false, pending: false, failed: false, next: () => {} },
  });
  return (
    <main ref={main} aria-label="Library">
      <div ref={list} role="region" aria-label="Rows">
        <Link href="/detail">Open Model</Link>
      </div>
    </main>
  );
}
function PagedLibrary() {
  const entry = useLibraryEntry("/?type=all", true);
  const main = useRef<HTMLElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const [pages, setPages] = useState(1);
  useLibraryReadingPosition(entry, "grid", main, list, true, {
    ready: true,
    models: { count: pages, more: true, pending: false, failed: false, next: () => {} },
    folders: { count: 1, more: false, pending: false, failed: false, next: () => {} },
  });
  return (
    <>
      {/* Outside main: a click inside it is an anchor capture of its own. */}
      <button onClick={() => setPages((count) => count + 1)}>Load more</button>
      <main ref={main} aria-label="Library">
        <div ref={list} role="region" aria-label="Rows" />
      </main>
    </>
  );
}
function Detail() {
  const navigate = useRouter();
  return <button onClick={() => navigate.back()}>Back</button>;
}
function Browser({ layout = "grid" }: { layout?: LibraryLayout }) {
  const location = useLocation();
  return location.pathname === "/detail" ? <Detail /> : <Library layout={layout} />;
}
function FolderBrowser() {
  const location = useLocation();
  return location.pathname === "/detail" ? <Detail /> : <FolderLibrary />;
}

describe("Library reading position", () => {
  it.each(["grid", "list"] as const)("restores a cached %s entry's own containers", (layout) => {
    renderApp(<Browser layout={layout} />);
    const main = screen.getByRole("main");
    const list = screen.getByRole("region", { name: "Rows" });
    main.scrollTop = 240;
    list.scrollTop = 510;
    fireEvent.scroll(list);
    fireEvent.click(screen.getByRole("link", { name: "Open Model" }));
    fireEvent.click(screen.getByRole("button", { name: "Back" }));
    expect(screen.getByRole("main").scrollTop).toBe(240);
    expect(screen.getByRole("region", { name: "Rows" }).scrollTop).toBe(510);
  });

  it.each(["grid", "list"] as const)(
    "captures %s offsets when leaving before scroll notification",
    (layout) => {
      renderApp(
        <>
          <Link href="/detail">Other page</Link>
          <Browser layout={layout} />
        </>,
      );
      const main = screen.getByRole("main");
      const list = screen.getByRole("region", { name: "Rows" });
      main.scrollTop = 240;
      list.scrollTop = 510;
      // Navigation can retire the view before its queued scroll notification.
      fireEvent.click(screen.getByRole("link", { name: "Other page" }));
      fireEvent.click(screen.getByRole("button", { name: "Back" }));
      expect(screen.getByRole("main").scrollTop).toBe(240);
      expect(screen.getByRole("region", { name: "Rows" }).scrollTop).toBe(510);
    },
  );

  it("does not scan for an anchor when a page is appended", () => {
    renderApp(<PagedLibrary />);
    const main = screen.getByRole("main");
    main.scrollTop = 240;
    fireEvent.scroll(main);
    const scan = vi.spyOn(main, "querySelectorAll");

    fireEvent.click(screen.getByRole("button", { name: "Load more" }));
    fireEvent.click(screen.getByRole("button", { name: "Load more" }));

    expect(scan).not.toHaveBeenCalledWith(libraryReadingSelector());
    scan.mockRestore();
  });

  it("rejects late scroll writes from a retired private view", () => {
    renderApp(<Browser />);
    const main = screen.getByRole("main");
    main.scrollTop = 240;
    fireEvent.scroll(main);
    act(() => clearLogin());
    main.scrollTop = 900;
    fireEvent.scroll(main);
    fireEvent.click(screen.getByRole("link", { name: "Open Model" }));
    fireEvent.click(screen.getByRole("button", { name: "Back" }));
    expect(screen.getByRole("main").scrollTop).toBe(0);
    expect(screen.getByRole("region", { name: "Rows" }).scrollTop).toBe(0);
  });
});

function FolderLibrary() {
  const query = useCollectionChildren(null);
  const ready = query.data !== undefined;
  const entry = useLibraryEntry("/?type=all", ready);
  const main = useRef<HTMLElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const { status } = useLibraryReadingPosition(entry, "grid", main, list, ready, {
    ready,
    models: { count: 1, more: false, pending: false, failed: false, next: () => {} },
    folders: {
      count: query.data?.pages.length ?? 0,
      more: query.hasNextPage ?? false,
      pending: query.isFetching,
      failed: query.isError,
      next: () => void query.fetchNextPage({ cancelRefetch: false }),
    },
  });
  return (
    <main ref={main}>
      <output>{status}</output>
      {query.data?.pages
        .flatMap((page) => page.items)
        .map((folder) => (
          <p key={folder.id}>{folder.name}</p>
        ))}
      <button disabled={!query.hasNextPage} onClick={() => void query.fetchNextPage()}>
        More folders
      </button>
      <Link href="/detail">Open Model</Link>
    </main>
  );
}

it.each([false, true])(
  "bounds folder reconstruction after eviction (failure=%s)",
  async (failed) => {
    let returning = false;
    const app = renderApp(<FolderBrowser />, {
      routes: {
        "GET /api/v1/collections/children": (url) => {
          const cursor = new URL(url, "http://test").searchParams.get("cursor");
          if (returning && cursor && failed)
            return json({ detail: "browse_refresh_required" }, 409);
          return json({
            items: [
              aCollectionNode({
                id: cursor ? 2 : 1,
                name: cursor ? "Recovered folder" : "First folder",
              }),
            ],
            next_cursor: cursor ? "unvisited" : "second",
          });
        },
      },
    });
    await screen.findByText("First folder");
    fireEvent.click(screen.getByRole("button", { name: "More folders" }));
    await screen.findByText("Recovered folder");
    fireEvent.click(screen.getByRole("link", { name: "Open Model" }));
    app.client.removeQueries({ queryKey: queryKeys.collectionChildren(null), exact: true });
    returning = true;
    fireEvent.click(screen.getByRole("button", { name: "Back" }));
    if (failed) await screen.findByText("reset");
    else await screen.findByText("Recovered folder");
    await waitFor(() => expect(app.client.isFetching()).toBe(0));
    const requests = app.requests().filter((request) => request.url.includes("cursor="));
    expect(requests).toHaveLength(2);
    expect(requests.every((request) => request.url.includes("cursor=second"))).toBe(true);
  },
);

function RefreshLibrary({ replace }: { replace: () => Promise<void> }) {
  const location = useLocation();
  const entry = useLibraryEntry(location.pathname, true);
  const [layout, setLayout] = useState<LibraryLayout>("grid");
  const [pages, setPages] = useState(2);
  const [failed, setFailed] = useState(false);
  const main = useRef<HTMLElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const reading = useLibraryReadingPosition(entry, layout, main, list, true, {
    ready: !failed,
    models: {
      count: pages,
      more: true,
      pending: false,
      failed: false,
      next: () => setPages((count) => count + 1),
    },
    folders: { count: 1, more: false, pending: false, failed: false, next: () => {} },
  });
  return (
    <main ref={main}>
      <output aria-label="Reading status">{reading.status}</output>
      <output aria-label="Loaded pages">{pages}</output>
      <button
        onClick={() =>
          void reading
            .refresh(async () => {
              setPages(1);
              await replace();
            })
            .catch(() => setFailed(true))
        }
      >
        Refresh
      </button>
      <button onClick={() => setLayout("list")}>List layout</button>
      <Link href="/another">Another Library</Link>
    </main>
  );
}

describe("Explicit Library refresh", () => {
  it.each([
    {
      label: "navigation retires its entry",
      retire: () => fireEvent.click(screen.getByRole("link", { name: "Another Library" })),
    },
    { label: "session retirement", retire: () => act(() => clearLogin()) },
    {
      label: "layout change",
      retire: () => fireEvent.click(screen.getByRole("button", { name: "List layout" })),
    },
  ])("ignores refresh restoration after $label", async ({ retire }) => {
    const response = Promise.withResolvers<void>();
    renderApp(<RefreshLibrary replace={() => response.promise} />);
    const main = screen.getByRole("main");
    main.scrollTop = 240;
    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    expect(screen.getByLabelText("Reading status")).toHaveTextContent("restoring");
    retire();
    main.scrollTop = 35;
    await act(async () => response.resolve());
    expect(screen.getByLabelText("Reading status")).toHaveTextContent("ready");
    expect(screen.getByLabelText("Loaded pages")).toHaveTextContent("1");
    expect(main.scrollTop).toBe(35);
  });

  it("ignores completion of a superseded refresh", async () => {
    const first = Promise.withResolvers<void>();
    const latest = Promise.withResolvers<void>();
    let next = first.promise;
    renderApp(<RefreshLibrary replace={() => next} />);
    const main = screen.getByRole("main");
    main.scrollTop = 240;
    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    main.scrollTop = 80;
    next = latest.promise;
    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    main.scrollTop = 0;
    await act(async () => first.resolve());
    expect(screen.getByLabelText("Reading status")).toHaveTextContent("restoring");
    expect(main.scrollTop).toBe(0);
    expect(screen.getByLabelText("Loaded pages")).toHaveTextContent("1");
    await act(async () => latest.resolve());
    expect(screen.getByLabelText("Reading status")).toHaveTextContent("ready");
    expect(main.scrollTop).toBe(80);
    expect(screen.getByLabelText("Loaded pages")).toHaveTextContent("1");
  });

  it("keeps the place a reader scrolled to while the pages were replaced", async () => {
    const response = Promise.withResolvers<void>();
    renderApp(<RefreshLibrary replace={() => response.promise} />);
    const main = screen.getByRole("main");
    main.scrollTop = 240;
    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));

    // The displayed pages stay mounted during the re-read; the reader moves on.
    fireEvent.wheel(main, { deltaY: 400 });
    main.scrollTop = 640;
    await act(async () => response.resolve());

    expect(screen.getByLabelText("Reading status")).toHaveTextContent("ready");
    expect(main.scrollTop).toBe(640);
  });

  it("resets reading position when refresh replacement rejects", async () => {
    const response = Promise.withResolvers<void>();
    renderApp(<RefreshLibrary replace={() => response.promise} />);
    const main = screen.getByRole("main");
    main.scrollTop = 240;
    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    await act(async () => response.reject(new Error("replacement unavailable")));
    expect(screen.getByLabelText("Reading status")).toHaveTextContent("reset");
    expect(main.scrollTop).toBe(0);
    expect(screen.getByLabelText("Loaded pages")).toHaveTextContent("1");
  });
});

function FavoriteRemoval({
  confirmed,
  displayed,
  duplicateLink = false,
  portaled = false,
}: {
  confirmed: Promise<void>;
  displayed: Promise<void>;
  duplicateLink?: boolean;
  portaled?: boolean;
}) {
  const entry = useLibraryEntry("/?favorites=true", true);
  const main = useRef<HTMLElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const [phase, setPhase] = useState("pending");
  const [removed, setRemoved] = useState(false);
  useLibraryReadingPosition(entry, "grid", main, list, true, {
    ready: true,
    models: { count: 1, more: false, pending: false, failed: false, next: () => {} },
    folders: { count: 1, more: false, pending: false, failed: false, next: () => {} },
  });
  async function remove() {
    const session = getSessionVersion();
    await confirmed;
    acknowledgeFavoriteRemoval("/models/2", session);
    setPhase("acknowledged");
    await displayed;
    setRemoved(true);
  }
  const unstar = <button onClick={() => void remove()}>Unstar</button>;
  return (
    <main ref={main}>
      <output>{phase}</output>
      <article>
        <a href="/models/1" data-library-entry="/models/1">
          Earlier
        </a>
      </article>
      {!removed && (
        <article>
          <a href="/models/2" data-library-entry="/models/2">
            Removed
          </a>
          {duplicateLink && (
            <a href="/models/2" data-library-entry="/models/2">
              Open removed
            </a>
          )}
          {portaled ? createPortal(unstar, document.body) : unstar}
        </article>
      )}
      <article>
        <a href="/models/3" data-library-entry="/models/3">
          Neighbor
        </a>
      </article>
    </main>
  );
}

describe("Confirmed favorite reading position", () => {
  afterEach(() => vi.restoreAllMocks());
  it.each([
    { label: "active", retire: false, queuedScroll: false, duplicateLink: false, expected: 0 },
    {
      label: "card with a portaled context menu",
      retire: false,
      queuedScroll: false,
      duplicateLink: false,
      portaled: true,
      expected: 0,
    },
    {
      label: "card with a second Open link",
      retire: false,
      queuedScroll: false,
      duplicateLink: true,
      expected: 0,
    },
    {
      label: "active with queued scroll",
      retire: false,
      queuedScroll: true,
      duplicateLink: false,
      expected: 0,
    },
    { label: "retired", retire: true, queuedScroll: false, duplicateLink: false, expected: 100 },
  ])(
    "applies the promoted anchor only for the $label session after DOM removal",
    async ({ retire, queuedScroll, duplicateLink, portaled, expected }) => {
      const confirmed = Promise.withResolvers<void>();
      const displayed = Promise.withResolvers<void>();
      renderApp(
        <FavoriteRemoval
          confirmed={confirmed.promise}
          displayed={displayed.promise}
          duplicateLink={duplicateLink}
          portaled={portaled}
        />,
      );
      const main = screen.getByRole("main");
      const earlier = screen.getByRole("link", { name: "Earlier" });
      const removed = screen.getByRole("link", { name: "Removed" });
      const neighbor = screen.getByRole("link", { name: "Neighbor" });
      vi.spyOn(main, "getBoundingClientRect").mockImplementation(() => new DOMRect(0, 0, 100, 500));
      vi.spyOn(earlier, "getBoundingClientRect").mockImplementation(
        () => new DOMRect(0, 100 - main.scrollTop, 100, 100),
      );
      vi.spyOn(removed, "getBoundingClientRect").mockImplementation(
        () => new DOMRect(0, 200 - main.scrollTop, 100, 100),
      );
      vi.spyOn(neighbor, "getBoundingClientRect").mockImplementation(
        () => new DOMRect(0, (removed.isConnected ? 300 : 200) - main.scrollTop, 100, 100),
      );
      main.scrollTop = 100;
      fireEvent.scroll(main);
      if (portaled) fireEvent.contextMenu(removed);
      fireEvent.click(screen.getByRole("button", { name: "Unstar" }));
      if (retire) act(() => clearLogin());
      await act(async () => confirmed.resolve());
      expect(screen.getByText("acknowledged")).toBeVisible();
      expect(removed).toBeInTheDocument();
      expect(main.scrollTop).toBe(100);
      if (queuedScroll) fireEvent.scroll(main);
      await act(async () => displayed.resolve());
      expect(screen.queryByRole("link", { name: "Removed" })).toBeNull();
      expect(main.scrollTop).toBe(expected);
      expect(neighbor.getBoundingClientRect().top).toBe(200 - expected);
    },
  );
});

function HistoryLibrary({
  layout,
  anchorVisible,
  externalOpening = false,
  onPrepared,
}: {
  layout: LibraryLayout;
  anchorVisible: boolean;
  externalOpening?: boolean;
  onPrepared?: () => void;
}) {
  const entry = useLibraryEntry("/?type=all", true);
  const main = useRef<HTMLElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const reading = useLibraryReadingPosition(entry, layout, main, list, true, {
    ready: true,
    models: { count: 1, more: false, pending: false, failed: false, next: () => {} },
    folders: { count: 1, more: false, pending: false, failed: false, next: () => {} },
  });
  const neighbor = (
    <Link href="/detail" data-library-entry="/models/2">
      Neighbor
    </Link>
  );
  return (
    <>
      {externalOpening && (
        <Link
          href="/detail"
          onClick={() => {
            reading.rememberAnchor("/models/1");
            onPrepared?.();
          }}
        >
          Open selected Model
        </Link>
      )}
      <main ref={main} aria-label="Library">
        <output aria-label="Reading status">{reading.status}</output>
        {externalOpening && neighbor}
        {anchorVisible && (
          <Link href="/detail" data-library-entry="/models/1">
            Reading anchor
          </Link>
        )}
        {!externalOpening && neighbor}
      </main>
    </>
  );
}

function HistoryBrowser({
  layout,
  externalOpening = false,
  onPrepared,
}: {
  layout: LibraryLayout;
  externalOpening?: boolean;
  onPrepared?: () => void;
}) {
  const location = useLocation();
  const navigate = useRouter();
  const [anchorVisible, setAnchorVisible] = useState(true);
  return (
    <>
      <button onClick={() => navigate.back()}>History Back</button>
      <button onClick={() => navigate.forward()}>History Forward</button>
      <button onClick={() => setAnchorVisible(false)}>Remove anchor</button>
      {location.pathname === "/detail" ? (
        <p>Model detail</p>
      ) : (
        <HistoryLibrary
          layout={layout}
          anchorVisible={anchorVisible}
          externalOpening={externalOpening}
          onPrepared={onPrepared}
        />
      )}
    </>
  );
}

function installReadingGeometry(header: { height: number }) {
  vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(
    function (this: HTMLElement) {
      if (!this.hasAttribute("data-library-entry") && !this.hasAttribute("data-library-anchor"))
        return new DOMRect(0, 0, 300, 500);
      const main = this.closest("main");
      if (!main) throw new Error("Reading geometry requires a Library container");
      const top = this.dataset.libraryEntry === "/models/2" ? 450 : 300;
      return new DOMRect(0, top + header.height - main.scrollTop, 300, 100);
    },
  );
}

describe("History departure reading anchor", () => {
  beforeEach(() => clearLogin());
  afterEach(() => vi.restoreAllMocks());

  it.each(["grid", "list"] as const)(
    "records a visible %s anchor on history departure after a layout shift",
    (layout) => {
      const header = { height: 0 };
      installReadingGeometry(header);
      renderApp(<HistoryBrowser layout={layout} />);
      const main = screen.getByRole("main");
      main.scrollTop = 200;
      fireEvent.scroll(main);
      fireEvent.click(screen.getByRole("link", { name: "Reading anchor" }));
      fireEvent.click(screen.getByRole("button", { name: "History Back" }));
      expect(screen.getByRole("link", { name: "Reading anchor" }).getBoundingClientRect().top).toBe(
        100,
      );

      header.height = 102;
      screen.getByRole("main").scrollTop = 302;
      fireEvent.scroll(screen.getByRole("main"));
      fireEvent.click(screen.getByRole("button", { name: "History Forward" }));
      header.height = 0;
      fireEvent.click(screen.getByRole("button", { name: "History Back" }));

      expect(screen.getByRole("link", { name: "Reading anchor" }).getBoundingClientRect().top).toBe(
        100,
      );
    },
  );

  it("preserves the prepared offset when the departing layout changes", () => {
    const header = { height: 0 };
    installReadingGeometry(header);
    renderApp(
      <HistoryBrowser
        layout="grid"
        externalOpening
        onPrepared={() => {
          header.height = 84;
        }}
      />,
    );
    screen.getByRole("main").scrollTop = 200;
    fireEvent.scroll(screen.getByRole("main"));
    fireEvent.click(screen.getByRole("link", { name: "Open selected Model" }));
    header.height = 0;
    fireEvent.click(screen.getByRole("button", { name: "History Back" }));
    expect(screen.getByRole("link", { name: "Reading anchor" }).getBoundingClientRect().top).toBe(
      100,
    );
  });

  it("retains the restored anchor through its queued scroll notification", () => {
    const header = { height: 0 };
    installReadingGeometry(header);
    renderApp(<HistoryBrowser layout="grid" externalOpening />);
    screen.getByRole("main").scrollTop = 200;
    fireEvent.scroll(screen.getByRole("main"));
    fireEvent.click(screen.getByRole("link", { name: "Open selected Model" }));
    header.height = 160;
    fireEvent.click(screen.getByRole("button", { name: "History Back" }));
    expect(screen.getByRole("main").scrollTop).toBe(360);
    fireEvent.scroll(screen.getByRole("main"));
    fireEvent.click(screen.getByRole("button", { name: "History Forward" }));
    fireEvent.click(screen.getByRole("button", { name: "Remove anchor" }));
    fireEvent.click(screen.getByRole("button", { name: "History Back" }));
    expect(screen.getByLabelText("Reading status")).toHaveTextContent("reset");
  });

  it("retains the selected anchor when opening outside the reading surface", () => {
    installReadingGeometry({ height: 0 });
    renderApp(<HistoryBrowser layout="grid" externalOpening />);
    const main = screen.getByRole("main");
    main.scrollTop = 200;
    fireEvent.scroll(main);
    fireEvent.click(screen.getByRole("link", { name: "Open selected Model" }));
    fireEvent.click(screen.getByRole("button", { name: "Remove anchor" }));
    fireEvent.click(screen.getByRole("button", { name: "History Back" }));
    expect(screen.getByLabelText("Reading status")).toHaveTextContent("reset");
    expect(screen.getByRole("main").scrollTop).toBe(0);
  });

  it("resets when the selected history anchor is missing", () => {
    installReadingGeometry({ height: 0 });
    renderApp(<HistoryBrowser layout="grid" />);
    screen.getByRole("main").scrollTop = 200;
    fireEvent.scroll(screen.getByRole("main"));
    fireEvent.click(screen.getByRole("link", { name: "Reading anchor" }));
    fireEvent.click(screen.getByRole("button", { name: "History Back" }));
    fireEvent.click(screen.getByRole("button", { name: "Remove anchor" }));
    fireEvent.click(screen.getByRole("button", { name: "History Forward" }));
    fireEvent.click(screen.getByRole("button", { name: "History Back" }));

    expect(screen.getByLabelText("Reading status")).toHaveTextContent("reset");
    expect(screen.getByRole("main").scrollTop).toBe(0);
  });
});

function VirtualReadingLibrary({
  missing,
  initiallyVisible,
  onOpen,
  kind = "model",
}: {
  missing: boolean;
  initiallyVisible: boolean;
  onOpen: () => void;
  kind?: "model" | "collection";
}) {
  const anchorKey = kind === "model" ? "/models/1" : "collection:1";
  const entry = useLibraryEntry("/", true);
  const main = useRef<HTMLElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const renderers = useRef(new Map<string, import("../reading-position").LibraryReadingRenderer>());
  const [visible, setVisible] = useState(initiallyVisible);
  useLayoutEffect(() => {
    renderers.current.set("models", {
      reveal(key) {
        if (missing || key !== anchorKey) return "missing";
        if (
          main.current?.querySelector(
            `[data-library-entry="${anchorKey}"], [data-library-anchor="${anchorKey}"]`,
          )
        )
          return "mounted";
        setVisible(true);
        return "pending";
      },
    });
  }, [missing, anchorKey]);
  const reading = useLibraryReadingPosition(
    entry,
    "grid",
    main,
    list,
    true,
    {
      ready: true,
      models: { count: 1, more: false, pending: false, failed: false, next: () => {} },
      folders: { count: 1, more: false, pending: false, failed: false, next: () => {} },
    },
    renderers,
  );
  return (
    <main ref={main}>
      <output aria-label="Virtual reading status">{reading.status}</output>
      {visible && (
        <Link
          href="/detail"
          data-library-entry={kind === "model" ? anchorKey : undefined}
          data-library-anchor={kind === "collection" ? anchorKey : undefined}
          onClick={onOpen}
        >
          Virtual anchor
        </Link>
      )}
    </main>
  );
}

function VirtualReadingBrowser({
  missing,
  kind = "model",
}: {
  missing: boolean;
  kind?: "model" | "collection";
}) {
  const location = useLocation();
  const [departed, setDeparted] = useState(false);
  return location.pathname === "/detail" ? (
    <Detail />
  ) : (
    <VirtualReadingLibrary
      missing={missing}
      kind={kind}
      initiallyVisible={!departed}
      onOpen={() => setDeparted(true)}
    />
  );
}

describe("Virtual reading anchors", () => {
  beforeEach(() => clearLogin());
  afterEach(() => vi.restoreAllMocks());
  it("mounts an offscreen anchor before restoring its offset", async () => {
    installReadingGeometry({ height: 0 });
    renderApp(<VirtualReadingBrowser missing={false} />);
    screen.getByRole("main").scrollTop = 200;
    fireEvent.click(screen.getByRole("link", { name: "Virtual anchor" }));
    fireEvent.click(screen.getByRole("button", { name: "Back" }));
    await waitFor(() =>
      expect(screen.getByLabelText("Virtual reading status")).toHaveTextContent("ready"),
    );
    expect(screen.getByRole("link", { name: "Virtual anchor" }).getBoundingClientRect().top).toBe(
      100,
    );
  });
  it("restores a Collection reading anchor after revealing its row", async () => {
    installReadingGeometry({ height: 0 });
    renderApp(<VirtualReadingBrowser missing={false} kind="collection" />);
    screen.getByRole("main").scrollTop = 200;
    fireEvent.click(screen.getByRole("link", { name: "Virtual anchor" }));
    fireEvent.click(screen.getByRole("button", { name: "Back" }));
    await waitFor(() =>
      expect(screen.getByLabelText("Virtual reading status")).toHaveTextContent("ready"),
    );
    expect(screen.getByRole("link", { name: "Virtual anchor" }).getBoundingClientRect().top).toBe(
      100,
    );
  });

  it("resets an anchor absent from the reconstructed loaded pages", async () => {
    installReadingGeometry({ height: 0 });
    renderApp(<VirtualReadingBrowser missing />);
    screen.getByRole("main").scrollTop = 200;
    fireEvent.click(screen.getByRole("link", { name: "Virtual anchor" }));
    fireEvent.click(screen.getByRole("button", { name: "Back" }));
    await waitFor(() =>
      expect(screen.getByLabelText("Virtual reading status")).toHaveTextContent("reset"),
    );
    expect(screen.getByRole("main").scrollTop).toBe(0);
  });
});
