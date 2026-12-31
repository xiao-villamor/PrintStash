/*
 * Creating, checking and recovering snapshots.
 *
 * A restore replaces the whole installation. These tests assert the exact request each
 * step sends, and that the restore itself is not sent before its confirmation.
 */

import "@testing-library/jest-dom/vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { json } from "@/test-support/render";
import { IdleIntersectionObserver } from "@/test-support/settings";
import {
  MADE_ON,
  REPOSITORY_ID,
  SNAPSHOTS_API,
  SNAPSHOT_ID,
  aPreparedSnapshot,
  aReplica,
  aRepository,
  accepted,
  anEntry,
  choose,
  dialog,
  finished,
  openRepository,
  overview,
  page,
  prepared,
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
  describe("working with snapshots", () => {
    it("lists the snapshot it has just created", async () => {
      const app = await openRepository(aRepository(), {
        [`GET ${SNAPSHOTS_API}/repositories/`]: page(),
        [`POST ${SNAPSHOTS_API}/repositories/`]: accepted("create-1"),
        ...finished("create-1"),
      });
      await screen.findByText("No snapshots to show");
      app.route({ [`GET ${SNAPSHOTS_API}/repositories/`]: page(anEntry()) });

      await press("Create snapshot");

      const row = await screen.findByRole("row", { name: MADE_ON });
      expect(row).toHaveTextContent(SNAPSHOT_ID.slice(0, 10));
      expect(within(row).getByText("100 MB")).toBeVisible();
      expect(within(row).getByText("5 MB new")).toBeVisible();
      expect(sent(app, "POST")).toEqual([
        { url: `${SNAPSHOTS_API}/repositories/${REPOSITORY_ID}/create`, body: { revision: 4 } },
      ]);
    });

    it("says that the second copy is still being made", async () => {
      const app = await openRepository(aRepository(), {
        [`POST ${SNAPSHOTS_API}/repositories/`]: accepted("create-copied"),
        ...finished("create-copied"),
      });
      await screen.findByRole("row", { name: MADE_ON });
      app.route({
        [`GET ${SNAPSHOTS_API}`]: overview([aRepository(), aReplica({ latest_outcome: "queued" })]),
      });

      await press("Create snapshot");

      expect(
        await screen.findByText("Snapshot created. Its second copy is still being made."),
      ).toBeVisible();
    });

    it("marks a snapshot that failed its last check, even if it passed before", async () => {
      await openRepository(aRepository(), {
        [`GET ${SNAPSHOTS_API}/repositories/`]: page(
          anEntry({
            verified_at: "2026-01-16T12:00:00",
            failed_check_at: "2026-01-17T12:00:00",
          }),
        ),
      });

      const row = await screen.findByRole("row", { name: MADE_ON });

      expect(within(row).getByText(/^Failed its check on Jan 17, 2026/)).toBeVisible();
      expect(within(row).queryByText(/^Checked/)).toBeNull();
    });

    it("explains why a snapshot was not created", async () => {
      await openRepository(aRepository(), {
        [`POST ${SNAPSHOTS_API}/repositories/`]: accepted("create-failed"),
        ...finished("create-failed", { state: "failed", error: "rustic_source_changed" }),
      });

      await press("Create snapshot");

      expect(await screen.findByText(/^A library file is missing or changed/)).toBeVisible();
    });

    it("looks for the snapshots a repository already holds", async () => {
      const app = await openRepository(aRepository({ enabled: false }), {
        [`POST ${SNAPSHOTS_API}/repositories/`]: accepted("refresh-1"),
        ...finished("refresh-1"),
      });

      await press("Look for snapshots");

      expect(await screen.findByText("Snapshot list updated.")).toBeVisible();
      expect(sent(app, "POST")).toEqual([
        { url: `${SNAPSHOTS_API}/repositories/${REPOSITORY_ID}/refresh`, body: { revision: 4 } },
      ]);
    });

    it("checks all the data of a repository", async () => {
      const app = await openRepository(aRepository(), {
        [`POST ${SNAPSHOTS_API}/repositories/`]: accepted("check-1"),
        ...finished("check-1"),
      });

      await choose("Shelf disk", "Check all data");

      expect(await screen.findByText("All repository data is fine.")).toBeVisible();
      expect(sent(app, "POST")).toEqual([
        { url: `${SNAPSHOTS_API}/repositories/${REPOSITORY_ID}/check`, body: { revision: 4 } },
      ]);
    });

    it("checks one snapshot", async () => {
      const app = await openRepository(aRepository(), {
        [`POST ${SNAPSHOTS_API}/repositories/`]: accepted("verify-1"),
        ...finished("verify-1"),
      });

      await choose(MADE_ON, "Check this snapshot");

      expect(await screen.findByText("The snapshot can be restored.")).toBeVisible();
      expect(sent(app, "POST")).toEqual([
        {
          url: `${SNAPSHOTS_API}/repositories/${REPOSITORY_ID}/verify`,
          body: { revision: 4, snapshot_id: SNAPSHOT_ID },
        },
      ]);
    });

    it("retries a copy that failed", async () => {
      const replica = aReplica({
        problems: [{ kind: "copy", code: "rustic_timeout", at: "2026-01-15T12:00:00" }],
        latest_outcome: "completed",
        revision: 2,
      });
      const app = await openRepository(aRepository(), {
        [`GET ${SNAPSHOTS_API}`]: overview([aRepository(), replica]),
        [`POST ${SNAPSHOTS_API}/repositories/`]: accepted("retry-1"),
        ...finished("retry-1"),
      });

      await press("Retry copy");

      expect(await screen.findByText("Copy finished.")).toBeVisible();
      expect(sent(app, "POST")).toEqual([
        { url: `${SNAPSHOTS_API}/repositories/${replica.id}/retry`, body: { revision: 2 } },
      ]);
    });

    it("shows the snapshots of the repository chosen", async () => {
      const replica = aReplica();
      await openRepository(aRepository(), {
        [`GET ${SNAPSHOTS_API}`]: overview([aRepository(), replica]),
        [`GET ${SNAPSHOTS_API}/repositories/${replica.id}/entries`]: page(),
      });
      await screen.findByRole("row", { name: MADE_ON });

      await userEvent.selectOptions(screen.getByLabelText("Repository"), "Off-site");

      expect(await screen.findByText("No snapshots to show")).toBeVisible();
    });

    it("pages to the older snapshots", async () => {
      const older = anEntry({ snapshot_id: "e".repeat(64), created_at: "2025-12-01T12:00:00" });
      const app = await openRepository(aRepository(), {
        [`GET ${SNAPSHOTS_API}/repositories/${REPOSITORY_ID}/entries?offset=0`]: json({
          items: [anEntry()],
          total: 26,
        }),
        [`GET ${SNAPSHOTS_API}/repositories/${REPOSITORY_ID}/entries?offset=25`]: json({
          items: [older],
          total: 26,
        }),
      });

      await press("Next page");

      expect(await screen.findByRole("row", { name: /^Dec 1, 2025/ })).toBeVisible();
      expect(screen.getByRole("button", { name: "Next page" })).toBeDisabled();
      expect(app.requestsWithMethod("GET").map(({ url }) => url)).toContain(
        `${SNAPSHOTS_API}/repositories/${REPOSITORY_ID}/entries?offset=25&limit=25`,
      );
    });
  });

  describe("recovering a snapshot", () => {
    const EXPORTED = {
      [`POST ${SNAPSHOTS_API}/repositories/`]: accepted("export-1"),
      ...finished("export-1", { result: { export_id: "export-one" } }),
      ...prepared(aPreparedSnapshot()),
    };
    const RESTORE = `POST ${SNAPSHOTS_API}/exports/export-one/restore`;
    const RESTORED = { backup_id: "d".repeat(32), restored_files: 3, lost_credentials: [] };

    it("restores only after the prepared snapshot is confirmed", async () => {
      const reload = vi.fn<() => void>();
      vi.stubGlobal("location", { ...window.location, reload });
      const app = await openRepository(aRepository({ enabled: false }), {
        ...EXPORTED,
        [RESTORE]: json(RESTORED),
      });
      await press("Prepare restore");
      const question = await dialog("Restore this snapshot?");
      expect(question).toHaveTextContent(SNAPSHOT_ID.slice(0, 10));
      expect(question).toHaveTextContent("Everything added or changed since then is lost");
      expect(sent(app, "POST")).toEqual([
        {
          url: `${SNAPSHOTS_API}/repositories/${REPOSITORY_ID}/export`,
          body: { revision: 4, snapshot_id: SNAPSHOT_ID },
        },
      ]);

      await userEvent.click(within(question).getByRole("button", { name: "Restore" }));

      await waitFor(() =>
        expect(sent(app, "POST").at(-1)).toEqual({
          url: `${SNAPSHOTS_API}/exports/export-one/restore`,
          body: { confirmed: true },
        }),
      );
      await waitFor(() => expect(reload).toHaveBeenCalledTimes(1), { timeout: 3_000 });
    });

    it("keeps the prepared snapshot at hand when the question is closed", async () => {
      const app = await openRepository(aRepository(), EXPORTED);
      await press("Prepare restore");
      const question = await dialog("Restore this snapshot?");

      await userEvent.click(within(question).getByRole("button", { name: "Cancel" }));

      await waitFor(() => expect(question).not.toBeInTheDocument());
      const kept = await screen.findByRole("list", { name: "Ready to restore" });
      await userEvent.click(within(kept).getByRole("button", { name: "Restore" }));
      expect(await dialog("Restore this snapshot?")).toBeVisible();
      expect(sent(app, "POST")).toHaveLength(1);
    });

    it("lists the credentials the restore could not bring back", async () => {
      await openRepository(aRepository(), {
        ...EXPORTED,
        [RESTORE]: json({
          ...RESTORED,
          lost_credentials: [{ kind: "printer", name: "Bench printer" }],
        }),
      });
      await press("Prepare restore");
      const question = await dialog("Restore this snapshot?");

      await userEvent.click(within(question).getByRole("button", { name: "Restore" }));

      expect(await screen.findByText("Printer: Bench printer")).toBeVisible();
    });

    it("asks to prepare the snapshot again once its copy expired", async () => {
      const app = await openRepository(aRepository(), {
        ...EXPORTED,
        [RESTORE]: json({ detail: "rustic_export_expired" }, 409),
      });
      await press("Prepare restore");
      const question = await dialog("Restore this snapshot?");
      app.route(prepared());

      await userEvent.click(within(question).getByRole("button", { name: "Restore" }));

      expect(await screen.findByText(/^The prepared copy is no longer available/)).toBeVisible();
      await waitFor(() => expect(question).not.toBeInTheDocument());
      expect(screen.queryByRole("list", { name: "Ready to restore" })).toBeNull();
    });

    it("keeps the question open with the reason a restore was refused", async () => {
      await openRepository(aRepository(), {
        ...EXPORTED,
        [RESTORE]: json({ detail: "rustic_storage_mismatch" }, 409),
      });
      await press("Prepare restore");
      const question = await dialog("Restore this snapshot?");

      await userEvent.click(within(question).getByRole("button", { name: "Restore" }));

      expect(await within(question).findByRole("alert")).toHaveTextContent(
        /^This snapshot comes from a PrintStash that kept its files elsewhere/,
      );
    });

    it("downloads a snapshot as an ordinary backup file", async () => {
      vi.stubGlobal(
        "URL",
        Object.assign(URL, {
          createObjectURL: vi.fn<typeof URL.createObjectURL>(() => "blob:snapshot"),
          revokeObjectURL: vi.fn<typeof URL.revokeObjectURL>(),
        }),
      );
      const saved: string[] = [];
      vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(
        function (this: HTMLAnchorElement) {
          saved.push(this.download);
        },
      );
      await openRepository(aRepository(), {
        ...EXPORTED,
        [`GET ${SNAPSHOTS_API}/exports/export-one/download`]: new Response("archive", {
          headers: { "content-disposition": 'attachment; filename="printstash-backup.tar.gz"' },
        }),
      });

      await choose(MADE_ON, "Download");

      expect(await screen.findByText("Backup download started.")).toBeVisible();
      expect(saved).toEqual(["printstash-backup.tar.gz"]);
    });
  });
});
