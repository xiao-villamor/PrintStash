/** The topbar exposes route context and launches workbench actions. */

import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

import { CollectionsPaneHost, CollectionsPaneProvider } from "@/components/collections-pane";
import { LibraryInspectorToggle } from "@/components/library-inspector-toggle";
import { NavigationShellProvider } from "@/lib/navigation-shell-provider";
import { taskRow } from "@/components/task-row-loader";
import { TopBar } from "@/components/top-bar";
import { type AuthState } from "@/lib/auth-context";
import { useCollectionSearch } from "@/lib/queries";
import { queryKeys } from "@/lib/query-client";
import { multipartDetailOptions } from "@/features/library/multipart";
import { rememberLastCollection } from "@/lib/last-collection";
import { aCollection, aModel, aMultipartModel } from "@/test-support/factories";
import { collectionTreeRoutes } from "@/test-support/collection-tree";
import { json, memberSession, renderApp, type RenderAppOptions } from "@/test-support/render";
import { searchStatus } from "@/test-support/search";
import { clearCompletedTasks, createTask } from "@/lib/task-center";
import { usePathname, useSearchParams } from "@/lib/navigation";

const fetchMock = vi.fn<typeof fetch>();

function session(overrides: Partial<AuthState> = {}): AuthState {
  return {
    user: { id: 1, username: "admin", email: null, is_superuser: true },
    loading: false,
    login: async () => {},
    establishVerifiedSession: () => {},
    logout: async () => {},
    refresh: async () => {},
    ...overrides,
  };
}

/** Renders the current location, so a navigation or a URL write is observable. */
function CurrentLocation() {
  const search = useSearchParams().toString();
  return <output data-testid="location">{`${usePathname()}${search ? `?${search}` : ""}`}</output>;
}

function renderTopBar({
  at = "/",
  auth = session(),
  matchesMedia,
  routes = {},
  seed,
}: Pick<RenderAppOptions, "at" | "auth" | "matchesMedia" | "routes" | "seed"> = {}) {
  return renderApp(
    <>
      <TopBar />
      <CurrentLocation />
    </>,
    {
      at,
      auth,
      matchesMedia,
      seed,
      routes: {
        "GET /api/v1/search/status": json(searchStatus()),
        "GET /api/v1/jobs": json([]),
        ...routes,
      },
    },
  );
}

beforeEach(() => {
  localStorage.clear();
  localStorage.setItem("printstash.locale", "en");
  fetchMock.mockReset();
  fetchMock.mockResolvedValue(
    new Response("[]", { status: 200, headers: { "content-type": "application/json" } }),
  );
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  clearCompletedTasks();
  vi.unstubAllGlobals();
});

describe("TopBar", () => {
  it("has no Details control without a mounted Library owner", () => {
    renderTopBar();
    expect(screen.queryByRole("button", { name: "Show or hide details" })).not.toBeInTheDocument();
  });

  it("lets the Library owner decide when the toggle changes", async () => {
    const user = userEvent.setup();
    const onToggle = vi.fn<(opener: HTMLButtonElement) => void>();
    const shell = (open: boolean) => (
      <NavigationShellProvider>
        <TopBar />
        <LibraryInspectorToggle open={open} coversGrid={false} onToggle={onToggle} />
      </NavigationShellProvider>
    );
    const { rerender } = renderApp(shell(false));
    const trigger = await screen.findByRole("button", { name: "Show or hide details" });
    expect(screen.getByRole("banner")).toContainElement(trigger);
    await user.click(trigger);
    expect(onToggle).toHaveBeenCalledExactlyOnceWith(trigger);
    expect(trigger).toHaveAttribute("aria-pressed", "false");
    rerender(shell(true));
    expect(trigger).toHaveAttribute("aria-pressed", "true");
  });

  it("releases the header when a covering inspector unmounts", async () => {
    const shell = (mounted: boolean) => (
      <NavigationShellProvider>
        <TopBar />
        {mounted && <LibraryInspectorToggle open coversGrid onToggle={() => {}} />}
      </NavigationShellProvider>
    );
    const { rerender } = renderApp(shell(true));
    const header = await screen.findByRole("banner", { hidden: true });
    expect(header).toHaveAttribute("inert");
    rerender(shell(false));
    expect(header).not.toHaveAttribute("inert");
    expect(screen.queryByRole("button", { name: "Show or hide details" })).toBeNull();
  });

  it("labels an unknown page in the breadcrumb", () => {
    renderTopBar({ at: "/page-that-does-not-exist" });

    const breadcrumb = screen.getByRole("navigation", { name: "Breadcrumbs" });
    expect(within(breadcrumb).getByText("Page not found")).toHaveAttribute("aria-current", "page");
  });

  describe("model breadcrumb", () => {
    it.each([
      { collection: null, expected: null },
      { collection: "parts/brackets", expected: "parts/brackets" },
      { collection: "parts/A & B #1", expected: "parts/A & B #1" },
    ])("returns to the model's containing collection: $collection", ({ collection, expected }) => {
      const app = renderTopBar({
        at: "/models/1",
        seed: [[queryKeys.model(1), aModel({ name: "Garden bracket", collection })]],
      });

      const breadcrumb = within(screen.getByRole("navigation", { name: "Breadcrumbs" }));
      expect(breadcrumb.getByText("Garden bracket")).toBeVisible();
      expect(breadcrumb.getAllByRole("link")).toHaveLength(1);
      const link = breadcrumb.getByRole("link", { name: "Back" });
      expect(link).toHaveTextContent("Library");
      const target = new URL(link.getAttribute("href") ?? "", "http://test");
      expect(target.pathname).toBe("/");
      expect(target.searchParams.get("c")).toBe(expected);
      expect(app.requests().some((request) => request.url.includes("/api/v1/models/1"))).toBe(
        false,
      );
    });

    it("preserves a safe Library origin", () => {
      renderTopBar({
        at: "/models/1?return=%2F%3Fq%3Dplanter",
        seed: [[queryKeys.model(1), aModel({ collection: "parts" })]],
      });

      expect(screen.getByRole("link", { name: "Back" })).toHaveAttribute("href", "/?q=planter");
    });

    it("keeps the return link on narrow screens", () => {
      renderTopBar({
        at: "/models/1",
        matchesMedia: () => false,
        seed: [[queryKeys.model(1), aModel({ collection: "parts/brackets" })]],
      });

      const target = new URL(
        screen.getByRole("link", { name: "Back to Library" }).getAttribute("href") ?? "",
        "http://test",
      );
      expect(target.searchParams.get("c")).toBe("parts/brackets");
    });

    it("keeps the return link for a trailing-slash model URL", () => {
      renderTopBar({
        at: "/models/1/",
        matchesMedia: () => false,
        seed: [[queryKeys.model(1), aModel({ collection: "parts" })]],
      });

      const target = new URL(
        screen.getByRole("link", { name: "Back to Library" }).getAttribute("href") ?? "",
        "http://test",
      );
      expect(target.searchParams.get("c")).toBe("parts");
    });
  });

  describe("global upload", () => {
    it("keeps Upload disabled for a member with no editable collection", async () => {
      const app = renderTopBar({
        at: "/settings",
        auth: memberSession(),
        routes: collectionTreeRoutes([aCollection({ effective_role: "view" })]),
      });

      await waitFor(() =>
        expect(app.requests().some((request) => request.url.includes("/collections/search"))).toBe(
          true,
        ),
      );
      expect(screen.getByRole("button", { name: "Upload" })).toBeDisabled();
    });

    it("opens the existing upload intent for a member with edit access", async () => {
      const user = userEvent.setup();
      renderTopBar({
        at: "/settings",
        auth: memberSession(),
        routes: collectionTreeRoutes([aCollection({ effective_role: "edit" })]),
      });

      const upload = screen.getByRole("button", { name: "Upload" });
      await waitFor(() => expect(upload).toBeEnabled());
      await user.click(upload);
      await waitFor(() => expect(screen.getByTestId("location")).toHaveTextContent("upload=1"));
    });

    it("uploads from a multipart set into the set's own folder", async () => {
      const user = userEvent.setup();
      rememberLastCollection("elsewhere", 1);
      renderTopBar({
        at: "/multipart-models/7",
        seed: [
          [
            multipartDetailOptions(7).queryKey,
            aMultipartModel({ id: 7, collection: "parts/rocket", collection_id: 3 }),
          ],
        ],
      });

      await user.click(screen.getByRole("button", { name: "Upload" }));

      await waitFor(() => expect(screen.getByTestId("location")).toHaveTextContent("upload=1"));
      const target = new URL(screen.getByTestId("location").textContent ?? "", "http://test");
      expect(target.searchParams.get("c")).toBe("parts/rocket");
    });

    it("shares the Library permission probe rather than issuing a second request", async () => {
      function LibraryProbe() {
        useCollectionSearch("", "edit");
        return null;
      }
      const app = renderApp(
        <>
          <TopBar />
          <LibraryProbe />
        </>,
        {
          at: "/",
          auth: memberSession(),
          routes: {
            ...collectionTreeRoutes([aCollection({ effective_role: "edit" })]),
            "GET /api/v1/search/status": json(searchStatus()),
          },
        },
      );

      await waitFor(() =>
        expect(
          app.requests().filter((request) => request.url.includes("/collections/search")),
        ).toHaveLength(1),
      );
      expect(app.requests().filter((r) => r.url.includes("/collections/search"))).toHaveLength(1);
    });

    it("leaves Upload to the Library header on the Library itself", () => {
      renderTopBar({ at: "/", auth: memberSession() });

      expect(screen.queryByRole("button", { name: "Upload" })).not.toBeInTheDocument();
    });
  });

  describe("search", () => {
    it("opens Library search from a secondary screen on mobile", async () => {
      const user = userEvent.setup();
      const app = renderApp(
        <CollectionsPaneProvider>
          <TopBar />
          <CollectionsPaneHost />
          <CurrentLocation />
        </CollectionsPaneProvider>,
        {
          at: "/settings",
          matchesMedia: (query) => query === "(prefers-reduced-motion: reduce)",
        },
      );

      expect(app.requests().some((request) => request.url.includes("/search/status"))).toBe(false);
      await user.click(screen.getByRole("button", { name: "Search" }));

      await user.type(
        await screen.findByRole("searchbox", { name: "Search library" }),
        "benchy{Enter}",
      );
      await waitFor(() =>
        expect(screen.getByTestId("location")).toHaveTextContent("/?v=models&q=benchy"),
      );
    });
  });

  it("keeps Similar models out of the desktop header", () => {
    renderTopBar();
    expect(screen.queryByRole("link", { name: "Similar models" })).toBeNull();
  });

  describe("home link", () => {
    it("returns to the Library from Getting started", async () => {
      const user = userEvent.setup();
      renderTopBar({ at: "/getting-started" });

      const breadcrumb = within(screen.getByRole("navigation", { name: "Breadcrumbs" }));
      await user.click(breadcrumb.getByRole("link", { name: "Library" }));
      expect(screen.getByTestId("location")).toHaveTextContent(/^\/$/);
    });

    it("returns to the collection the user was last in", () => {
      localStorage.setItem("printstash.last.collection.1", "Calibration/Boats");

      renderTopBar({ at: "/settings", auth: session({ verified: true }) });

      expect(
        within(screen.getByRole("navigation", { name: "Breadcrumbs" })).getByRole("link", {
          name: "Library",
        }),
      ).toHaveAttribute("href", "/?c=Calibration%2FBoats");
    });
  });

  describe("the first opening of the task tray", () => {
    afterEach(() => vi.restoreAllMocks());

    it("shows the tasks after one click without moving the focus", async () => {
      vi.spyOn(taskRow, "loaded").mockReturnValue(null);
      const load = vi.spyOn(taskRow, "load");
      createTask({ title: "Prepare PrintData.zip", status: "completed" });
      renderTopBar();
      const bell = screen.getByRole("button", { name: /^Notifications/ });
      expect(load).not.toHaveBeenCalled();

      await userEvent.click(bell);

      const tray = screen.getByRole("dialog", { name: "Notifications" });
      expect(await within(tray).findByText("Prepare PrintData.zip")).toBeVisible();
      expect(bell).toHaveFocus();
    });

    it("offers a reload when the tasks cannot be shown", async () => {
      vi.spyOn(taskRow, "loaded").mockReturnValue(null);
      vi.spyOn(taskRow, "load").mockRejectedValue(new TypeError("offline"));
      createTask({ title: "Prepare PrintData.zip", status: "completed" });
      renderTopBar();

      await userEvent.click(screen.getByRole("button", { name: /^Notifications/ }));

      expect(await screen.findByRole("button", { name: "Reload page" })).toBeVisible();
    });
  });

  describe("task tray", () => {
    beforeAll(() => taskRow.load());

    it("opens the task list", async () => {
      const user = userEvent.setup();
      renderTopBar();

      await user.click(screen.getByRole("button", { name: "Notifications" }));

      expect(screen.getByRole("dialog")).toBeInTheDocument();
    });

    it("closes the task list when focus leaves it", async () => {
      const user = userEvent.setup();
      renderTopBar();
      await user.click(screen.getByRole("button", { name: "Notifications" }));
      expect(screen.getByRole("dialog")).toBeInTheDocument();

      const outside = document.createElement("button");
      document.body.append(outside);
      outside.focus();

      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
      outside.remove();
    });

    it("discards staged input through its confirmation without closing the task list", async () => {
      const user = userEvent.setup();
      const discards: string[] = [];
      createTask({
        title: "Prepare PrintData.zip",
        status: "completed",
        jobId: "job-1",
        staging: {
          retained_bytes: 1024,
          lease_count: 1,
          earliest_expiry: "2026-12-10T21:48:00Z",
          discard_available: true,
        },
      });
      renderTopBar({
        routes: {
          "POST /api/v1/jobs/job-1/discard-staging": () => {
            discards.push("job-1");
            return new Response(null, { status: 204 });
          },
        },
      });

      await user.click(screen.getByRole("button", { name: "Notifications" }));
      await user.click(screen.getByRole("button", { name: "Discard staged input" }));
      const confirm = await screen.findByRole("dialog", { name: "Discard staged input?" });
      expect(screen.getByRole("dialog", { name: "Notifications" })).not.toHaveAttribute("inert");
      await user.click(within(confirm).getByRole("button", { name: "Discard staged input" }));
      expect(screen.getByRole("dialog", { name: "Notifications" })).not.toHaveAttribute("inert");

      await waitFor(() => expect(discards).toEqual(["job-1"]));
      await waitFor(() =>
        expect(screen.queryByRole("dialog", { name: "Discard staged input?" })).toBeNull(),
      );
      const tray = screen.getByRole("dialog", { name: "Notifications" });
      expect(within(tray).queryByText(/Retained input/)).toBeNull();
    });

    it("keeps the task list open when Escape dismisses a confirmation opened from it", async () => {
      const user = userEvent.setup();
      createTask({
        title: "Prepare PrintData.zip",
        status: "completed",
        jobId: "job-1",
        staging: {
          retained_bytes: 1024,
          lease_count: 1,
          earliest_expiry: "2026-12-10T21:48:00Z",
          discard_available: true,
        },
      });
      renderTopBar();

      await user.click(screen.getByRole("button", { name: "Notifications" }));
      await user.click(screen.getByRole("button", { name: "Discard staged input" }));
      await screen.findByRole("dialog", { name: "Discard staged input?" });
      await user.keyboard("{Escape}");

      await waitFor(() =>
        expect(screen.queryByRole("dialog", { name: "Discard staged input?" })).toBeNull(),
      );
      expect(screen.getByRole("dialog", { name: "Notifications" })).toBeInTheDocument();
    });
  });
});
