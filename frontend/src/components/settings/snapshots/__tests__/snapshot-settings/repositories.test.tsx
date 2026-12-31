/*
 * Managing the encrypted repositories of incremental backups.
 *
 * A repository opened for recovery may belong to another installation, so nothing is
 * written to it before it is confirmed, and a failed read is never shown as empty.
 */

import "@testing-library/jest-dom/vitest";
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { json, memberSession } from "@/test-support/render";
import { IdleIntersectionObserver, renderSettings } from "@/test-support/settings";
import {
  REPOSITORY_ID,
  RUSTIC_ID,
  SNAPSHOTS_API,
  aReplica,
  aRepository,
  choose,
  dialog,
  openRepository,
  openSnapshots,
  overview,
  press,
  sent,
} from "@/test-support/snapshots";

beforeEach(() => {
  vi.stubGlobal("IntersectionObserver", IdleIntersectionObserver);
  vi.spyOn(Date.prototype, "getTimezoneOffset").mockReturnValue(0);
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("SnapshotSettings", () => {
  describe("managing a repository", () => {
    it("allows writing only after the repository is confirmed", async () => {
      const app = await openRepository(aRepository({ enabled: false }), {
        [`PATCH ${SNAPSHOTS_API}/repositories/`]: json(aRepository({ revision: 5 })),
      });
      await press("Allow new snapshots");
      const question = await dialog("Write to Shelf disk?");
      expect(within(question).getByText(RUSTIC_ID)).toBeVisible();
      const allow = within(question).getByRole("button", { name: "Allow new snapshots" });
      expect(allow).toBeDisabled();

      await userEvent.click(within(question).getByRole("checkbox"));
      app.route({ [`GET ${SNAPSHOTS_API}`]: overview([aRepository({ revision: 5 })]) });
      await userEvent.click(allow);

      expect(await screen.findByRole("button", { name: "Create snapshot" })).toBeEnabled();
      expect(sent(app, "PATCH")).toEqual([
        {
          url: `${SNAPSHOTS_API}/repositories/${REPOSITORY_ID}`,
          body: { revision: 4, enabled: true, automatic: false, time_utc: "02:00" },
        },
      ]);
    });

    it("saves the daily time in UTC", async () => {
      vi.spyOn(Date.prototype, "getTimezoneOffset").mockReturnValue(-60);
      const app = await openRepository(aRepository(), {
        [`PATCH ${SNAPSHOTS_API}/repositories/`]: json(
          aRepository({ revision: 5, automatic: true }),
        ),
      });
      await choose("Shelf disk", "Daily snapshots…");
      const form = await dialog("Daily snapshots of Shelf disk");
      await userEvent.click(within(form).getByRole("switch"));

      fireEvent.change(within(form).getByLabelText("Time"), { target: { value: "04:30" } });
      await userEvent.click(within(form).getByRole("button", { name: "Save" }));

      await waitFor(() =>
        expect(sent(app, "PATCH").map(({ body }) => body)).toEqual([
          { revision: 4, enabled: true, automatic: true, time_utc: "03:30" },
        ]),
      );
    });

    it("keeps the daily time typed when somebody else changed the repository", async () => {
      await openRepository(aRepository({ automatic: true }), {
        [`PATCH ${SNAPSHOTS_API}/repositories/`]: json({ detail: "rustic_revision_changed" }, 409),
      });
      await choose("Shelf disk", "Daily snapshots…");
      const form = await dialog("Daily snapshots of Shelf disk");
      fireEvent.change(within(form).getByLabelText("Time"), { target: { value: "04:30" } });

      await userEvent.click(within(form).getByRole("button", { name: "Save" }));

      expect(await within(form).findByText(/Someone changed this repository/)).toBeVisible();
      expect(within(form).getByLabelText("Time")).toHaveValue("04:30");
    });

    it("makes a repository read only, without its daily snapshot", async () => {
      const app = await openRepository(aRepository({ automatic: true }), {
        [`PATCH ${SNAPSHOTS_API}/repositories/`]: json(aRepository({ enabled: false })),
      });

      await choose("Shelf disk", "Make read only");

      await waitFor(() =>
        expect(sent(app, "PATCH").map(({ body }) => body)).toEqual([
          { revision: 4, enabled: false, automatic: false, time_utc: "02:00" },
        ]),
      );
    });

    it("disconnects a repository after saying its files stay", async () => {
      const app = await openRepository(aRepository(), {
        [`DELETE ${SNAPSHOTS_API}/repositories/`]: json(null, 204),
      });
      await choose("Shelf disk", "Disconnect");
      const question = await dialog("Disconnect Shelf disk?");
      expect(question).toHaveTextContent("Its files stay where they are");
      expect(question).toHaveTextContent(
        "PrintStash can no longer delete its old snapshots, even if you open it again",
      );
      expect(sent(app, "DELETE")).toEqual([]);
      app.route({ [`GET ${SNAPSHOTS_API}`]: overview([]) });

      await userEvent.click(within(question).getByRole("button", { name: "Disconnect" }));

      expect(await screen.findByText("No repositories yet")).toBeVisible();
      expect(sent(app, "DELETE")).toEqual([
        { url: `${SNAPSHOTS_API}/repositories/${REPOSITORY_ID}?revision=4`, body: null },
      ]);
    });

    it("says which second copies a disconnected one stops following", async () => {
      await openRepository(aRepository(), {
        [`GET ${SNAPSHOTS_API}`]: overview([aRepository(), aReplica()]),
      });

      await choose("Off-site", "Disconnect");

      expect(await dialog("Disconnect Off-site?")).toHaveTextContent(
        "It also stops being the second copy of Shelf disk",
      );
    });

    it("suggests the password instead of disconnecting a locked repository", async () => {
      await openRepository(aRepository({ state: "locked", enabled: false }));

      await choose("Shelf disk", "Disconnect");

      expect(await dialog("Disconnect Shelf disk?")).toHaveTextContent(
        "To avoid this, enter the missing password instead",
      );
    });

    it("does not warn about a repository that was never set up", async () => {
      await openRepository(aRepository({ state: "failed", rustic_id: null, enabled: false }));

      await choose("Shelf disk", "Disconnect");

      expect(await dialog("Disconnect Shelf disk?")).not.toHaveTextContent("delete its old");
    });

    it.each([
      { shows: "On the same disk as your library", repository: { same_disk: true } },
      { shows: "Password missing", repository: { state: "locked" as const } },
      { shows: "Last task failed", repository: { latest_outcome: "failed" as const } },
      { shows: "Read only", repository: { enabled: false } },
      {
        shows: "There is not enough free space",
        repository: { error_code: "rustic_storage_full" },
      },
    ])("says '$shows' on the repository", async ({ shows, repository }) => {
      await openRepository(aRepository(repository));

      const row = await screen.findByRole("row", { name: "Shelf disk" });

      expect(within(row).getByText(new RegExp(`^${shows}`))).toBeVisible();
    });

    it.each([
      { kind: "snapshot", code: "rustic_storage_full", shows: "The snapshot of" },
      { kind: "copy", code: "rustic_timeout", shows: "The copy of" },
      { kind: "check", code: "rustic_timeout", shows: "The data check of" },
      { kind: "damage", code: "rustic_repository_damaged", shows: "Some repository data" },
      { kind: "contents", code: "rustic_export_invalid", shows: "A snapshot failed its check" },
    ] as const)(
      "keeps warning about a failed $kind after later work succeeds",
      async ({ kind, code, shows }) => {
        await openRepository(
          aRepository({
            latest_outcome: "completed",
            problems: [{ kind, code, at: "2026-01-15T12:00:00" }],
          }),
        );

        const row = await screen.findByRole("row", { name: "Shelf disk" });

        expect(within(row).getByText("Needs attention")).toBeVisible();
        expect(within(row).getByText(new RegExp(`^${shows}.*Jan 15, 2026`))).toBeVisible();
      },
    );

    it("gives the reason of a failure once", async () => {
      await openRepository(
        aRepository({
          latest_outcome: "failed",
          error_code: "rustic_storage_full",
          problems: [{ kind: "snapshot", code: "rustic_storage_full", at: "2026-01-15T12:00:00" }],
        }),
      );

      const row = await screen.findByRole("row", { name: "Shelf disk" });

      expect(within(row).getAllByText(/There is not enough free space/)).toHaveLength(1);
    });

    it("shows when the last snapshot was made", async () => {
      await openRepository(aRepository({ last_snapshot_at: "2026-01-15T12:00:00" }));

      const row = await screen.findByRole("row", { name: "Shelf disk" });

      expect(within(row).getByText(/^Last snapshot: Jan 15, 2026/)).toBeVisible();
    });

    it("waits for work the server was doing before the page opened", async () => {
      await openRepository(
        aRepository({ latest_job_id: "scheduled", latest_outcome: "publishing" }),
      );

      const row = await screen.findByRole("row", { name: "Shelf disk" });

      expect(within(row).getByText("Working")).toBeVisible();
      expect(within(row).getByRole("button", { name: "Create snapshot" })).toBeDisabled();
    });
  });

  describe("when it cannot be used", () => {
    it("explains why incremental backups are unavailable", async () => {
      await openSnapshots({
        [`GET ${SNAPSHOTS_API}`]: overview([], { available: false, reason: "rustic_unavailable" }),
      });

      expect(await screen.findByText(/^This server does not include Rustic/)).toBeVisible();
      expect(screen.queryByRole("button", { name: "Create repository" })).toBeNull();
      expect(screen.getByRole("button", { name: "Back up now" })).toBeEnabled();
    });

    it("does not call a failed read an empty list", async () => {
      const app = await openSnapshots({
        [`GET ${SNAPSHOTS_API}`]: json({ detail: "unavailable" }, 503),
      });
      const failure = await screen.findByRole("alert", {
        name: "Could not load incremental backups.",
      });
      expect(screen.queryByText("No repositories yet")).toBeNull();
      app.route({ [`GET ${SNAPSHOTS_API}`]: overview([]) });

      await userEvent.click(within(failure).getByRole("button", { name: "Retry" }));

      expect(await screen.findByText("No repositories yet")).toBeVisible();
    });

    it("does not call unread snapshots an empty repository", async () => {
      await openRepository(aRepository(), {
        [`GET ${SNAPSHOTS_API}/repositories/`]: json({ detail: "unavailable" }, 503),
      });

      expect(await screen.findByText("Could not load the snapshots.")).toBeVisible();
      expect(screen.queryByText("No snapshots to show")).toBeNull();
    });

    it("asks the server for nothing without administrator rights", async () => {
      const app = renderSettings({ at: "/settings?section=backup", auth: memberSession() });
      await screen.findAllByRole("button");

      expect(app.requests().filter(({ url }) => url.startsWith(SNAPSHOTS_API))).toEqual([]);
      expect(screen.queryByText("Incremental backups")).toBeNull();
    });
  });
});
