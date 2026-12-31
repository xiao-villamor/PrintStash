/*
 * The rail that says where you are and what you are allowed to reach.
 *
 * Two things here are not decoration. The admin-only destinations are absent
 * rather than disabled — a member who clicks Printers gets bounced back, and a
 * link that exists only to reject you reads as the app being broken. And the
 * pending-imports badge is tagged with the account it was counted for: an inbox
 * total is per-user, so showing the previous account's number after a switch
 * tells the new user they have work that belongs to somebody else.
 *
 * The active highlight is how a user knows which page they are on. The vault is
 * the exception the rule needs: its href is "/", which prefix-matches every URL
 * in the app, so it has to match exactly or every page looks like the vault.
 */

import "@testing-library/jest-dom/vitest";
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { KeyboardShortcuts } from "@/components/keyboard-shortcuts";
import { SidebarNav } from "@/components/sidebar-nav";
import { usePathname, useSearchParams } from "@/lib/navigation";
import {
  adminSession,
  json,
  memberSession,
  renderApp,
  type RenderAppOptions,
} from "@/test-support/render";

function CurrentLocation() {
  const pathname = usePathname();
  const search = useSearchParams().toString();
  return (
    <output data-testid="rail-location">
      {pathname}
      {search ? `?${search}` : ""}
    </output>
  );
}

function renderNav(options: RenderAppOptions & { pending?: number } = {}) {
  const { pending = 0, routes = {}, ...rest } = options;
  return renderApp(
    <>
      <SidebarNav />
      <KeyboardShortcuts />
      <CurrentLocation />
    </>,
    {
      routes: { "GET /api/v1/inbox/count": json(pending), ...routes },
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

describe("SidebarNav", () => {
  describe("where it can take you", () => {
    it("keeps Builds out of the main rail", () => {
      renderNav();
      expect(screen.queryByRole("link", { name: /Builds/i })).not.toBeInTheDocument();
      expect(screen.getByRole("link", { name: /Profiles/i })).toHaveAttribute("href", "/profiles");
    });

    it("links to the vault", () => {
      renderNav();

      expect(screen.getByRole("link", { name: "Library" })).toHaveAttribute("href", "/");
    });

    it("leaves Favorites to the Library filters", () => {
      renderNav({ at: "/?favorites=true" });

      expect(screen.queryByRole("button", { name: "Favorites" })).toBeNull();
      expect(screen.queryByRole("link", { name: "Favorites" })).toBeNull();
    });

    it("leaves modified link clicks to the browser", () => {
      renderNav({ at: "/inbox" });
      const link = screen.getByRole("link", { name: "Library" });
      let intercepted: boolean | undefined;
      document.addEventListener(
        "click",
        (event) => {
          intercepted = event.defaultPrevented;
          event.preventDefault();
        },
        { once: true },
      );
      fireEvent.click(link, { button: 0, ctrlKey: true });
      expect(intercepted).toBe(false);
      expect(screen.getByTestId("rail-location")).toHaveTextContent("/inbox");
    });

    it("opens Trash through its settings section", () => {
      renderNav({ auth: adminSession() });

      expect(screen.getByRole("link", { name: "Trash" })).toHaveAttribute(
        "href",
        "/settings?section=trash",
      );
    });

    it("marks Statistics as the current page once opened from the rail", () => {
      renderNav({ at: "/statistics", auth: adminSession() });

      const link = screen.getByRole("link", { name: "Statistics" });
      expect(link).toHaveAttribute("href", "/statistics");
      expect(link).toHaveAttribute("aria-current", "page");
      expect(screen.getByRole("link", { name: "Printers" })).not.toHaveAttribute("aria-current");
    });

    it("leaves Statistics out of a member's rail", () => {
      renderNav({ auth: memberSession() });

      expect(screen.queryByRole("link", { name: "Statistics" })).not.toBeInTheDocument();
    });

    it("links to the inbox", () => {
      renderNav();

      expect(screen.getByRole("link", { name: /Pending/i })).toHaveAttribute("href", "/inbox");
    });

    it("links to settings from the account menu", async () => {
      const user = userEvent.setup();
      renderNav();
      await user.click(screen.getByRole("button", { name: "My workspace" }));

      expect(screen.getByRole("menuitem", { name: "Settings" })).toHaveAttribute(
        "href",
        "/settings",
      );
    });

    it.each([
      { account: "admin", auth: adminSession() },
      { account: "member", auth: memberSession() },
    ])("opens Settings from the workspace menu for a $account", async ({ auth }) => {
      const user = userEvent.setup();
      renderNav({ at: "/search", auth });

      expect(screen.queryByRole("link", { name: "Settings" })).not.toBeInTheDocument();
      await user.click(screen.getByRole("button", { name: "My workspace" }));
      await user.click(screen.getByRole("menuitem", { name: "Settings" }));
      await waitFor(() =>
        expect(screen.getByTestId("rail-location")).toHaveTextContent("/settings"),
      );
    });

    it("sends the wiki link out to the docs site", async () => {
      const user = userEvent.setup();
      renderNav();
      await user.click(screen.getByRole("button", { name: "My workspace" }));

      expect(screen.getByRole("menuitem", { name: /Docs/ })).toHaveAttribute(
        "href",
        "https://www.printstash.org/docs/",
      );
    });
  });

  describe("what a member may reach", () => {
    it("shows the 3D printer icon on the admin's Printers link", () => {
      renderNav({ auth: adminSession() });

      const link = screen.getByRole("link", { name: "Printers" });
      expect(link).toHaveAttribute("href", "/printers");
      expect(link.querySelector("svg")).toHaveClass("lucide-printer-3d");
    });

    it("leaves printers out for a member", () => {
      // A member who clicks it is bounced straight back, which reads as the app
      // being broken rather than as the page being off-limits.
      renderNav({ auth: memberSession() });

      expect(screen.queryByRole("link", { name: /Printers/i })).toBeNull();
    });
  });

  describe("the current destination", () => {
    it("keeps Pending reachable from a nested inbox route", () => {
      renderNav({ at: "/inbox/41" });

      expect(screen.getByRole("link", { name: "Pending" })).toHaveAttribute("href", "/inbox");
    });

    it("does not mark the vault on a different route", () => {
      renderNav({ at: "/inbox" });

      expect(screen.getByRole("link", { name: "Library" })).not.toHaveAttribute("aria-current");
    });

    it("returns the brand link to the remembered collection", () => {
      localStorage.setItem("printstash.last.collection.1", "Calibration/Boats");
      renderNav({ at: "/settings", auth: adminSession({ verified: true }) });

      expect(screen.getByRole("link", { name: "PrintStash" })).toHaveAttribute(
        "href",
        "/?c=Calibration%2FBoats",
      );
    });

    it("does not expose another account's saved collection or an unowned legacy hint", () => {
      localStorage.setItem("printstash.last.collection.1", "Calibration/Boats");
      localStorage.setItem("printstash.last.collection", "Old private folder");
      renderNav({ at: "/settings", auth: memberSession({ verified: true }) });

      expect(screen.getByRole("link", { name: "PrintStash" })).toHaveAttribute(
        "href",
        "/?type=all",
      );
    });

    it("does not expose a stored path for an unverified account", () => {
      localStorage.setItem("printstash.last.collection.1", "Calibration/Boats");
      renderNav({ at: "/settings", auth: adminSession({ verified: false }) });

      expect(screen.getByRole("link", { name: "PrintStash" })).toHaveAttribute("href", "/");
    });

    it("returns focus to the account button after Escape", async () => {
      const user = userEvent.setup();
      renderNav();
      const account = screen.getByRole("button", { name: "My workspace" });
      await user.click(account);

      await user.keyboard("{Escape}");

      await waitFor(() => expect(screen.queryByRole("menu")).not.toBeInTheDocument());
      expect(account).toHaveFocus();
    });
  });

  describe("keyboard help", () => {
    it("lists the supported library shortcut", async () => {
      const user = userEvent.setup();
      renderNav();

      await user.click(screen.getByRole("button", { name: "Keyboard shortcuts" }));

      const dialog = screen.getByRole("dialog", { name: "Keyboard shortcuts" });
      expect(await within(dialog).findByText("Search panel")).toBeVisible();
    });
  });

  describe("the pending-imports badge", () => {
    it("counts what is waiting", async () => {
      renderNav({ pending: 2 });

      expect(await screen.findByText("2")).toBeInTheDocument();
    });

    it("shows no badge when nothing is waiting", async () => {
      renderNav();

      await waitFor(() => expect(screen.queryByText("0")).toBeNull());
    });

    it("counts nothing for a signed-out visitor", async () => {
      // The inbox is per-account; a count with no account behind it is somebody
      // else's.
      const { requests } = renderNav({
        auth: adminSession({ user: null }),
        pending: 1,
      });

      await waitFor(() =>
        expect(requests().some((call) => call.url.includes("inbox"))).toBe(false),
      );
    });
  });

  describe("the print requests entry", () => {
    const summary = "GET /api/v1/print-requests/summary";

    it("counts the open requests", async () => {
      renderNav({ routes: { [summary]: json({ visible: true, open: 4 }) } });
      const entry = await screen.findByRole("link", { name: /Requests/ });
      expect(entry).toHaveAttribute("href", "/requests");
      expect(entry).toHaveTextContent("4");
    });

    it("caps a count that would not fit", async () => {
      renderNav({ routes: { [summary]: json({ visible: true, open: 120 }) } });
      expect(await screen.findByText("99+")).toBeInTheDocument();
    });

    it("stays away from an account that never shared", async () => {
      const { requests } = renderNav({
        routes: { [summary]: json({ visible: false, open: 0 }) },
      });
      await waitFor(() =>
        expect(requests().map(({ url }) => url)).toContain("/api/v1/print-requests/summary"),
      );
      expect(screen.queryByRole("link", { name: /Requests/ })).toBeNull();
    });
  });

  describe("who is signed in", () => {
    it("names the signed-in user", () => {
      renderNav();

      expect(screen.getByText("admin")).toBeInTheDocument();
    });

    it("offers a way out", async () => {
      const user = userEvent.setup();
      const logout = vi.fn<() => Promise<void>>().mockResolvedValue(undefined);
      renderNav({ auth: adminSession({ logout }) });

      await user.click(screen.getByRole("button", { name: "My workspace" }));
      await user.click(screen.getByRole("menuitem", { name: "Log out" }));

      expect(logout).toHaveBeenCalled();
    });

    it("offers a way in to a signed-out visitor", () => {
      renderNav({ auth: adminSession({ user: null }) });

      expect(screen.getByRole("link", { name: /Sign in/i })).toHaveAttribute("href", "/login");
    });
  });
});
