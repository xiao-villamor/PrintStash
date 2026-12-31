/*
 * Taking up a prepared snapshot, or a restore that stopped, in a page that did not start it.
 *
 * After a crash the database may already be the restored one and know no repository, so
 * nothing here may depend on the repository list.
 */

import "@testing-library/jest-dom/vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { json } from "@/test-support/render";
import { IdleIntersectionObserver } from "@/test-support/settings";
import {
  SNAPSHOTS_API,
  aPreparedSnapshot,
  dialog,
  openSnapshots,
  overview,
  prepared,
  press,
  sent,
} from "@/test-support/snapshots";

const EMPTY = { [`GET ${SNAPSHOTS_API}`]: overview([]) };
const RESTORE = `POST ${SNAPSHOTS_API}/exports/export-one/restore`;
const CONFIRMED = {
  url: `${SNAPSHOTS_API}/exports/export-one/restore`,
  body: { confirmed: true },
};
const INTERRUPTED = aPreparedSnapshot({ interrupted: true, repository_name: null });

const ready = () => screen.findByRole("list", { name: "Ready to restore" });

beforeEach(() => {
  vi.stubGlobal("IntersectionObserver", IdleIntersectionObserver);
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("SnapshotSettings", () => {
  describe("taking up what was prepared before", () => {
    it("restores a snapshot prepared before the page was opened", async () => {
      vi.stubGlobal("location", { ...window.location, reload: vi.fn<() => void>() });
      const app = await openSnapshots({
        ...EMPTY,
        ...prepared(aPreparedSnapshot()),
        [RESTORE]: json({ backup_id: "d".repeat(12), restored_files: 3, lost_credentials: [] }),
      });
      const row = within(await ready()).getByRole("listitem");
      expect(row).toHaveTextContent(/Jan 15, 2026/);
      expect(row).toHaveTextContent(/Shelf disk/);
      expect(row).toHaveTextContent(/Available until Jan 17, 2026/);

      await userEvent.click(within(row).getByRole("button", { name: "Restore" }));
      const question = await dialog("Restore this snapshot?");
      expect(question).toHaveTextContent("Snapshot from: Shelf disk");
      expect(sent(app, "POST")).toEqual([]);
      await userEvent.click(within(question).getByRole("button", { name: "Restore" }));

      await waitFor(() => expect(sent(app, "POST")).toEqual([CONFIRMED]));
    });

    it("tells two prepared snapshots apart", async () => {
      const other = aPreparedSnapshot({ export_id: "export-two", repository_name: "Off-site" });
      const app = await openSnapshots({
        ...EMPTY,
        ...prepared(aPreparedSnapshot(), other),
        [`POST ${SNAPSHOTS_API}/exports/`]: json({ detail: "backup_operation_in_progress" }, 409),
      });
      const second = within(await ready()).getAllByRole("listitem")[1]!;

      await userEvent.click(within(second).getByRole("button", { name: "Restore" }));
      const question = await dialog("Restore this snapshot?");
      expect(question).toHaveTextContent("Snapshot from: Off-site");
      await userEvent.click(within(question).getByRole("button", { name: "Restore" }));

      expect(await within(question).findByRole("alert")).toHaveTextContent(
        /^Another backup task is still running/,
      );
      expect(sent(app, "POST")).toEqual([
        { url: `${SNAPSHOTS_API}/exports/export-two/restore`, body: { confirmed: true } },
      ]);
    });

    it("asks again before it finishes an interrupted restore", async () => {
      vi.stubGlobal("location", { ...window.location, reload: vi.fn<() => void>() });
      const app = await openSnapshots({
        ...EMPTY,
        ...prepared(INTERRUPTED),
        [RESTORE]: json({ backup_id: "d".repeat(12), restored_files: 3, lost_credentials: [] }),
      });
      expect(await screen.findByRole("region", { name: "A restore did not finish" })).toBeVisible();
      expect(screen.queryByRole("list", { name: "Ready to restore" })).toBeNull();

      await press("Finish restore");
      const question = await dialog("Finish this restore?");
      expect(question).toHaveTextContent("Everything added or changed since then is lost");
      expect(sent(app, "POST")).toEqual([]);
      await userEvent.click(within(question).getByRole("button", { name: "Finish restore" }));

      await waitFor(() => expect(sent(app, "POST")).toEqual([CONFIRMED]));
    });

    it("directs a damaged interrupted restore to the recovery guide", async () => {
      await openSnapshots({
        ...EMPTY,
        ...prepared(INTERRUPTED),
        [RESTORE]: json({ detail: "rustic_export_changed" }, 409),
      });
      await press("Finish restore");
      const question = await dialog("Finish this restore?");
      await userEvent.click(within(question).getByRole("button", { name: "Finish restore" }));
      expect(await within(question).findByRole("alert")).toHaveTextContent(
        "Follow the disaster recovery guide",
      );
    });

    it("offers to finish a restore that has just stopped halfway", async () => {
      const app = await openSnapshots({
        ...EMPTY,
        ...prepared(aPreparedSnapshot()),
        [RESTORE]: json({ detail: "restore_database_state_unknown" }, 409),
      });
      await userEvent.click(within(await ready()).getByRole("button", { name: "Restore" }));
      const question = await dialog("Restore this snapshot?");
      app.route(prepared(INTERRUPTED));

      await userEvent.click(within(question).getByRole("button", { name: "Restore" }));

      const unfinished = await dialog("Finish this restore?");
      expect(within(unfinished).getByRole("alert")).toHaveTextContent(
        /^PrintStash cannot confirm how far the restore got/,
      );
      expect(within(unfinished).getByRole("button", { name: "Finish restore" })).toBeEnabled();
    });

    it("does not hide that prepared snapshots could not be read", async () => {
      const app = await openSnapshots({
        ...EMPTY,
        [`GET ${SNAPSHOTS_API}/exports`]: json({ detail: "vault_busy" }, 503),
      });
      const failure = await screen.findByRole("alert", {
        name: "Could not load the prepared snapshots.",
      });
      app.route(prepared(aPreparedSnapshot()));

      await userEvent.click(within(failure).getByRole("button", { name: "Retry" }));

      expect(await ready()).toBeVisible();
    });
  });
});
