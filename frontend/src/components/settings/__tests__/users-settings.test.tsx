/**
 * People first: the list says how far each account reaches, and each account has a page.
 *
 * Creating somebody ends on their page because a new member can open nothing yet, and an
 * account still being written has to survive a background read of the same list.
 */
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import * as settingsFormat from "@/components/settings/settings-format";
import { aUser } from "@/test-support/account";
import { json, memberSession, type RouteTable } from "@/test-support/render";
import { IdleIntersectionObserver, renderSettings } from "@/test-support/settings";

const LIST = "/settings?section=access";
const MAKER = "/settings?section=access&user=2";
const ADMIN = aUser({ id: 1, username: "admin", is_superuser: true, email: "admin@example.test" });

function renderPeople(at = LIST, users = [ADMIN, aUser()], routes: RouteTable = {}) {
  return renderSettings({
    at,
    routes: {
      "GET /api/v1/admin/users": () => json(users),
      "GET /api/v1/admin/user-access": () =>
        json({ printer_count: 3, users: [{ user_id: 2, collections: 1, printers: 2 }] }),
      "GET /api/v1/admin/users/2/collections": () => json({ items: [], next_cursor: null }),
      "GET /api/v1/admin/users/2/printers": () => json([]),
      ...routes,
    },
  });
}

const person = (name: string) => screen.findByRole("row", { name });

async function chooseAction(name: string, action: string) {
  await userEvent.click(await screen.findByRole("button", { name: `More actions for ${name}` }));
  await userEvent.click(await screen.findByRole("menuitem", { name: action }));
}

async function openCreate() {
  await person("admin");
  await userEvent.click(screen.getByRole("button", { name: "Create user" }));
  return within(await screen.findByRole("dialog", { name: "Create user" }));
}

function fillUser(dialog: ReturnType<typeof within>, username: string, password = "Password123") {
  const write = (label: string, value: string) =>
    fireEvent.change(dialog.getByLabelText(label), { target: { value } });
  write("Username", username);
  write("Initial password", password);
  write("Confirm password", password);
}

beforeEach(() => vi.stubGlobal("IntersectionObserver", IdleIntersectionObserver));
afterEach(() => vi.unstubAllGlobals());

describe("UsersSettings", () => {
  describe("the list of people", () => {
    it("does not reformat the list while editing account credentials", async () => {
      renderPeople();
      await within(await person("maker")).findByText("1 collection");
      const dates = vi.spyOn(settingsFormat, "formatDate");
      try {
        const dialog = await openCreate();
        fillUser(dialog, "new-maker");
        await userEvent.click(dialog.getByRole("button", { name: "Cancel" }));

        await chooseAction("maker", "Reset password");
        fireEvent.change(await screen.findByLabelText("New password"), {
          target: { value: "Replacement123" },
        });

        expect(dates).not.toHaveBeenCalled();
      } finally {
        dates.mockRestore();
      }
    });

    it("says how much a member can open", async () => {
      renderPeople();

      const row = within(await person("maker"));

      expect(await row.findByText("1 collection")).toBeVisible();
      expect(row.getByText("2 of 3 printers")).toBeVisible();
      expect(row.getByText("Member")).toBeVisible();
    });

    it("says that an administrator opens everything", async () => {
      renderPeople();

      const row = within(await person("admin"));

      expect(row.getAllByText("Everything")).toHaveLength(2);
      expect(row.getByText("Admin")).toBeVisible();
    });

    it("says None for a member without any access", async () => {
      renderPeople(LIST, undefined, {
        "GET /api/v1/admin/user-access": () =>
          json({ printer_count: 3, users: [{ user_id: 2, collections: 0, printers: 0 }] }),
      });

      expect(await within(await person("maker")).findAllByText("None")).toHaveLength(2);
    });

    it("marks the account that is signed in", async () => {
      renderPeople();

      expect(within(await person("admin")).getByText("You")).toBeVisible();
    });

    it("marks a disabled account", async () => {
      renderPeople(LIST, [ADMIN, aUser({ is_active: false })]);

      expect(within(await person("maker")).getByText("Disabled")).toBeVisible();
    });

    it("opens the page of the person chosen", async () => {
      renderPeople();
      await person("maker");

      await userEvent.click(screen.getByRole("button", { name: "Open maker" }));

      expect(await screen.findByRole("heading", { name: "maker", level: 2 })).toBeVisible();
      expect(screen.queryByRole("table", { name: "Users" })).toBeNull();
    });

    it("keeps the list when only the access counts fail", async () => {
      renderPeople(LIST, undefined, {
        "GET /api/v1/admin/user-access": () => json({ detail: "unavailable" }, 503),
      });

      expect(await screen.findByRole("alert")).toHaveTextContent(
        "What each person can open could not be loaded.",
      );
      expect(await person("maker")).toBeVisible();
    });

    it("retries an unavailable list without claiming it empty", async () => {
      const app = renderPeople(LIST, undefined, {
        "GET /api/v1/admin/users": () => json({ detail: "unavailable" }, 503),
      });
      const failure = await screen.findByRole("alert");
      expect(failure).toHaveTextContent("Users could not be loaded.");
      expect(screen.queryByRole("table", { name: "Users" })).toBeNull();

      app.route({ "GET /api/v1/admin/users": () => json([aUser()]) });
      await userEvent.click(within(failure).getByRole("button", { name: "Retry" }));

      expect(await person("maker")).toBeVisible();
    });

    it("is not offered to a member", async () => {
      const app = renderSettings({ at: LIST, auth: memberSession() });

      await screen.findByRole("navigation", { name: "Settings sections" });

      expect(screen.queryByRole("button", { name: "Create user" })).toBeNull();
      expect(app.requests().some(({ url }) => url.includes("/admin/"))).toBe(false);
    });
  });

  describe("one person's page", () => {
    it("shows an administrator without anything to choose", async () => {
      renderPeople(MAKER, [ADMIN, aUser({ is_superuser: true })]);

      expect(await screen.findByText("Administrators can open everything")).toBeVisible();
      expect(screen.queryByRole("group", { name: "Printers" })).toBeNull();
    });

    it("goes back to everyone", async () => {
      renderPeople(MAKER);
      await screen.findByRole("heading", { name: "maker", level: 2 });

      await userEvent.click(
        within(screen.getByRole("main")).getByRole("button", { name: "Users" }),
      );

      expect(await person("admin")).toBeVisible();
    });

    it("says that a deleted account no longer exists", async () => {
      renderPeople("/settings?section=access&user=99");

      expect(await screen.findByText("This account no longer exists.")).toBeVisible();
    });

    it("lists everyone for a person nobody can name", async () => {
      renderPeople("/settings?section=access&user=nobody");

      expect(await person("maker")).toBeVisible();
    });
  });

  describe("creating an account", () => {
    it("sends the account the administrator described", async () => {
      const app = renderPeople();
      app.route({ "POST /api/v1/admin/users": () => json(aUser({ id: 3, username: "kim" })) });
      const dialog = await openCreate();
      fillUser(dialog, "kim");
      fireEvent.change(dialog.getByLabelText(/^Email\s*\(optional\)/), {
        target: { value: "kim@example.test" },
      });

      await userEvent.click(dialog.getByRole("button", { name: "Create" }));

      await waitFor(() => expect(app.requestsWithMethod("POST")).toHaveLength(1));
      expect(JSON.parse(app.requestsWithMethod("POST")[0].body)).toEqual({
        username: "kim",
        password: "Password123",
        email: "kim@example.test",
      });
    });

    it("opens the new person's page to choose their access", async () => {
      const app = renderPeople();
      const created = aUser({ id: 3, username: "kim" });
      app.route({
        "POST /api/v1/admin/users": () => json(created),
        "GET /api/v1/admin/users": () => json([ADMIN, aUser(), created]),
        "GET /api/v1/admin/users/3/collections": () => json({ items: [], next_cursor: null }),
        "GET /api/v1/admin/users/3/printers": () => json([]),
      });
      const dialog = await openCreate();
      fillUser(dialog, "kim");

      await userEvent.click(dialog.getByRole("button", { name: "Create" }));

      expect(await screen.findByRole("heading", { name: "kim", level: 2 })).toBeVisible();
    });

    it("refuses a password below the minimum length", async () => {
      const app = renderPeople();
      const dialog = await openCreate();
      fillUser(dialog, "kim", "short");

      await userEvent.click(dialog.getByRole("button", { name: "Create" }));

      expect(app.requestsWithMethod("POST")).toHaveLength(0);
      expect(screen.getByRole("dialog", { name: "Create user" })).toBeVisible();
    });

    it("blocks a password confirmation that does not match", async () => {
      renderPeople();
      const dialog = await openCreate();
      fillUser(dialog, "kim");

      fireEvent.change(dialog.getByLabelText("Confirm password"), {
        target: { value: "Password124" },
      });

      expect(dialog.getByText("Passwords do not match.")).toBeVisible();
      expect(dialog.getByLabelText("Confirm password")).toBeInvalid();
    });

    it("retains a failed draft without an automatic retry", async () => {
      const app = renderPeople();
      app.route({ "POST /api/v1/admin/users": () => json({ detail: "Command unavailable" }, 503) });
      const dialog = await openCreate();
      fillUser(dialog, "kim");

      await userEvent.click(dialog.getByRole("button", { name: "Create" }));

      expect(
        await screen.findByText("The server had a problem. Try again in a moment."),
      ).toBeVisible();
      expect(dialog.getByLabelText("Username")).toHaveValue("kim");
      expect(dialog.getByLabelText("Initial password")).toHaveValue("Password123");
      expect(app.requestsWithMethod("POST")).toHaveLength(1);
    });

    it("preserves a draft through a background refresh", async () => {
      const app = renderPeople();
      const dialog = await openCreate();
      fillUser(dialog, "kim");
      app.route({ "GET /api/v1/admin/users": () => json([ADMIN, aUser({ username: "renamed" })]) });

      await act(async () => {
        await app.client.refetchQueries({ queryKey: ["admin", "users"] });
      });

      expect(dialog.getByLabelText("Username")).toHaveValue("kim");
      expect(dialog.getByLabelText("Initial password")).toHaveValue("Password123");
    });

    it("preserves a newer draft after the earlier account is created", async () => {
      const answer = Promise.withResolvers<Response>();
      const app = renderPeople();
      app.route({ "POST /api/v1/admin/users": () => answer.promise });
      const dialog = await openCreate();
      fillUser(dialog, "kim");
      await userEvent.click(dialog.getByRole("button", { name: "Create" }));
      await waitFor(() => expect(app.requestsWithMethod("POST")).toHaveLength(1));
      fireEvent.change(dialog.getByLabelText("Username"), { target: { value: "next" } });

      await act(async () => answer.resolve(json(aUser({ username: "kim" }))));
      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
      await userEvent.click(
        within(screen.getByRole("main")).getByRole("button", { name: "Users" }),
      );
      const reopened = await openCreate();

      expect(reopened.getByLabelText("Username")).toHaveValue("next");
      expect(JSON.parse(app.requestsWithMethod("POST")[0].body).username).toBe("kim");
    });
  });

  describe("changing an account", () => {
    it.each([
      {
        label: "promotes a member",
        user: aUser(),
        action: "Make admin",
        body: { is_superuser: true },
      },
      {
        label: "takes the admin role away",
        user: aUser({ is_superuser: true }),
        action: "Remove admin",
        body: { is_superuser: false },
      },
      {
        label: "enables a disabled account",
        user: aUser({ is_active: false }),
        action: "Enable",
        body: { is_active: true },
      },
    ])("$label", async ({ user, action, body }) => {
      const app = renderPeople(LIST, [ADMIN, user]);
      app.route({ "PATCH /api/v1/admin/users/2": () => json(user) });

      await chooseAction("maker", action);

      await waitFor(() => expect(app.requestsWithMethod("PATCH")).toHaveLength(1));
      expect(JSON.parse(app.requestsWithMethod("PATCH")[0].body)).toEqual(body);
    });

    it("disables an account rather than deleting it", async () => {
      const app = renderPeople();
      app.route({ "DELETE /api/v1/admin/users/2": () => json(null, 204) });

      await chooseAction("maker", "Disable");

      await waitFor(() => expect(app.requestsWithMethod("DELETE")).toHaveLength(1));
      expect(app.requestsWithMethod("DELETE")[0].url).toMatch(/\/admin\/users\/2$/);
    });

    it("asks before deleting an account", async () => {
      const app = renderPeople();

      await chooseAction("maker", "Delete user…");

      expect(await screen.findByRole("dialog", { name: "Delete user" })).toBeVisible();
      expect(app.requestsWithMethod("DELETE")).toHaveLength(0);
    });

    it("returns to the list after deleting the person on screen", async () => {
      const app = renderPeople(MAKER);
      await chooseAction("maker", "Delete user…");
      app.route({
        "DELETE /api/v1/admin/users/2?remove=true": () => json(null, 204),
        "GET /api/v1/admin/users": () => json([ADMIN]),
      });

      await userEvent.click(
        within(screen.getByRole("dialog")).getByRole("button", { name: "Delete user" }),
      );

      expect(await person("admin")).toBeVisible();
      expect(screen.queryByRole("row", { name: "maker" })).toBeNull();
    });

    it("keeps the account when deletion fails", async () => {
      const app = renderPeople();
      app.route({
        "DELETE /api/v1/admin/users/2?remove=true": () => json({ detail: "unavailable" }, 503),
      });
      await chooseAction("maker", "Delete user…");
      const dialog = screen.getByRole("dialog", { name: "Delete user" });

      await userEvent.click(within(dialog).getByRole("button", { name: "Delete user" }));

      expect(await within(dialog).findByRole("alert")).toBeVisible();
      expect(dialog).toBeVisible();
    });

    it("does not offer to delete the account that is signed in", async () => {
      renderPeople();
      await userEvent.click(await screen.findByRole("button", { name: "More actions for admin" }));

      expect(await screen.findByRole("menuitem", { name: "Disable" })).toBeVisible();
      expect(screen.queryByRole("menuitem", { name: "Delete user…" })).toBeNull();
    });
  });

  describe("resetting a password", () => {
    async function openReset() {
      await userEvent.click(await screen.findByRole("button", { name: "Reset password" }));
      return within(await screen.findByRole("dialog", { name: "Reset password" }));
    }

    it("sends what the administrator typed", async () => {
      const app = renderPeople(MAKER);
      app.route({ "POST /api/v1/admin/users/2/password": () => json(aUser()) });
      const dialog = await openReset();
      await userEvent.type(dialog.getByLabelText("New password"), "Password123");

      await userEvent.click(dialog.getByRole("button", { name: "Reset password" }));

      await waitFor(() => expect(app.requestsWithMethod("POST")).toHaveLength(1));
      expect(JSON.parse(app.requestsWithMethod("POST")[0].body)).toEqual({
        password: "Password123",
      });
    });

    it("starts from the list as well", async () => {
      renderPeople();

      await chooseAction("maker", "Reset password");

      expect(await screen.findByText("Set a new password for maker.")).toBeVisible();
    });

    it("stays blocked below the minimum length", async () => {
      renderPeople(MAKER);
      const dialog = await openReset();

      await userEvent.type(dialog.getByLabelText("New password"), "short");

      expect(dialog.getByRole("button", { name: "Reset password" })).toBeDisabled();
    });

    it("preserves a newer password after an earlier reset completes", async () => {
      const answer = Promise.withResolvers<Response>();
      const app = renderPeople(MAKER);
      app.route({ "POST /api/v1/admin/users/2/password": () => answer.promise });
      const dialog = await openReset();
      const field = dialog.getByLabelText("New password");
      fireEvent.change(field, { target: { value: "OldPassword123" } });
      await userEvent.click(dialog.getByRole("button", { name: "Reset password" }));
      await waitFor(() => expect(app.requestsWithMethod("POST")).toHaveLength(1));
      fireEvent.change(field, { target: { value: "NextPassword123" } });

      await act(async () => answer.resolve(json(aUser())));
      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
      const reopened = await openReset();

      expect(reopened.getByLabelText("New password")).toHaveValue("NextPassword123");
    });
  });
});
