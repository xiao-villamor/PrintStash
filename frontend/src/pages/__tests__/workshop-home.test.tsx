/** Home presents independently authorized workshop reads through the normal application links. */
import { act, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { rememberVaultView } from "@/lib/last-collection";
import { AppShell } from "@/components/app-shell";
import { rememberCollectionId, setStartupPage } from "@/features/workshop-home/entry";
import type { WorkshopFleet, WorkshopRun } from "@/types/fleet-overview";
import { aCollectionNode, aModelListItem } from "@/test-support/factories";
import {
  adminSession,
  json,
  memberSession,
  renderApp,
  type RouteTable,
} from "@/test-support/render";
import WorkshopHome from "@/pages/workshop-home";

const fleet: WorkshopFleet = { has_printers: false, attention: [], running: [] };
const instant = "2026-03-11T12:23:00Z";
const run: WorkshopRun = {
  status: "printing",
  printer: { id: 8, name: "Test printer" },
  progress: 0.62,
  observed_at: instant,
  estimated_finish_at: null,
  current_job: null,
  next_job: null,
};

function routes(overrides: RouteTable = {}) {
  return {
    "GET /api/v1/fleet/overview": json(fleet),
    "GET /api/v1/inbox/attention": json([]),
    "GET /api/v1/models/browse": json({
      items: [{ kind: "model", model: aModelListItem({ id: 9, name: "Printed bracket" }) }],
    }),
    ...overrides,
  };
}

describe("Workshop Home", () => {
  it("keeps a native Library link explicit when Home is the startup page", async () => {
    setStartupPage(1, "/home");
    try {
      renderApp(<WorkshopHome />, {
        at: "/home",
        auth: adminSession({ verified: true }),
        routes: routes(),
      });
      expect(await screen.findByRole("link", { name: "Library" })).toHaveAttribute(
        "href",
        "/?type=all",
      );
    } finally {
      localStorage.removeItem("printstash.startup-page.1");
    }
  });

  it("updates native Library destinations immediately when the startup choice changes", async () => {
    setStartupPage(1, "/");
    try {
      renderApp(<WorkshopHome />, {
        at: "/home",
        auth: adminSession({ verified: true }),
        routes: routes(),
      });
      const link = await screen.findByRole("link", { name: "Library" });
      expect(link).toHaveAttribute("href", "/");
      act(() => {
        setStartupPage(1, "/home");
      });
      expect(link).toHaveAttribute("href", "/?type=all");
    } finally {
      localStorage.removeItem("printstash.startup-page.1");
    }
  });

  it("returns from the Home logo to the verified canonical collection in Documents", async () => {
    rememberCollectionId(1, 23);
    rememberVaultView(1, "docs");
    try {
      renderApp(
        <AppShell>
          <WorkshopHome />
        </AppShell>,
        {
          at: "/home",
          auth: adminSession({ verified: true }),
          routes: routes({
            "GET /api/v1/collections/lookup?id=23": json({
              collection: aCollectionNode({ id: 23, name: "Current", path: "current" }),
              ancestors: [],
            }),
          }),
        },
      );
      const logo = await screen.findByRole("link", { name: "PrintStash" });
      await waitFor(() => expect(logo).toHaveAttribute("href", "/?c=current&cid=23&v=docs"));
      expect(
        within(screen.getByRole("navigation", { name: "Breadcrumbs" })).getByRole("link", {
          name: "Library",
        }),
      ).toHaveAttribute("href", "/?c=current&cid=23&v=docs");
      expect(
        within(screen.getByRole("main")).getByRole("link", { name: "Library" }),
      ).toHaveAttribute("href", "/");
    } finally {
      localStorage.removeItem("printstash.last-verified-collection.1");
      localStorage.removeItem("printstash.last.view.1");
    }
  });

  it("keeps a denied remembered collection out of Home shell links", async () => {
    rememberCollectionId(1, 23);
    localStorage.setItem("printstash.last.collection.1", "Revoked collection");
    setStartupPage(1, "/home");
    try {
      const { requests } = renderApp(
        <AppShell>
          <WorkshopHome />
        </AppShell>,
        {
          at: "/home",
          auth: adminSession({ verified: true }),
          routes: routes({ "GET /api/v1/collections/lookup?id=23": json({}, 403) }),
        },
      );
      const logo = await screen.findByRole("link", { name: "PrintStash" });
      await waitFor(() =>
        expect(
          requests().filter(({ url }) => url.startsWith("/api/v1/collections/lookup")),
        ).toHaveLength(1),
      );
      expect(logo).toHaveAttribute("href", "/?type=all");
      expect(screen.queryByText("Revoked collection")).not.toBeInTheDocument();
    } finally {
      localStorage.removeItem("printstash.last-verified-collection.1");
      localStorage.removeItem("printstash.last.collection.1");
      localStorage.removeItem("printstash.startup-page.1");
    }
  });

  it("prioritizes Continue when the visible fleet is empty", async () => {
    renderApp(<WorkshopHome />, {
      at: "/home",
      auth: adminSession({ verified: true }),
      routes: routes(),
    });
    await screen.findByText("No items need attention.");
    expect(screen.getAllByRole("heading", { level: 2 }).map((node) => node.textContent)).toEqual([
      "Continue",
      "Requires attention",
    ]);
  });

  it("uses the current collection path after looking up its remembered identity", async () => {
    rememberCollectionId(1, 23);
    renderApp(<WorkshopHome />, {
      at: "/home",
      auth: adminSession({ verified: true }),
      routes: routes({
        "GET /api/v1/collections/lookup": json({
          collection: aCollectionNode({ id: 23, name: "New name", path: "New-path" }),
          ancestors: [],
        }),
      }),
    });
    expect(await screen.findByRole("link", { name: /New name/ })).toHaveAttribute(
      "href",
      "/?c=New-path&cid=23",
    );
  });

  it("links a restricted incident to its permitted printer", async () => {
    renderApp(<WorkshopHome />, {
      at: "/home",
      auth: adminSession({ verified: true }),
      routes: routes({
        "GET /api/v1/fleet/overview": json({
          has_printers: true,
          running: [],
          attention: [
            {
              kind: "blocked",
              updated_at: instant,
              printer: { id: 8, name: "Test printer" },
              job: { id: 88, state: "queued", model: null },
            },
          ],
        } satisfies WorkshopFleet),
      }),
    });
    expect(await screen.findByRole("link", { name: /Test printer/ })).toHaveAttribute(
      "href",
      "/printers/8",
    );
    expect(screen.queryByRole("link", { name: /print job/i })).not.toBeInTheDocument();
  });

  it("identifies each authorized queued incident on the same printer", async () => {
    const printer = { id: 8, name: "Test printer" };
    renderApp(<WorkshopHome />, {
      at: "/home",
      auth: adminSession({ verified: true }),
      routes: routes({
        "GET /api/v1/fleet/overview": json({
          has_printers: true,
          running: [],
          attention: [
            {
              kind: "blocked",
              updated_at: instant,
              printer,
              job: { id: 88, state: "queued", model: { id: 2, name: "Gear", thumbnail_url: null } },
            },
            {
              kind: "blocked",
              updated_at: instant,
              printer,
              job: { id: 89, state: "queued", model: { id: 3, name: "Case", thumbnail_url: null } },
            },
          ],
        } satisfies WorkshopFleet),
      }),
    });
    expect(await screen.findByRole("link", { name: /Gear/ })).toHaveAttribute(
      "href",
      "/printers?tab=queue&job=88",
    );
    expect(await screen.findByRole("link", { name: /Case/ })).toHaveAttribute(
      "href",
      "/printers?tab=queue&job=89",
    );
  });

  it("shows reported progress without manufacturing a finish time", async () => {
    renderApp(<WorkshopHome />, {
      at: "/home",
      auth: adminSession({ verified: true }),
      routes: routes({
        "GET /api/v1/fleet/overview": json({ has_printers: true, running: [run], attention: [] }),
      }),
    });
    const panel = await screen.findByRole("region", { name: "In progress" });
    expect(await within(panel).findByRole("progressbar", { name: "Test printer" })).toHaveAttribute(
      "aria-valuenow",
      "62",
    );
    expect(within(panel).queryByText(/Estimated finish/)).not.toBeInTheDocument();
  });

  it("keeps recent models usable when Inbox attention fails", async () => {
    const { route } = renderApp(<WorkshopHome />, {
      at: "/home",
      auth: adminSession({ verified: true }),
      routes: routes({ "GET /api/v1/inbox/attention": json({}, 503) }),
    });
    const failure = await screen.findByRole("alert");
    expect(failure).toHaveTextContent("Inbox attention is unavailable.");
    expect(await screen.findByRole("link", { name: /Printed bracket/ })).toHaveAttribute(
      "href",
      "/models/9",
    );
    route({ "GET /api/v1/inbox/attention": json([]) });
    within(failure).getByRole("button", { name: "Retry" }).click();
    expect(await screen.findByText("No items need attention.")).toBeInTheDocument();
  });

  it("keeps the Home shell on bounded reads for a member", async () => {
    const { requests } = renderApp(
      <AppShell>
        <WorkshopHome />
      </AppShell>,
      {
        at: "/home",
        auth: memberSession({ verified: true }),
        routes: routes({
          "GET /api/v1/collections/search": json({ items: [], next_cursor: null }),
        }),
      },
    );
    await screen.findByRole("link", { name: /Printed bracket/ }, { timeout: 5000 });
    await waitFor(() =>
      expect(requests().some(({ url }) => url.startsWith("/api/v1/collections/search?"))).toBe(
        true,
      ),
    );
    expect(requests().filter(({ url }) => url === "/api/v1/fleet/overview")).toHaveLength(1);
    expect(
      requests().every(
        ({ url, method }) =>
          method === "GET" &&
          [
            "/api/v1/fleet/overview",
            "/api/v1/inbox/attention",
            "/api/v1/models/browse?",
            "/api/v1/collections/search?",
          ].some((prefix) => url.startsWith(prefix)),
      ),
    ).toBe(true);
  });
});
