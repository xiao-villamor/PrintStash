/*
 * Setting up an encrypted repository for incremental backups.
 *
 * Its password is shown once and PrintStash cannot recover it, so these tests assert
 * that nothing is created before it is saved, that a repeated setup keeps it, and that
 * it does not outlive the session.
 */

import "@testing-library/jest-dom/vitest";
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { clearLogin } from "@/lib/auth-store";
import { aStorageConnection } from "@/test-support/factories";
import { json } from "@/test-support/render";
import { IdleIntersectionObserver } from "@/test-support/settings";
import {
  REPOSITORY_ID,
  SNAPSHOTS_API,
  aRepository,
  accepted,
  choose,
  dialog,
  finished,
  openRepository,
  openSnapshots,
  overview,
  press,
  sent,
} from "@/test-support/snapshots";

const PASSWORD = "generated-password-one";
const SAVED = { name: "I saved this password somewhere else" };

beforeEach(() => {
  vi.stubGlobal("IntersectionObserver", IdleIntersectionObserver);
  vi.spyOn(Date.prototype, "getTimezoneOffset").mockReturnValue(0);
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("SnapshotSettings", () => {
  describe("setting up a repository", () => {
    const PASSWORD_ROUTE = { [`POST ${SNAPSHOTS_API}/password`]: json({ password: PASSWORD }) };

    it("creates a local repository once its password is saved elsewhere", async () => {
      const app = await openSnapshots({
        ...PASSWORD_ROUTE,
        [`POST ${SNAPSHOTS_API}/repositories`]: accepted("setup-local"),
        ...finished("setup-local"),
      });
      await press("Create repository");
      const form = await dialog("Create a repository");
      expect(await within(form).findByText(PASSWORD)).toBeVisible();
      const submit = within(form).getByRole("button", { name: "Create repository" });
      expect(submit).toBeDisabled();
      expect(within(form).getByText("/data/repositories/printstash")).toBeVisible();

      await userEvent.click(within(form).getByRole("checkbox", SAVED));
      await userEvent.click(submit);

      expect(await screen.findByText("Repository created.")).toBeVisible();
      expect(sent(app, "POST").at(-1)).toEqual({
        url: `${SNAPSHOTS_API}/repositories`,
        body: {
          mode: "create",
          name: "Snapshots",
          location: "printstash",
          connection_id: null,
          primary_id: null,
          password: PASSWORD,
          confirmed: true,
        },
      });
      expect(screen.queryByText(PASSWORD)).toBeNull();
    });

    it("offers only S3 storage that receives backups", async () => {
      const app = await openSnapshots({
        ...PASSWORD_ROUTE,
        [`POST ${SNAPSHOTS_API}/repositories`]: accepted("setup-remote"),
        ...finished("setup-remote"),
        "GET /api/v1/storage-connections": json([
          aStorageConnection({ id: 7, name: "Garage" }),
          aStorageConnection({ id: 8, name: "Only library", purpose: "library" }),
          aStorageConnection({ id: 9, name: "Paused", enabled: false }),
          aStorageConnection({ id: 10, name: "Files", kind: "webdav" }),
        ]),
      });
      await press("Create repository");
      const form = await dialog("Create a repository");
      const target = within(form).getByLabelText("Keep it in");
      await within(target).findByRole("option", { name: "Garage" });
      expect(within(target).getAllByRole("option")).toHaveLength(2);

      await userEvent.selectOptions(target, "Garage");
      expect(within(form).getByText("Garage · printstash")).toBeVisible();
      await userEvent.click(await within(form).findByRole("checkbox", SAVED));
      await userEvent.click(within(form).getByRole("button", { name: "Create repository" }));

      await screen.findByText("Repository created.");
      expect(sent(app, "POST").at(-1)?.body).toMatchObject({ connection_id: 7 });
    });

    it("opens an existing repository with its password", async () => {
      const app = await openSnapshots({
        [`POST ${SNAPSHOTS_API}/repositories`]: accepted("setup-open"),
        ...finished("setup-open"),
      });
      await press("Open existing");
      const form = await dialog("Open an existing repository");

      await userEvent.type(within(form).getByLabelText("Repository password"), "kept-elsewhere");
      await userEvent.click(within(form).getByRole("button", { name: "Open repository" }));

      expect(await screen.findByText("Repository opened, read only.")).toBeVisible();
      expect(sent(app, "POST")).toEqual([
        {
          url: `${SNAPSHOTS_API}/repositories`,
          body: expect.objectContaining({ mode: "open", password: "kept-elsewhere" }),
        },
      ]);
    });

    it("adds a second copy of a repository", async () => {
      const app = await openRepository(aRepository(), {
        ...PASSWORD_ROUTE,
        [`POST ${SNAPSHOTS_API}/repositories`]: accepted("setup-replica"),
        ...finished("setup-replica"),
      });
      await choose("Shelf disk", "Add a second copy…");
      const form = await dialog("Second copy of Shelf disk");

      await userEvent.click(await within(form).findByRole("checkbox", SAVED));
      await userEvent.click(within(form).getByRole("button", { name: "Create repository" }));

      await screen.findByText("Repository created.");
      expect(sent(app, "POST").at(-1)?.body).toMatchObject({
        primary_id: REPOSITORY_ID,
        location: "printstash-copy",
      });
    });

    it.each(["../outside", "", "with space", "-leading"])(
      "refuses the folder name '%s'",
      async (name) => {
        const app = await openSnapshots(PASSWORD_ROUTE);
        await press("Create repository");
        const form = await dialog("Create a repository");
        await userEvent.click(await within(form).findByRole("checkbox", SAVED));

        fireEvent.change(within(form).getByLabelText("Folder name"), { target: { value: name } });

        expect(within(form).getByRole("alert")).toHaveTextContent(/^Use letters, numbers/);
        expect(within(form).getByRole("button", { name: "Create repository" })).toBeDisabled();
        expect(sent(app, "POST")).toEqual([{ url: `${SNAPSHOTS_API}/password`, body: null }]);
      },
    );

    it("keeps the saved password when setup has to be repeated", async () => {
      const failed = aRepository({
        location: "printstash",
        rustic_id: null,
        state: "failed",
        enabled: false,
        revision: 1,
      });
      const app = await openSnapshots({
        ...PASSWORD_ROUTE,
        [`POST ${SNAPSHOTS_API}/repositories`]: accepted("setup-failed"),
        ...finished("setup-failed", { state: "failed", error: "rustic_location_unwritable" }),
        [`DELETE ${SNAPSHOTS_API}/repositories/`]: json(null, 204),
      });
      await press("Create repository");
      const form = await dialog("Create a repository");
      await userEvent.click(await within(form).findByRole("checkbox", SAVED));
      app.route({ [`GET ${SNAPSHOTS_API}`]: overview([failed]) });
      await userEvent.click(within(form).getByRole("button", { name: "Create repository" }));
      expect(await within(form).findByText(/Check that its disk is mounted/)).toBeVisible();
      app.route({
        [`POST ${SNAPSHOTS_API}/repositories`]: accepted("setup-again"),
        ...finished("setup-again"),
      });

      await userEvent.click(within(form).getByRole("button", { name: "Create repository" }));

      await screen.findByText("Repository created.");
      expect(sent(app, "DELETE")).toEqual([
        { url: `${SNAPSHOTS_API}/repositories/${REPOSITORY_ID}?revision=1`, body: null },
      ]);
      expect(sent(app, "POST").map(({ body }) => body?.password)).toEqual([
        undefined,
        PASSWORD,
        PASSWORD,
      ]);
    });

    it("asks for another password when the first request failed", async () => {
      const app = await openSnapshots({
        [`POST ${SNAPSHOTS_API}/password`]: json({ detail: "unavailable" }, 503),
      });
      await press("Create repository");
      const form = await dialog("Create a repository");
      await within(form).findByRole("alert");
      app.route(PASSWORD_ROUTE);

      await userEvent.click(within(form).getByRole("button", { name: "Create a password" }));

      expect(await within(form).findByText(PASSWORD)).toBeVisible();
    });

    it("drops the password when the session ends", async () => {
      await openSnapshots(PASSWORD_ROUTE);
      await press("Create repository");
      await screen.findByText(PASSWORD);

      act(() => clearLogin());

      await waitFor(() => expect(screen.queryByText(PASSWORD)).toBeNull());
    });
  });
});
