/*
 * The frame every page renders inside, and the last gate in front of it.
 *
 * Two jobs, both invisible when they work. The first is the auth boundary: a
 * visitor with no session is sent to the login form rather than shown the
 * chrome, because a nav rail full of links that will all bounce them reads as
 * the app being broken.
 *
 * The second is route access. Members need a printer grant for fleet or a
 * corresponding printer or camera grant for detail. Statistics is admin-only.
 * Shared links and browser history must apply the same rules as navigation.
 *
 * Login and setup are deliberately chromeless. They are the two screens where
 * there is no session yet, so the nav would advertise pages the visitor cannot
 * open.
 *
 * The document title is the app's only presence in a tab strip full of them, so
 * it tracks the route rather than staying "PrintStash" forever.
 */

import "@testing-library/jest-dom/vitest";
import { StrictMode, useEffect, useState } from "react";
import { createTask, listTasks, resetTasksForNewSetup } from "@/lib/task-center";
import { storeLogin } from "@/lib/auth-store";
import { act, screen, waitFor } from "@testing-library/react";
import { captureDocumentEntry, setStartupPage } from "@/features/workshop-home/entry";
import { useLocation } from "@tanstack/react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { requestArchiveReview } from "@/lib/archive-review-events";
import { toast } from "@/lib/toast";
import { AppShell } from "@/components/app-shell";
import { queryClient, queryKeys } from "@/lib/query-client";
import { aJob } from "@/test-support/factories";
import { aPrinter } from "@/test-support/factories";
import {
  adminSession,
  json,
  memberSession,
  renderApp,
  type RenderAppOptions,
} from "@/test-support/render";

/**
 * The shell redirects by navigating, and a `MemoryRouter` never touches
 * `window.location` — so where it sent the user is only observable from inside
 * the router.
 */
function WhereAmI() {
  return <p>at {useLocation().pathname}</p>;
}

function renderShell(options: RenderAppOptions = {}) {
  const { routes = {}, ...rest } = options;
  return renderApp(
    <AppShell>
      <WhereAmI />
    </AppShell>,
    {
      routes: {
        "GET /api/v1/inbox/count": json(0),
        "GET /api/v1/printers": json([]),
        "GET /api/v1/models/stats": json({ model_count: 0, file_count: 0, total_size_bytes: 0 }),
        ...routes,
      },
      ...rest,
    },
  );
}

beforeEach(() => {
  window.localStorage.clear();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("AppShell", () => {
  it("opens opted-in Home for the initial document entry", async () => {
    setStartupPage(1, "/home");
    function InitialEntry() {
      const location = useLocation();
      useState(() => captureDocumentEntry(location.href, location.state.__TSR_key));
      return (
        <AppShell>
          <WhereAmI />
        </AppShell>
      );
    }
    renderApp(<InitialEntry />, { auth: adminSession({ verified: true }) });
    expect(await screen.findByText("at /home")).toBeInTheDocument();
  });

  it("keeps an explicit Library visit for a Home-preferring user", async () => {
    setStartupPage(1, "/home");
    renderShell({ at: "/", auth: adminSession({ verified: true }) });
    expect(await screen.findByText("at /")).toBeInTheDocument();
  });

  it("carries a local deep link through the authentication boundary", async () => {
    function SignInReturn() {
      const resume = useLocation({ select: ({ state }) => state.signInReturn });
      return <output>{resume}</output>;
    }
    const resume = "/?tag=a&tag=b&c=parts";
    renderApp(
      <AppShell>
        <SignInReturn />
      </AppShell>,
      {
        at: resume,
        auth: adminSession({ user: null }),
      },
    );
    expect(await screen.findByText(resume)).toBeInTheDocument();
  });

  it("retains the Materials deep link for sign-in", async () => {
    function SignInReturn() {
      const resume = useLocation({ select: ({ state }) => state.signInReturn });
      return <output>{resume}</output>;
    }
    renderApp(
      <AppShell>
        <SignInReturn />
      </AppShell>,
      { at: "/materials", auth: adminSession({ user: null }) },
    );

    expect(await screen.findByText("/materials")).toBeInTheDocument();
  });

  it("redirects a member before the direct Materials route can mount", async () => {
    const mountedMaterials = vi.fn<() => void>();
    function PrivateContent() {
      const { pathname } = useLocation();
      useEffect(() => {
        if (pathname === "/materials") mountedMaterials();
      }, [pathname]);
      return <p>at {pathname}</p>;
    }
    renderApp(
      <AppShell>
        <PrivateContent />
      </AppShell>,
      {
        at: "/materials",
        auth: memberSession({ verified: true }),
        routes: { "GET /api/v1/printers": json([]) },
      },
    );

    expect(await screen.findByText("at /")).toBeInTheDocument();
    expect(mountedMaterials).not.toHaveBeenCalled();
  });

  it("offers external session recovery without mounting private content", async () => {
    const retry = vi.fn<() => void>();
    renderShell({
      at: "/settings",
      auth: adminSession({
        user: null,
        verified: false,
        externalSessionCheck: { phase: "unavailable", retry },
      }),
    });
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "The account could not be verified.",
    );
    expect(screen.queryByText("at /settings")).not.toBeInTheDocument();
    expect(screen.queryByText("at /login")).not.toBeInTheDocument();
    screen.getByRole("button", { name: "Retry" }).click();
    expect(retry).toHaveBeenCalledOnce();
  });

  it("preserves recovery across StrictMode shell mount", async () => {
    const user = adminSession().user;
    if (!user) throw new Error("missing_admin_fixture");
    storeLogin("", user);
    createTask({ title: "Recoverable upload", uploadSessionId: "recovery" });
    const view = renderApp(
      <StrictMode>
        <AppShell>
          <WhereAmI />
        </AppShell>
      </StrictMode>,
      {
        routes: {
          "GET /api/v1/inbox/count": json(0),
          "GET /api/v1/models/stats": json({ model_count: 0, file_count: 0, total_size_bytes: 0 }),
        },
      },
    );
    try {
      await screen.findByText("at /");
      expect(listTasks()).toMatchObject([
        { title: "Recoverable upload", uploadSessionId: "recovery" },
      ]);
      view.unmount();
      expect(listTasks()).toMatchObject([
        { title: "Recoverable upload", uploadSessionId: "recovery" },
      ]);
    } finally {
      view.unmount();
      resetTasksForNewSetup();
    }
  });

  it.each([
    "ingestion.archive_selection",
    "ingestion.collection",
    "ingestion.inbox_import",
    "ingestion.library_import",
    "ingestion.samples",
  ] as const)("refreshes the library when an import finishes: %s", async (kind) => {
    renderShell();
    await screen.findByText("at /");
    queryClient.setQueryData(queryKeys.models, []);

    window.dispatchEvent(
      new CustomEvent("printstash:import-job-terminal", {
        detail: aJob({ kind, state: "completed" }),
      }),
    );

    await waitFor(() =>
      expect(queryClient.getQueryState(queryKeys.models)?.isInvalidated).toBe(true),
    );
  });

  it("shares one more refresh among a batch of imports", async () => {
    renderShell();
    await screen.findByText("at /");
    const invalidated = vi.spyOn(queryClient, "invalidateQueries");

    for (let index = 0; index < 50; index += 1)
      window.dispatchEvent(
        new CustomEvent("printstash:import-job-terminal", {
          detail: aJob({
            job_id: `import-${index}`,
            kind: "ingestion.inbox_import",
            state: "completed",
          }),
        }),
      );

    const revisions = () =>
      invalidated.mock.calls.filter(
        ([filters]) => filters?.queryKey === queryKeys.libraryAuthority,
      );
    await waitFor(() => expect(revisions()).toHaveLength(1));
    invalidated.mockRestore();
  });

  it("follows library writes made in another tab", async () => {
    renderShell();
    await screen.findByText("at /");
    queryClient.setQueryData(queryKeys.outliner, []);
    const other = new BroadcastChannel("printstash:library-changes");

    other.postMessage({ kind: "membership", reach: { extent: "all" } });

    await waitFor(() =>
      expect(queryClient.getQueryState(queryKeys.outliner)?.isInvalidated).toBe(true),
    );
    other.close();
  });

  it("dismisses the ready notice when its archive review opens", async () => {
    const job = aJob({
      job_id: "review-toast",
      kind: "ingestion.archive_inspect",
      state: "completed",
      result: {
        kind: "archive_manifest",
        archive_id: "archive-toast",
        archive_name: "parts.zip",
        entries: [],
      },
    });
    renderShell({ routes: { "GET /api/v1/jobs/review-toast": json(job) } });
    await screen.findByText("at /");
    act(() => {
      toast.error("Keep this unrelated message.");
      window.dispatchEvent(new CustomEvent("printstash:import-job-terminal", { detail: job }));
    });
    // AppShell and renderApp each mount the real Toaster; both receive the notice.
    expect(
      (await screen.findAllByRole("button", { name: "Choose ZIP files" })).length,
    ).toBeGreaterThan(0);
    act(() => requestArchiveReview(job.job_id));
    await waitFor(() =>
      expect(screen.queryAllByRole("button", { name: "Choose ZIP files" })).toHaveLength(0),
    );
    for (const notice of screen.getAllByText("Keep this unrelated message."))
      expect(notice).toBeVisible();
    expect(await screen.findByRole("dialog", { name: "Choose ZIP files" })).toBeVisible();
  });

  it("notifies the user when ZIP preparation fails", async () => {
    renderShell();
    await screen.findByText("at /");

    window.dispatchEvent(
      new CustomEvent("printstash:import-job-terminal", {
        detail: aJob({
          kind: "ingestion.archive_inspect",
          state: "failed",
          error: "no_importable_files",
        }),
      }),
    );

    expect(await screen.findByText("No importable 3D files were found.")).toBeVisible();
  });

  describe("a signed-in user", () => {
    it("shows the authenticated getting-started guide inside the workspace", async () => {
      renderShell({ at: "/getting-started" });

      expect(await screen.findByText("at /getting-started")).toBeVisible();
      expect(screen.getAllByRole("navigation").length).toBeGreaterThan(0);
    });
    it("renders the page inside the frame", async () => {
      renderShell();

      expect(await screen.findByText("at /")).toBeInTheDocument();
    });

    it("puts the chrome around it", async () => {
      renderShell();

      await screen.findByText("at /");
      expect(screen.getAllByRole("navigation")).not.toHaveLength(0);
    });

    it("leaves them where they asked to be", async () => {
      renderShell({ at: "/settings" });

      expect(await screen.findByText("at /settings")).toBeInTheDocument();
    });
  });

  describe("a visitor with no session", () => {
    it("sends them to the login form", async () => {
      renderShell({ auth: adminSession({ user: null }) });

      expect(await screen.findByText("at /login")).toBeInTheDocument();
    });

    it("shows them no chrome on the way", async () => {
      // A nav rail full of links that will all bounce them is worse than the
      // bare form.
      renderShell({ auth: adminSession({ user: null }) });

      await screen.findByText("at /login");
      expect(screen.queryByRole("navigation")).toBeNull();
    });

    it("leaves the setup wizard chromeless too", async () => {
      // There is no session yet, so there is nothing for a nav rail to link to.
      renderShell({ at: "/setup", auth: adminSession({ user: null }) });

      await screen.findByText("at /setup");
      expect(screen.queryByRole("navigation")).toBeNull();
    });

    it("does not bounce a visitor already on the login form", async () => {
      renderShell({ at: "/login", auth: adminSession({ user: null }) });

      expect(await screen.findByText("at /login")).toBeInTheDocument();
    });
  });

  describe("an admin-only route", () => {
    it("lets an admin onto the printers page", async () => {
      renderShell({ at: "/printers" });

      expect(await screen.findByText("at /printers")).toBeInTheDocument();
    });

    it("puts a member back on the vault", async () => {
      // Hiding the nav link is not enough: a bookmark, a shared URL and the
      // back button all arrive without ever touching the nav.
      renderShell({ at: "/printers", auth: memberSession() });

      expect(await screen.findByText("at /")).toBeInTheDocument();
    });

    it("opens the printer fleet for a member with printer access", async () => {
      renderShell({
        at: "/printers",
        auth: memberSession(),
        routes: { "GET /api/v1/printers": json([aPrinter({ id: 8 })]) },
      });
      expect(await screen.findByText("at /printers")).toBeVisible();
      expect(screen.getAllByRole("link", { name: "Printers" }).length).toBeGreaterThan(0);
    });

    it("opens the specific printer for a camera-only grant", async () => {
      renderShell({
        at: "/printers/8?tab=cameras",
        auth: memberSession(),
        routes: {
          "GET /api/v1/printers/8/cameras": json({
            printer_name: "Operator camera",
            role: "view",
            can_configure_source: false,
            gateway_configured: false,
            chamber_available: false,
            sources_enabled: true,
            cameras: [],
          }),
        },
      });
      expect(await screen.findByText("at /printers/8")).toBeVisible();
    });

    it("leaves a refused bed label to its own screen", async () => {
      renderShell({ at: "/printers/8/bed", auth: memberSession() });

      expect(await screen.findByText("at /printers/8/bed")).toBeVisible();
      expect(screen.queryByRole("navigation")).toBeNull();
    });

    it("keeps a member off the statistics page too", async () => {
      renderShell({ at: "/statistics", auth: memberSession() });

      expect(await screen.findByText("at /")).toBeInTheDocument();
    });

    it("leaves a member on the pages that are theirs", async () => {
      renderShell({ at: "/settings", auth: memberSession() });

      expect(await screen.findByText("at /settings")).toBeInTheDocument();
    });
  });

  describe("the browser tab", () => {
    it.each([
      ["/inbox", "Pending Imports", "Importaciones pendientes"],
      ["/inbox/41", "Pending Imports", "Importaciones pendientes"],
      ["/builds", "Builds", "Fabricaciones"],
      ["/builds/1", "Builds", "Fabricaciones"],
      ["/search", "Search", "Buscar"],
      ["/getting-started", "Getting started", "Primeros pasos"],
    ])("names %s in the active locale", async (at, english, spanish) => {
      localStorage.setItem("printstash.locale", "es");
      const view = renderShell({ at, locale: "es" });
      await waitFor(() => expect(document.title).toBe(`${spanish} · PrintStash`));
      view.unmount();
      localStorage.setItem("printstash.locale", "en");
      renderShell({ at });
      await waitFor(() => expect(document.title).toBe(`${english} · PrintStash`));
    });

    it("keeps unknown routes' fallback title concise", async () => {
      renderShell({ at: "/unknown" });
      await waitFor(() => expect(document.title).toBe("PrintStash"));
    });

    it("names the vault", async () => {
      renderShell();

      await screen.findByText("at /");
      expect(document.title).toContain("PrintStash");
    });

    it("names the page the user is on", async () => {
      // A tab strip of identical titles is a tab strip nobody can navigate.
      renderShell({ at: "/settings" });

      await waitFor(() => expect(document.title).toContain("Settings"));
    });

    it("names a model page after the model section", async () => {
      renderShell({ at: "/models/1" });

      await waitFor(() => expect(document.title).toContain("Model"));
    });

    it("names the Similar models page", async () => {
      renderShell({ at: "/library/similar" });

      await waitFor(() => expect(document.title).toBe("Similar models · PrintStash"));
    });
  });
});
