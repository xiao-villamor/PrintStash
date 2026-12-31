/*
 * Entering the missing password of a repository that is already listed.
 *
 * It is the only way back that keeps the second copies and the right to delete old
 * snapshots, so a wrong password must leave the repository there to try again.
 */

import "@testing-library/jest-dom/vitest";
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { clearLogin } from "@/lib/auth-store";
import { IdleIntersectionObserver } from "@/test-support/settings";
import {
  REPOSITORY_ID,
  RUSTIC_ID,
  SNAPSHOTS_API,
  aRepository,
  accepted,
  dialog,
  finished,
  openRepository,
  overview,
  press,
  sent,
} from "@/test-support/snapshots";

const LOCKED = aRepository({ state: "locked", enabled: false });
const UNLOCK = `POST ${SNAPSHOTS_API}/repositories/${REPOSITORY_ID}/unlock`;

beforeEach(() => {
  vi.stubGlobal("IntersectionObserver", IdleIntersectionObserver);
  vi.spyOn(Date.prototype, "getTimezoneOffset").mockReturnValue(0);
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

async function enter(password: string) {
  await press("Enter password");
  const form = await dialog("Enter the password of Shelf disk");
  await userEvent.type(within(form).getByLabelText("Repository password"), password);
  return form;
}

describe("SnapshotSettings", () => {
  describe("entering a missing password", () => {
    it("opens the listed repository read only", async () => {
      const app = await openRepository(LOCKED, {
        [UNLOCK]: accepted("unlock-1"),
        ...finished("unlock-1"),
      });
      const form = await enter("kept-elsewhere");
      expect(within(form).getByText(RUSTIC_ID)).toBeVisible();
      app.route({
        [`GET ${SNAPSHOTS_API}`]: overview([aRepository({ enabled: false, revision: 5 })]),
      });

      await userEvent.click(within(form).getByRole("button", { name: "Open repository" }));

      expect(await screen.findByText("Repository opened, read only.")).toBeVisible();
      await waitFor(() => expect(form).not.toBeInTheDocument());
      expect(sent(app, "POST")).toEqual([
        {
          url: `${SNAPSHOTS_API}/repositories/${REPOSITORY_ID}/unlock`,
          body: { revision: 4, password: "kept-elsewhere" },
        },
      ]);
    });

    it("keeps the question open when the password is wrong", async () => {
      await openRepository(LOCKED, {
        [UNLOCK]: accepted("unlock-wrong"),
        ...finished("unlock-wrong", { state: "failed", error: "rustic_password_rejected" }),
      });
      const form = await enter("not-this-one");

      await userEvent.click(within(form).getByRole("button", { name: "Open repository" }));

      expect(await within(form).findByRole("alert")).toHaveTextContent(
        "The password does not open this repository.",
      );
      expect(within(form).getByRole("button", { name: "Open repository" })).toBeEnabled();
    });

    it("asks for a password before sending anything", async () => {
      await openRepository(LOCKED);

      await press("Enter password");

      const form = await dialog("Enter the password of Shelf disk");
      expect(within(form).getByRole("button", { name: "Open repository" })).toBeDisabled();
    });

    it("drops the password when the session ends", async () => {
      await openRepository(LOCKED);
      const form = await enter("kept-elsewhere");

      act(() => clearLogin());

      await waitFor(() => expect(form).not.toBeInTheDocument());
    });

    it("offers no password for a repository whose identity is unknown", async () => {
      await openRepository(aRepository({ state: "locked", enabled: false, rustic_id: null }));

      const row = await screen.findByRole("row", { name: "Shelf disk" });

      expect(within(row).queryByRole("button", { name: "Enter password" })).toBeNull();
      expect(within(row).getByText(/^Its setup never finished/)).toBeVisible();
    });
  });
});
