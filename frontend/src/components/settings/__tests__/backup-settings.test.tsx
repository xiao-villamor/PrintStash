/*
 * Backups: whether the library is protected, when and where copies are made, and
 * the archives a person can go back to.
 *
 * Restoring replaces the database and every stored file, and a deleted archive may
 * be the last one, so these tests assert the exact source each request names. One
 * bar saves the schedule, the retention and every destination, although the server
 * keeps them in separate documents: a part it acknowledged must survive the failure
 * of the next one.
 */

import "@testing-library/jest-dom/vitest";
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { SettingsPanel } from "@/components/settings-panel";
import type { BackupRun, LostCredential } from "@/lib/api/backup";
import { clearLogin, emitUnauthorized, isLoggedIn, storeLogin } from "@/lib/auth-store";
import { backupCatalogKeys } from "@/lib/queries/settings-backup-catalog";
import { storageConnectionKeys } from "@/lib/queries/settings-storage";
import { queryKeys } from "@/lib/query-client";
import { listTasks, syncImportJobs } from "@/lib/task-center";
import { aJob, aStorageConnection } from "@/test-support/factories";
import { json, memberSession, type RouteTable } from "@/test-support/render";
import { IdleIntersectionObserver, VAULT_CONFIG, renderSettings } from "@/test-support/settings";
import type { JobStatus } from "@/types";

/** A row and its dialogs are named by the moment the backup was made. */
const MADE_ON = /^Jan 15, 2026/;

const saveBar = () => screen.queryByRole("region", { name: "Unsaved changes" });

async function openMenu() {
  await userEvent.click(await screen.findByRole("button", { name: /^More actions for/ }));
  return screen.findByRole("menu");
}

async function chooseFromMenu(action: string) {
  await userEvent.click(within(await openMenu()).getByRole("menuitem", { name: action }));
}

function aBackupRun(
  run: Partial<BackupRun> = {},
  copy: Partial<BackupRun["destinations"][number]> = {},
): BackupRun {
  return {
    id: "run-1",
    backup_id: "2026-01-01T000000Z",
    outcome: "completed",
    created_at: "2026-01-15T12:00:00Z",
    archive_sha256: "a".repeat(64),
    destinations: [
      {
        id: "copy-1",
        run_id: "run-1",
        name: "Off-site",
        kind: "connection",
        outcome: "completed",
        error_code: null,
        published_at: "2026-01-15T12:00:00Z",
        verified_at: null,
        ...copy,
      },
    ],
    ...run,
  };
}

function clockOffset(minutes: number) {
  vi.spyOn(Date.prototype, "getTimezoneOffset").mockReturnValue(minutes);
}

beforeEach(() => {
  vi.stubGlobal("IntersectionObserver", IdleIntersectionObserver);
  window.localStorage.clear();
  clockOffset(0);
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("BackupSettings", () => {
  describe("backups", () => {
    const BACKUP = {
      backup_id: "2026-01-01T000000Z",
      created_at: "2026-01-15T12:00:00Z",
      location: "local",
      app_version: "0.12.1",
      file_count: 42,
      size_bytes: 1024 * 1024,
      storage_backend: "local",
      namespace: "vault-backups",
      source_ref: "local-source-ref",
      provider_ref: "local",
      key: "printstash-backups/2026-01-01T000000Z.tar.gz",
      prefix: "printstash-backups/",
      archive_sha256: "a".repeat(64),
    };

    /**
     * A manual backup is a Job: the POST only queues it, and the new backup is
     * the Job's result. Ids are distinct per test because the Task Center keeps
     * a terminal Job's outcome for the life of the module.
     */
    function backupRoutes(
      jobId: string,
      job: Partial<JobStatus> = {},
      fileCount = BACKUP.file_count,
    ): RouteTable {
      return {
        "POST /api/v1/backups": json({ job_id: jobId, state: "queued", message: "queued" }),
        "GET /api/v1/jobs": json([
          aJob({
            job_id: jobId,
            kind: "backups.create",
            result: {
              backup_id: BACKUP.backup_id,
              created_at: BACKUP.created_at,
              location: BACKUP.location,
              app_version: BACKUP.app_version,
              file_count: fileCount,
              size_bytes: BACKUP.size_bytes,
              storage_backend: BACKUP.storage_backend,
              namespace: BACKUP.namespace,
              source_ref: BACKUP.source_ref,
              provider_ref: BACKUP.provider_ref,
              outcome: "completed",
            },
            ...job,
          }),
        ]),
      };
    }

    it("distinguishes an unavailable backup catalog from empty storage", async () => {
      renderSettings({
        at: "/settings?section=backup",
        routes: { "GET /api/v1/backups/sources": json({ detail: "unavailable" }, 503) },
      });
      const status = await screen.findByRole("region", { name: "Backup status" });
      expect(await within(status).findByText("Could not load backup sources.")).toBeVisible();
      expect(screen.queryByText("No backups to restore")).toBeNull();
    });
    it("recovers the owned backup catalog explicitly", async () => {
      const app = renderSettings({
        at: "/settings?section=backup",
        routes: { "GET /api/v1/backups/sources": json({ detail: "unavailable" }, 503) },
      });
      await screen.findAllByText("Could not load backup sources.");
      app.route({ "GET /api/v1/backups/sources": json([BACKUP]) });
      await userEvent.click(screen.getByRole("button", { name: "Refresh backups" }));
      expect(await screen.findByRole("row", { name: MADE_ON })).toBeVisible();
      expect(screen.queryByText("Could not load backup sources.")).toBeNull();
      expect(app.requestsWithMethod("POST")).toHaveLength(0);
    });
    it("refreshes the run history from its tab", async () => {
      const app = renderSettings({
        at: "/settings?section=backup",
        routes: { "GET /api/v1/backups/runs": json([]) },
      });
      await userEvent.click(await screen.findByRole("tab", { name: "Run history" }));
      await screen.findByText(/No backup runs recorded yet/);
      app.route({ "GET /api/v1/backups/runs": json([aBackupRun({ outcome: "running" })]) });

      await userEvent.click(screen.getByRole("button", { name: "Refresh backups" }));

      expect(await screen.findByRole("article")).toBeVisible();
    });
    it.each([
      { says: "Checked", copy: { verified_at: "2026-01-16T12:00:00Z" } },
      { says: "Not checked", copy: { verified_at: null } },
      { says: "The copy in Off-site failed.", copy: { outcome: "failed" as const } },
    ])("says $says for the copies of a run", async ({ says, copy }) => {
      renderSettings({
        at: "/settings?section=backup",
        routes: {
          "GET /api/v1/backups/sources": json([BACKUP]),
          "GET /api/v1/backups/runs": json([aBackupRun({}, copy)]),
        },
      });
      const row = await screen.findByRole("row", { name: MADE_ON });
      expect(await within(row).findByText(says)).toBeVisible();
    });
    it("preserves an unsaved backup retention during refresh", async () => {
      const app = renderSettings({ at: "/settings?section=backup" });
      await screen.findByText("No backups to restore");
      const retention = screen.getByLabelText("Keep local backups for");
      await userEvent.clear(retention);
      await userEvent.type(retention, "14");
      await userEvent.click(screen.getByRole("button", { name: "Refresh backups" }));
      await waitFor(() =>
        expect(
          app.requestsWithMethod("GET").filter((row) => row.url === "/api/v1/backups/sources"),
        ).toHaveLength(2),
      );
      await screen.findByText("No backups to restore");
      expect(retention).toHaveValue(14);
    });
    it("preserves an unsaved backup schedule during refresh", async () => {
      renderSettings({ at: "/settings?section=backup" });
      await screen.findByText("No backups to restore");
      await userEvent.click(screen.getByLabelText("Back up every day"));
      const schedule = screen.getByLabelText("Time");
      fireEvent.change(schedule, { target: { value: "04:30" } });
      await userEvent.click(screen.getByRole("button", { name: "Refresh backups" }));
      await screen.findByText("No backups to restore");
      expect(schedule).toHaveValue("04:30");
      expect(screen.getByLabelText("Back up every day")).toBeChecked();
    });
    it("blocks backup policy until configuration is available", async () => {
      renderSettings({
        at: "/settings?section=backup",
        routes: { "GET /api/v1/config": json({ detail: "unavailable" }, 503) },
      });
      await screen.findByText("No backups to restore");
      expect(await screen.findByText("Could not load backup settings.")).toBeVisible();
      expect(screen.getByLabelText("Back up every day")).toBeDisabled();
      expect(screen.getByLabelText("Keep local backups for")).toBeDisabled();
      expect(saveBar()).toBeNull();
    });
    it("cancels an abandoned backup catalog read", async () => {
      const held = Promise.withResolvers<Response>();
      let signal: AbortSignal | null | undefined;
      const app = renderSettings({
        at: "/settings?section=backup",
        routes: {
          "GET /api/v1/backups/sources": (_url, init) => {
            signal = init?.signal;
            return held.promise;
          },
        },
      });
      await waitFor(() => expect(signal).toBeDefined());
      app.unmount();
      await act(async () => {
        held.resolve(json([]));
        await held.promise;
      });
      expect(signal?.aborted).toBe(true);
    });
    it("hides denied backup rows after refresh", async () => {
      const app = renderSettings({
        at: "/settings?section=backup",
        routes: { "GET /api/v1/backups/sources": json([BACKUP]) },
      });
      await chooseFromMenu("Delete backup");
      expect(screen.getByRole("dialog")).toBeVisible();
      app.route({ "GET /api/v1/backups/sources": json({ detail: "forbidden" }, 403) });
      // A refresh can also originate from another observer while confirmation is open.
      await act(async () => {
        await app.client.invalidateQueries();
      });
      await screen.findAllByText("Could not load backup sources.");
      await waitFor(() => expect(screen.queryByRole("row", { name: MADE_ON })).toBeNull());
      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
      expect(app.requestsWithMethod("DELETE")).toHaveLength(0);
    });
    it("distinguishes failed backup discovery from no candidates", async () => {
      renderSettings({
        at: "/settings?section=backup",
        routes: { "GET /api/v1/backups/unowned-local": json({ detail: "unavailable" }, 503) },
      });
      expect(await screen.findByText("Some backup sources could not be loaded.")).toBeVisible();
      expect(screen.queryByText("No backups to restore")).toBeNull();
    });

    it("rejects a backup confirmation after its source changed", async () => {
      const app = renderSettings({
        at: "/settings?section=backup",
        routes: {
          "GET /api/v1/backups/sources": json([BACKUP]),
          "DELETE /api/v1/backups/": json(null, 204),
        },
      });
      await chooseFromMenu("Delete backup");
      act(() =>
        app.client.setQueryData(backupCatalogKeys.owned, [
          { ...BACKUP, archive_sha256: "b".repeat(64) },
        ]),
      );
      await userEvent.click(
        within(screen.getByRole("dialog")).getByRole("button", { name: "Delete backup" }),
      );
      expect(app.requestsWithMethod("DELETE")).toHaveLength(0);
      expect(
        await screen.findByText(
          "The source changed during review. Review the latest version again.",
        ),
      ).toBeVisible();
    });
    it("keeps a deleted backup absent after an older catalog response", async () => {
      const held = Promise.withResolvers<Response>();
      let signal: AbortSignal | null | undefined;
      const app = renderSettings({
        at: "/settings?section=backup",
        routes: {
          "GET /api/v1/backups/sources": json([BACKUP]),
          "DELETE /api/v1/backups/": json(null, 204),
        },
      });
      await chooseFromMenu("Delete backup");
      app.route({
        "GET /api/v1/backups/sources": (_url, init) => {
          signal = init?.signal;
          return held.promise;
        },
      });
      let pending: Promise<void>;
      act(() => {
        pending = app.client.invalidateQueries({ queryKey: backupCatalogKeys.owned });
      });
      await waitFor(() => expect(signal).toBeDefined());
      await userEvent.click(
        within(screen.getByRole("dialog")).getByRole("button", { name: "Delete backup" }),
      );
      await waitFor(() => expect(app.requestsWithMethod("DELETE")).toHaveLength(1));
      await waitFor(() => expect(app.client.getQueryData(backupCatalogKeys.owned)).toEqual([]));
      await act(async () => {
        held.resolve(json([BACKUP]));
        await pending;
      });
      await waitFor(() => expect(screen.queryByRole("row", { name: MADE_ON })).toBeNull());
      expect(signal?.aborted).toBe(true);
    });
    it("retires backup confirmations with the private session", async () => {
      const app = renderSettings({
        at: "/settings?section=backup",
        routes: { "GET /api/v1/backups/sources": json([BACKUP]) },
      });
      await chooseFromMenu("Delete backup");
      act(() => clearLogin());
      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
      expect(app.requestsWithMethod("DELETE")).toHaveLength(0);
    });
    it("retains an accepted backup without disposed-view feedback", async () => {
      const id = "backup-disposed-view";
      const app = renderSettings({
        at: "/settings?section=backup",
        routes: backupRoutes(id, { state: "running", result: null }),
      });
      await userEvent.click(await screen.findByRole("button", { name: "Back up now" }));
      await waitFor(() => expect(listTasks().some((task) => task.jobId === id)).toBe(true));
      app.rerender(<p>Other view</p>);
      app.route(backupRoutes(id));
      await act(async () => {
        await syncImportJobs();
      });
      await waitFor(() =>
        expect(listTasks().find((task) => task.jobId === id)?.status).toBe("completed"),
      );
      expect(screen.queryByText(/Backup created —/)).toBeNull();
    });
    it("publishes acknowledged backup policy to shared configuration", async () => {
      const app = renderSettings({
        at: "/settings?section=backup",
        routes: {
          "PUT /api/v1/config": json({
            ...VAULT_CONFIG,
            edit_version: 2,
            backup_retention_days: 15,
          }),
        },
      });
      await screen.findByText("No backups to restore");
      await userEvent.clear(screen.getByLabelText("Keep local backups for"));
      await userEvent.type(screen.getByLabelText("Keep local backups for"), "14");
      await userEvent.click(screen.getByRole("button", { name: "Save changes" }));
      await waitFor(() =>
        expect(app.client.getQueryData(queryKeys.vaultConfig)).toMatchObject({
          backup_retention_days: 15,
        }),
      );
      expect(screen.getByLabelText("Keep local backups for")).toHaveValue(15);
    });

    it("retains partial policy failure without claiming full success", async () => {
      const connection = aStorageConnection({
        id: 7,
        name: "Off-site archive",
        purpose: "backup",
        manual_backup_enabled: true,
      });
      const app = renderSettings({
        at: "/settings?section=backup",
        routes: {
          "GET /api/v1/storage-connections": json([connection]),
          "PUT /api/v1/config": json({
            ...VAULT_CONFIG,
            edit_version: 2,
            automatic_backups_enabled: true,
          }),
          "PATCH /api/v1/storage-connections/7": json({ detail: "unavailable" }, 503),
        },
      });
      await screen.findByText("No backups to restore");
      await userEvent.click(screen.getByLabelText("Back up every day"));
      await userEvent.click(screen.getByLabelText("Use Off-site archive for manual backups"));
      await userEvent.click(screen.getByRole("button", { name: "Save changes" }));
      await waitFor(() =>
        expect(app.client.getQueryData(queryKeys.vaultConfig)).toMatchObject({
          automatic_backups_enabled: true,
        }),
      );
      await waitFor(() => expect(saveBar()).toBeNull());
      expect(screen.getByLabelText("Use Off-site archive for manual backups")).not.toBeChecked();
      expect(app.client.getQueryData(storageConnectionKeys.all)).toContainEqual(connection);
      expect(screen.queryByText("Backup settings saved.")).toBeNull();
      app.route({
        "PATCH /api/v1/storage-connections/7": json({
          ...connection,
          edit_version: 2,
          manual_backup_enabled: false,
        }),
      });
      await userEvent.click(screen.getByRole("button", { name: "Review current values" }));
      await userEvent.click(await screen.findByRole("button", { name: "Save revised changes" }));
      await waitFor(() =>
        expect(app.client.getQueryData(storageConnectionKeys.all)).toContainEqual({
          ...connection,
          edit_version: 2,
          manual_backup_enabled: false,
        }),
      );
      expect(app.requestsWithMethod("PATCH")).toHaveLength(2);
    });

    it("publishes an adopted backup before another listing", async () => {
      const candidate = {
        ...BACKUP,
        filename: "discovered.tar.gz",
        source_ref: "discovered-source",
      };
      const saved = { ...BACKUP, source_ref: "adopted-source" };
      const app = renderSettings({
        at: "/settings?section=backup",
        routes: {
          "GET /api/v1/backups/unowned-local": json([candidate]),
          "POST /api/v1/backups/adopt-local": json(saved),
        },
      });
      await userEvent.click(await screen.findByRole("button", { name: "Adopt backup" }));
      await userEvent.click(
        within(screen.getByRole("dialog")).getByRole("button", { name: "Adopt backup" }),
      );
      await waitFor(() =>
        expect(app.client.getQueryData(backupCatalogKeys.owned)).toEqual([saved]),
      );
      expect(screen.queryByText("discovered.tar.gz")).toBeNull();
      expect(
        app.requestsWithMethod("GET").filter((row) => row.url === "/api/v1/backups/sources"),
      ).toHaveLength(1);
    });

    it("refreshes the backup catalog when returning", async () => {
      const app = renderSettings({
        at: "/settings?section=backup",
        routes: { "GET /api/v1/backups/sources": json([BACKUP]) },
      });
      await screen.findByRole("row", { name: MADE_ON });
      app.rerender(<p>Other view</p>);
      app.route({
        "GET /api/v1/backups/sources": json([{ ...BACKUP, created_at: "2026-02-20T12:00:00Z" }]),
      });
      app.rerender(<SettingsPanel />);
      expect(await screen.findByRole("row", { name: /^Feb 20, 2026/ })).toBeVisible();
      expect(
        app.requestsWithMethod("GET").filter((row) => row.url === "/api/v1/backups/sources"),
      ).toHaveLength(2);
    });

    it("opens backup controls in their own section", async () => {
      renderSettings({ at: "/settings?section=backup" });

      expect(await screen.findByRole("button", { name: "Back up now" })).toBeVisible();
      expect(screen.getByLabelText("Upload backup archive")).toBeInTheDocument();
      await waitFor(() => expect(screen.getByLabelText("Keep local backups for")).toHaveValue(30));
    });

    it("saves backup retention from the backup section", async () => {
      const user = userEvent.setup();
      let update: unknown;
      const { requestsWithMethod } = renderSettings({
        at: "/settings?section=backup",
        routes: {
          "PUT /api/v1/config": (_url, init) => {
            update = JSON.parse(String(init?.body));
            return json({ ...VAULT_CONFIG, edit_version: 2, backup_retention_days: 14 });
          },
        },
      });

      const input = await screen.findByLabelText("Keep local backups for");
      await waitFor(() => expect(input).toBeEnabled());
      await user.clear(input);
      await user.type(input, "14");
      await user.click(screen.getByRole("button", { name: "Save changes" }));

      await waitFor(() =>
        expect(requestsWithMethod("PUT").some((call) => call.url.endsWith("/config"))).toBe(true),
      );
      expect(update).toEqual({
        automatic_backups_enabled: false,
        automatic_backup_time_utc: "02:00",
        manual_local_backup_enabled: true,
        automatic_local_backup_enabled: true,
        backup_retention_days: 14,
      });
      await waitFor(() => expect(saveBar()).toBeNull());
      expect(input).toHaveValue(14);
    });

    it.each([
      { label: "empty", value: "" },
      { label: "negative", value: "-1" },
      { label: "above the maximum", value: "366" },
    ])("refuses $label backup retention", async ({ value }) => {
      renderSettings({ at: "/settings?section=backup" });
      const input = await screen.findByLabelText("Keep local backups for");
      await waitFor(() => expect(input).toBeEnabled());

      fireEvent.change(input, { target: { value } });

      expect(screen.getByRole("button", { name: "Save changes" })).toBeDisabled();
      expect(screen.getByText("Retention must be between 0 and 365 days.")).toBeVisible();
    });

    it("saves the complete automatic-backup policy", async () => {
      const user = userEvent.setup();
      const connection = aStorageConnection({
        id: 7,
        name: "Off-site archive",
        manual_backup_enabled: true,
        automatic_backup_enabled: false,
      });
      const updates: unknown[] = [];
      const { requestsWithMethod } = renderSettings({
        at: "/settings?section=backup",
        routes: {
          "GET /api/v1/storage-connections": json([connection]),
          "PUT /api/v1/config": (_url, init) => {
            updates.push(JSON.parse(String(init?.body)));
            return json({
              ...VAULT_CONFIG,
              edit_version: 2,
              automatic_backups_enabled: true,
              automatic_backup_time_utc: "04:30",
            });
          },
          "PATCH /api/v1/storage-connections/7": (_url, init) => {
            const body = JSON.parse(String(init?.body));
            updates.push(body);
            return json({ ...connection, ...body, edit_version: 2 });
          },
        },
      });

      await user.click(await screen.findByLabelText("Back up every day"));
      await user.clear(screen.getByLabelText("Time"));
      fireEvent.change(screen.getByLabelText("Time"), {
        target: { value: "04:30" },
      });
      await user.click(screen.getByLabelText("Use local storage for manual backups"));
      await user.click(screen.getByLabelText("Use Off-site archive for automatic backups"));
      await user.click(screen.getByRole("button", { name: "Save changes" }));

      await waitFor(() => expect(requestsWithMethod("PUT")).toHaveLength(1));
      await waitFor(() => expect(requestsWithMethod("PATCH")).toHaveLength(1));
      expect(updates).toEqual(
        expect.arrayContaining([
          {
            automatic_backups_enabled: true,
            automatic_backup_time_utc: "04:30",
            manual_local_backup_enabled: false,
            automatic_local_backup_enabled: true,
            backup_retention_days: 30,
          },
          { automatic_backup_enabled: true },
        ]),
      );
    });

    it("stores the chosen local time as UTC", async () => {
      clockOffset(-120);
      const app = renderSettings({
        at: "/settings?section=backup",
        routes: {
          "GET /api/v1/config": json({ ...VAULT_CONFIG, automatic_backups_enabled: true }),
          "PUT /api/v1/config": json({ ...VAULT_CONFIG, edit_version: 2 }),
        },
      });
      const time = await screen.findByLabelText("Time");
      await waitFor(() => expect(time).toHaveValue("04:00"));
      await waitFor(() => expect(time).toBeEnabled());

      fireEvent.change(time, { target: { value: "01:30" } });
      await userEvent.click(screen.getByRole("button", { name: "Save changes" }));

      await waitFor(() => expect(app.requestsWithMethod("PUT")).toHaveLength(1));
      expect(JSON.parse(app.requestsWithMethod("PUT")[0].body)).toMatchObject({
        automatic_backup_time_utc: "23:30",
      });
    });

    it("restores the saved schedule when changes are discarded", async () => {
      const app = renderSettings({ at: "/settings?section=backup" });
      const daily = await screen.findByLabelText("Back up every day");
      await waitFor(() => expect(daily).toBeEnabled());
      await userEvent.click(daily);

      await userEvent.click(screen.getByRole("button", { name: "Discard" }));

      expect(daily).not.toBeChecked();
      expect(saveBar()).toBeNull();
      expect(app.requestsWithMethod("PUT")).toHaveLength(0);
    });

    it.each([
      { group: "Daily backups", edit: "Back up every day" },
      { group: "Where backups go", edit: "Use local storage for automatic backups" },
    ])("names $group as the group with unsaved changes", async ({ group, edit }) => {
      renderSettings({ at: "/settings?section=backup" });
      const control = await screen.findByLabelText(edit);
      await waitFor(() => expect(control).toBeEnabled());

      await userEvent.click(control);

      expect(saveBar()).toHaveTextContent(`Unsaved changes in ${group}`);
    });

    it("preserves source-only connections when saving backup policy", async () => {
      const backup = aStorageConnection({
        id: 7,
        name: "Backup destination",
        purpose: "backup",
        manual_backup_enabled: true,
      });
      const library = aStorageConnection({ id: 9, name: "Source connection", purpose: "library" });
      const app = renderSettings({
        at: "/settings?section=backup",
        routes: {
          "GET /api/v1/storage-connections": json([backup, library]),
          "PUT /api/v1/config": json({ ...VAULT_CONFIG, edit_version: 2 }),
          "PATCH /api/v1/storage-connections/7": json({
            ...backup,
            manual_backup_enabled: false,
            edit_version: 2,
          }),
        },
      });
      await screen.findByText("No backups to restore");
      await userEvent.click(screen.getByLabelText("Use Backup destination for manual backups"));
      await userEvent.click(screen.getByRole("button", { name: "Save changes" }));
      await waitFor(() =>
        expect(app.client.getQueryData(storageConnectionKeys.all)).toContainEqual({
          ...backup,
          edit_version: 2,
          manual_backup_enabled: false,
        }),
      );
      expect(app.client.getQueryData(storageConnectionKeys.all)).toContainEqual(library);
      expect(app.requestsWithMethod("PATCH")).toHaveLength(1);
    });

    it("refuses to save a manual policy without a destination", async () => {
      const user = userEvent.setup();
      const connection = aStorageConnection({ id: 7, name: "Off-site archive" });
      const { requestsWithMethod } = renderSettings({
        at: "/settings?section=backup",
        routes: { "GET /api/v1/storage-connections": json([connection]) },
      });

      await user.click(await screen.findByLabelText("Use local storage for manual backups"));
      await user.click(screen.getByLabelText("Use Off-site archive for manual backups"));
      await user.click(screen.getByRole("button", { name: "Save changes" }));

      expect(
        await screen.findByText("Select at least one manual backup destination."),
      ).toBeVisible();
      expect(requestsWithMethod("PUT")).toHaveLength(0);
      expect(requestsWithMethod("PATCH")).toHaveLength(0);
    });

    it("says so when nothing has been backed up", async () => {
      renderSettings({ at: "/settings?section=backup" });

      const status = await screen.findByRole("region", { name: "Backup status" });
      expect(await within(status).findByText("No backups yet")).toBeVisible();
      expect(screen.getByText("No backups to restore")).toBeVisible();
    });

    it("lists the backups taken", async () => {
      renderSettings({
        at: "/settings?section=backup",
        routes: { "GET /api/v1/backups/sources": json([BACKUP]) },
      });

      const row = await screen.findByRole("row", { name: MADE_ON });
      expect(within(row).getByRole("cell", { name: "This machine" })).toBeVisible();
      expect(within(row).getByRole("cell", { name: "1 MB" })).toBeVisible();
    });

    it("identifies the exact archive in its details", async () => {
      renderSettings({
        at: "/settings?section=backup",
        routes: { "GET /api/v1/backups/sources": json([BACKUP]) },
      });

      await chooseFromMenu("Details");

      const details = screen.getByRole("dialog", { name: MADE_ON });
      expect(details).toHaveTextContent("Backup ID2026-01-01T000000Z");
      expect(details).toHaveTextContent("Namespacevault-backups");
      expect(details).toHaveTextContent("Sourcelocal-source-ref");
    });

    it("sums up the latest backup", async () => {
      renderSettings({
        at: "/settings?section=backup",
        routes: {
          "GET /api/v1/backups/sources": json([
            { ...BACKUP, source_ref: "older", created_at: "2026-01-02T12:00:00Z" },
            BACKUP,
          ]),
        },
      });

      const status = await screen.findByRole("region", { name: "Backup status" });
      expect(await within(status).findByText(/Jan 15, 2026/)).toBeVisible();
      expect(status).toHaveTextContent("42 files");
    });

    it("disables unsafe backup deletion while explaining retained bytes", async () => {
      const { requestsWithMethod } = renderSettings({
        at: "/settings?section=backup",
        routes: {
          "GET /api/v1/backups/sources": json([
            {
              ...BACKUP,
              location: "opendal:sftp",
              operations: {
                catalog_purge: { allowed: false, reason: "storage_backup_ownership_required" },
                physical_delete: { allowed: false, reason: "storage_exact_delete_unavailable" },
                automatic_retention: { allowed: false, reason: "storage_retention_unsupported" },
                gc_witness: { allowed: false, reason: "storage_gc_witness_unsupported" },
              },
            },
          ]),
        },
      });
      const menu = await openMenu();
      expect(within(menu).getByRole("menuitem", { name: "Delete backup" })).toBeDisabled();
      await userEvent.click(within(menu).getByRole("menuitem", { name: "Details" }));
      const details = screen.getByRole("dialog");
      expect(details).toHaveTextContent(/Its bytes and ownership record are retained/);
      expect(details).toHaveTextContent(/Automatic retention is unavailable for this copy/);
      expect(requestsWithMethod("DELETE")).toHaveLength(0);
    });

    it("deletes the exact backup source after confirmation", async () => {
      const user = userEvent.setup();
      let deleted = false;
      const { requestsWithMethod } = renderSettings({
        at: "/settings?section=backup",
        routes: {
          "GET /api/v1/backups/sources": json([BACKUP]),
          "GET /api/v1/backups/unowned-local": () =>
            json(
              deleted
                ? []
                : [
                    {
                      ...BACKUP,
                      filename: "2026-01-01T000000Z.tar.gz",
                      source_ref: undefined,
                    },
                  ],
            ),
          "DELETE /api/v1/backups/2026-01-01T000000Z": () => {
            deleted = true;
            return json({ backup_id: BACKUP.backup_id, deleted: true });
          },
        },
      });

      await chooseFromMenu("Delete backup");
      const dialog = screen.getByRole("dialog");
      await user.click(within(dialog).getByRole("button", { name: "Delete backup" }));

      await waitFor(() =>
        expect(
          requestsWithMethod("DELETE").some((call) =>
            call.url.includes("/backups/2026-01-01T000000Z?source_ref=local-source-ref"),
          ),
        ).toBe(true),
      );
      await waitFor(() => expect(screen.queryByRole("row", { name: MADE_ON })).toBeNull());
      await waitFor(() => expect(screen.queryByText("2026-01-01T000000Z.tar.gz")).toBeNull());
    });

    it("describes deletion without restore consequences", async () => {
      const user = userEvent.setup();
      renderSettings({
        at: "/settings?section=backup",
        routes: { "GET /api/v1/backups/sources": json([BACKUP]) },
      });

      await chooseFromMenu("Delete backup");

      const dialog = screen.getByRole("dialog");
      expect(dialog).toHaveTextContent("Delete this backup copy?");
      expect(dialog).not.toHaveTextContent(
        "This replaces the current database and stored files with the selected backup.",
      );
    });

    it("labels an OpenDAL backup with its remote destination", async () => {
      renderSettings({
        at: "/settings?section=backup",
        routes: {
          "GET /api/v1/backups/sources": json([
            {
              ...BACKUP,
              location: "opendal:gdrive",
              provider_ref: "gdrive",
              source_ref: "remote-source-ref",
            },
          ]),
        },
      });

      expect(await screen.findByRole("cell", { name: /gdrive/i })).toBeVisible();
    });

    it("keeps a backup visible when deletion fails", async () => {
      const user = userEvent.setup();
      renderSettings({
        at: "/settings?section=backup",
        routes: {
          "GET /api/v1/backups/sources": json([BACKUP]),
          "DELETE /api/v1/backups/2026-01-01T000000Z": json(
            { detail: "backup_remote_delete_unverified" },
            409,
          ),
        },
      });

      await chooseFromMenu("Delete backup");
      await user.click(
        within(screen.getByRole("dialog")).getByRole("button", { name: "Delete backup" }),
      );

      expect(
        await screen.findByText(
          "This remote backup changed or couldn't be verified, so it was not deleted.",
        ),
      ).toBeVisible();
      expect(screen.getByRole("row", { name: MADE_ON, hidden: true })).toBeInTheDocument();
    });

    it("keeps same-id sources independent for exact downloads", async () => {
      const user = userEvent.setup();
      const { requests } = renderSettings({
        at: "/settings?section=backup",
        routes: {
          "GET /api/v1/backups/sources": json([
            { ...BACKUP, source_ref: "local-source", location: "local" },
            { ...BACKUP, source_ref: "s3-source", location: "s3" },
          ]),
          "GET /api/v1/backups/2026-01-01T000000Z/download": json([]),
        },
      });

      const menus = await screen.findAllByRole("button", { name: /^More actions for/ });
      await user.click(menus[0]);
      await user.click(await screen.findByRole("menuitem", { name: "Download" }));
      await waitFor(() =>
        expect(
          requests().some((call) => call.url.includes("/download?source_ref=local-source")),
        ).toBe(true),
      );
      await waitFor(() => expect(screen.queryByRole("menu")).toBeNull());
      await user.click(menus[1]);
      const download = await screen.findByRole("menuitem", { name: "Download" });
      await waitFor(() => expect(download).toBeEnabled());
      await user.click(download);
      await waitFor(() =>
        expect(requests().some((call) => call.url.includes("/download?source_ref=s3-source"))).toBe(
          true,
        ),
      );
    });

    describe.each(["en", "de"] as const)("backup sizes in %s", (locale) => {
      // A partial catalog entry reaches the formatter even when the size is missing.
      it.each([
        { label: "missing bytes", bytes: undefined, en: "...", de: "..." },
        { label: "zero", bytes: 0, en: "0 B", de: "0 B" },
        { label: "the last byte before KB", bytes: 1023, en: "1,023 B", de: "1.023 B" },
        { label: "one KB", bytes: 1024, en: "1 KB", de: "1 KB" },
        { label: "1.5 KB", bytes: 1536, en: "1.5 KB", de: "1,5 KB" },
        { label: "10.5 KB", bytes: 10752, en: "11 KB", de: "11 KB" },
        { label: "the last byte before MB", bytes: 1024 ** 2 - 1, en: "1,024 KB", de: "1.024 KB" },
        { label: "one MB", bytes: 1024 ** 2, en: "1 MB", de: "1 MB" },
      ])("shows the backup size for $label", async (entry) => {
        renderSettings({
          at: "/settings?section=backup",
          locale,
          routes: {
            "GET /api/v1/backups/sources": json([{ ...BACKUP, size_bytes: entry.bytes }]),
          },
        });

        expect(await screen.findByRole("cell", { name: entry[locale] })).toBeVisible();
      });
    });

    it("uses the singular file count for the latest backup", async () => {
      renderSettings({
        at: "/settings?section=backup",
        locale: "de",
        routes: { "GET /api/v1/backups/sources": json([{ ...BACKUP, file_count: 1 }]) },
      });
      expect(await screen.findByText(/1 Datei\b/)).toBeVisible();
    });

    it("surfaces validated legacy candidates", async () => {
      renderSettings({
        at: "/settings?section=backup",
        routes: {
          "GET /api/v1/backups/unowned-local": json([
            {
              filename: "nexus3d-backup-2025.tar.gz",
              backup_id: "legacy-1",
              created_at: "2025-01-01T00:00:00Z",
              location: "local",
              app_version: "0.11.0",
              file_count: 1,
              size_bytes: 2048,
              storage_backend: "local",
            },
          ]),
        },
      });

      expect(await screen.findByText("nexus3d-backup-2025.tar.gz")).toBeInTheDocument();
      expect(screen.getByText(/1 file ·.*v0\.11\.0/)).toBeInTheDocument();
    });

    it("surfaces validated legacy S3 candidates with their exact locator", async () => {
      renderSettings({
        at: "/settings?section=backup",
        routes: {
          "GET /api/v1/backups/unowned-s3": json([
            {
              key: "nexus3d-backups/legacy.tar.gz",
              prefix: "nexus3d-backups/",
              namespace: "printstash-bucket/nexus3d-backups",
              source_ref: "s3-source",
              archive_sha256: "a".repeat(64),
              backup_id: "legacy-1",
              created_at: "2025-01-01T00:00:00Z",
              location: "s3",
              app_version: "0.11.0",
              file_count: 1,
              size_bytes: 2048,
              storage_backend: "s3",
            },
          ]),
        },
      });

      expect(await screen.findByText("nexus3d-backups/legacy.tar.gz")).toBeInTheDocument();
      expect(screen.getByText("Namespace: printstash-bucket/nexus3d-backups")).toBeInTheDocument();
      expect(screen.getByText(/1 file ·.*v0\.11\.0/)).toBeInTheDocument();
      expect(screen.getByText(/SHA-256 a{16}/)).toBeInTheDocument();
    });

    it("adopts a validated OpenDAL candidate from its exact connection", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderSettings({
        at: "/settings?section=backup",
        routes: {
          "GET /api/v1/backups/unowned-remote": json([
            {
              connection_id: 7,
              connection_name: "Recovery Drive",
              provider: "gdrive",
              key: "gdrive/PrintStash/printstash-backups/printstash-backup-old.tar.gz",
              prefix: "gdrive/PrintStash/printstash-backups",
              namespace: "gdrive/PrintStash",
              source_ref: "remote-source",
              archive_sha256: "b".repeat(64),
              backup_id: "old",
              created_at: "2025-01-01T00:00:00Z",
              location: "opendal:gdrive",
              app_version: "0.12.1",
              file_count: 8,
              size_bytes: 2048,
              storage_backend: "local",
            },
          ]),
          "POST /api/v1/backups/adopt-remote": json({
            ...BACKUP,
            backup_id: "old",
            source_ref: "remote-source",
          }),
        },
      });

      expect(await screen.findByText(/Recovery Drive.*GDRIVE/)).toBeVisible();
      await user.click(screen.getByRole("button", { name: "Adopt backup" }));
      const dialog = screen.getByRole("dialog", { name: "Adopt remote backup?" });
      await user.click(within(dialog).getByRole("button", { name: "Adopt backup" }));

      await waitFor(() =>
        expect(
          requestsWithMethod("POST").some((call) =>
            call.url.includes(
              "/backups/adopt-remote?connection_id=7&key=gdrive%2FPrintStash%2Fprintstash-backups%2Fprintstash-backup-old.tar.gz&source_ref=remote-source&expected_archive_sha256=",
            ),
          ),
        ).toBe(true),
      );
    });

    it("adopts one S3 candidate only after confirmation", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderSettings({
        at: "/settings?section=backup",
        routes: {
          "GET /api/v1/backups/unowned-s3": json([
            {
              key: "nexus3d-backups/legacy.tar.gz",
              prefix: "nexus3d-backups/",
              namespace: "printstash-bucket/nexus3d-backups",
              source_ref: "s3-source",
              archive_sha256: "a".repeat(64),
              backup_id: "legacy-1",
              created_at: "2025-01-01T00:00:00Z",
              location: "s3",
              app_version: "0.11.0",
              file_count: 8,
              size_bytes: 2048,
              storage_backend: "s3",
            },
          ]),
          "POST /api/v1/backups/adopt-s3": json({
            ...BACKUP,
            backup_id: "legacy-1",
            source_ref: "s3-source",
          }),
        },
      });

      await user.click(await screen.findByRole("button", { name: "Adopt backup" }));
      const dialog = await screen.findByRole("dialog");
      expect(dialog).toHaveTextContent("nexus3d-backups/legacy.tar.gz");
      expect(dialog).toHaveTextContent("printstash-bucket/nexus3d-backups");
      expect(dialog).toHaveTextContent("a".repeat(16));
      await user.click(within(dialog).getByRole("button", { name: "Adopt backup" }));

      await waitFor(() =>
        expect(
          requestsWithMethod("POST").some((call) =>
            call.url.includes(
              "/backups/adopt-s3?key=nexus3d-backups%2Flegacy.tar.gz&source_ref=s3-source&expected_archive_sha256=",
            ),
          ),
        ).toBe(true),
      );
    });

    it.each([
      { count: 1, files: "1 file" },
      { count: 8, files: "8 files" },
    ])("shows $files when adopting the exact legacy local backup", async ({ count, files }) => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderSettings({
        at: "/settings?section=backup",
        routes: {
          "GET /api/v1/backups/unowned-local": json([
            {
              filename: "nexus3d-backup-2025.tar.gz",
              backup_id: "legacy-1",
              created_at: "2025-01-01T00:00:00Z",
              location: "local",
              app_version: "0.11.0",
              file_count: count,
              size_bytes: 2048,
              storage_backend: "local",
            },
          ]),
          "POST /api/v1/backups/adopt-local": json({
            ...BACKUP,
            backup_id: "legacy-1",
            source_ref: "adopted-local",
          }),
        },
      });

      await user.click(await screen.findByRole("button", { name: "Adopt backup" }));
      expect(await screen.findByRole("dialog")).toHaveTextContent("nexus3d-backup-2025.tar.gz");
      expect(screen.getByRole("dialog")).toHaveTextContent(`(${files},`);
      await user.click(
        within(screen.getByRole("dialog")).getByRole("button", { name: "Adopt backup" }),
      );

      await waitFor(() =>
        expect(
          requestsWithMethod("POST").some((call) =>
            call.url.includes("/backups/adopt-local?filename=nexus3d-backup-2025.tar.gz"),
          ),
        ).toBe(true),
      );
    });

    it("says which version of the app wrote each one", async () => {
      // Restoring a backup written by a newer app is how a vault ends up with a
      // schema its code cannot read.
      renderSettings({
        at: "/settings?section=backup",
        routes: { "GET /api/v1/backups/sources": json([BACKUP]) },
      });

      expect(await screen.findByRole("cell", { name: "0.12.1" })).toBeVisible();
    });

    it("says that a backup does not hold the encryption key", async () => {
      renderSettings({ at: "/settings?section=backup" });

      expect(await screen.findByText("Keep your encryption key somewhere else")).toBeVisible();
      expect(
        screen.getByText(/Without db\/\.printstash-secrets-key .* or the key you set in/),
      ).toHaveTextContent("VAULT_SECRETS_KEY");
    });

    it("takes a backup on demand", async () => {
      const user = userEvent.setup();
      renderSettings({ at: "/settings?section=backup", routes: backupRoutes("backup-on-demand") });

      await user.click(await screen.findByRole("button", { name: "Back up now" }));

      expect(await screen.findByText("Backup created — 42 files, 1.0 MB")).toBeVisible();
      expect(screen.getByRole("row", { name: MADE_ON })).toBeInTheDocument();
    });

    it("uses the singular file count for a completed backup in German", async () => {
      renderSettings({
        at: "/settings?section=backup",
        locale: "de",
        routes: backupRoutes("backup-single-file", {}, 1),
      });

      await userEvent.click(await screen.findByRole("button", { name: "Jetzt sichern" }));

      expect(await screen.findByText("Backup erstellt — 1 Datei, 1,0 MB")).toBeVisible();
    });

    it("uses the singular file count for an uploaded backup", async () => {
      renderSettings({
        at: "/settings?section=backup",
        routes: { "POST /api/v1/backups/upload": json({ ...BACKUP, file_count: 1 }, 201) },
      });
      const archive = new File(["archive"], "printstash-backup-upload.tar.gz", {
        type: "application/gzip",
      });
      await userEvent.upload(await screen.findByLabelText("Upload backup archive"), archive);

      expect(await screen.findByText("Backup uploaded — 1 file")).toBeVisible();
    });

    it("reports a backup whose Job failed", async () => {
      const user = userEvent.setup();
      renderSettings({
        at: "/settings?section=backup",
        routes: backupRoutes("backup-job-failed", {
          state: "failed",
          error: "backup_blob_missing",
          result: null,
        }),
      });

      await user.click(await screen.findByRole("button", { name: "Back up now" }));

      expect(
        await screen.findByText(
          "A file needed for the backup is missing. Check the storage and try again.",
        ),
      ).toBeVisible();
    });

    it.each([
      [
        "backup_filename_invalid",
        "Use the original PrintStash backup filename. Download the backup again if it was renamed.",
      ],
      [
        "backup_archive_invalid",
        "This file is not a valid PrintStash backup. Download or create a new backup, then upload it.",
      ],
      [
        "backup_manifest_invalid",
        "This file is not a valid PrintStash backup. Download or create a new backup, then upload it.",
      ],
      [
        "backup_already_exists",
        "This backup copy already exists. Use the listed backup or choose a different archive.",
      ],
    ])("recovers from rejected backup upload %s", async (code, message) => {
      const user = userEvent.setup();
      const app = renderSettings({
        at: "/settings?section=backup",
        routes: { "POST /api/v1/backups/upload": json({ detail: code }, 409) },
      });
      const upload = await screen.findByLabelText("Upload backup archive");
      await user.upload(
        upload,
        new File(["rejected"], "printstash-backup-rejected.tar.gz", {
          type: "application/gzip",
        }),
      );

      expect(await screen.findByText(message)).toBeVisible();
      expect(upload).toBeEnabled();
      app.route({
        "POST /api/v1/backups/upload": json(BACKUP, 201),
        "GET /api/v1/backups/sources": json([BACKUP]),
      });
      await user.upload(
        upload,
        new File(["valid"], "printstash-backup-corrected.tar.gz", {
          type: "application/gzip",
        }),
      );
      expect(await screen.findByRole("row", { name: MADE_ON })).toBeVisible();
      expect(
        app.requestsWithMethod("POST").filter((request) => request.url.endsWith("/backups/upload")),
      ).toHaveLength(2);
    });

    it("uploads the selected backup archive", async () => {
      const user = userEvent.setup();
      let uploaded: FormDataEntryValue | null = null;
      const { requestsWithMethod } = renderSettings({
        at: "/settings?section=backup",
        routes: {
          "POST /api/v1/backups/upload": (_url, init) => {
            if (init?.body instanceof FormData) uploaded = init.body.get("file");
            return json(BACKUP, 201);
          },
        },
      });
      const archive = new File(["archive"], "printstash-backup-upload.tar.gz", {
        type: "application/gzip",
      });

      await user.upload(await screen.findByLabelText("Upload backup archive"), archive);

      await waitFor(() =>
        expect(
          requestsWithMethod("POST").some((call) => call.url.endsWith("/backups/upload")),
        ).toBe(true),
      );
      expect(uploaded).toBeInstanceOf(File);
      expect(uploaded).toHaveProperty("name", "printstash-backup-upload.tar.gz");
    });

    it("reports a backup failure", async () => {
      const user = userEvent.setup();
      renderSettings({
        at: "/settings?section=backup",
        routes: {
          "POST /api/v1/backups": json({ detail: "backup_blob_missing" }, 409),
        },
      });

      await user.click(await screen.findByRole("button", { name: "Back up now" }));

      expect(
        await screen.findByText(
          "A file needed for the backup is missing. Check the storage and try again.",
        ),
      ).toBeVisible();
    });

    it("allows retrying after a backup failure", async () => {
      const user = userEvent.setup();
      renderSettings({
        at: "/settings?section=backup",
        routes: {
          "POST /api/v1/backups": json({ detail: "backup_blob_missing" }, 409),
        },
      });
      const backupNow = await screen.findByRole("button", { name: "Back up now" });

      await user.click(backupNow);
      await screen.findByText(
        "A file needed for the backup is missing. Check the storage and try again.",
      );

      expect(backupNow).toBeEnabled();
    });

    it("keeps older id-only backups when the new response lacks a source reference", async () => {
      const user = userEvent.setup();
      const olderLocal = {
        ...BACKUP,
        backup_id: "older-local",
        created_at: "2026-01-02T12:00:00Z",
        source_ref: undefined,
        namespace: undefined,
      };
      const olderCloud = {
        ...BACKUP,
        backup_id: "older-cloud",
        created_at: "2026-01-03T12:00:00Z",
        location: "s3",
        source_ref: undefined,
        namespace: undefined,
      };
      // The backup runs as a Job; its result is the new backup.
      const { requestsWithMethod } = renderSettings({
        at: "/settings?section=backup",
        routes: {
          "GET /api/v1/backups/sources": json([olderLocal, olderCloud]),
          "POST /api/v1/backups": json({
            job_id: "backup-job-id-only",
            state: "queued",
            message: "queued",
          }),
          "GET /api/v1/jobs": json([
            aJob({
              job_id: "backup-job-id-only",
              kind: "backups.create",
              result: {
                backup_id: "new-backup",
                created_at: BACKUP.created_at,
                location: BACKUP.location,
                app_version: BACKUP.app_version,
                file_count: BACKUP.file_count,
                size_bytes: BACKUP.size_bytes,
                storage_backend: BACKUP.storage_backend,
                source_ref: null,
                namespace: null,
              },
            }),
          ]),
        },
      });

      await user.click(await screen.findByRole("button", { name: "Back up now" }));
      await waitFor(() =>
        expect(requestsWithMethod("POST").some((call) => call.url.endsWith("/backups"))).toBe(true),
      );
      expect(await screen.findByRole("row", { name: MADE_ON })).toBeVisible();
      expect(screen.getByRole("row", { name: /^Jan 2, 2026/ })).toBeVisible();
      expect(screen.getByRole("row", { name: /^Jan 3, 2026/ })).toBeVisible();
    });

    it("asks before restoring over the live vault", async () => {
      // A restore replaces the database and every stored file; doing it on one
      // click is unrecoverable.
      const user = userEvent.setup();
      const { requestsWithMethod } = renderSettings({
        at: "/settings?section=backup",
        routes: { "GET /api/v1/backups/sources": json([BACKUP]) },
      });

      await user.click(await screen.findByRole("button", { name: "Restore" }));

      expect(requestsWithMethod("POST").some((call) => call.url.includes("restore"))).toBe(false);
    });

    it("tells a non-admin they cannot see the backups", async () => {
      renderSettings({ at: "/settings?section=backup", auth: memberSession() });

      expect(await screen.findByText("Only an administrator can manage backups.")).toBeVisible();
      expect(screen.getByLabelText("Upload backup archive")).toBeDisabled();
      expect(screen.getByRole("button", { name: "Back up now" })).toBeDisabled();
    });
  });

  describe("conditional backup policy", () => {
    it("keeps the original policy snapshot during refresh", async () => {
      const writes: Headers[] = [];
      const app = renderSettings({
        at: "/settings?section=backup",
        routes: {
          "PUT /api/v1/config": (_url, init) => {
            writes.push(new Headers(init?.headers));
            return json({ detail: "edit_conflict" }, 412);
          },
        },
      });
      const enabled = await screen.findByLabelText("Back up every day");
      await waitFor(() => expect(enabled).toBeEnabled());
      await userEvent.click(enabled);
      await act(async () =>
        app.client.setQueryData(queryKeys.vaultConfig, {
          ...VAULT_CONFIG,
          edit_version: 2,
          automatic_backup_time_utc: "06:45",
        }),
      );
      expect(screen.getByLabelText("Time")).toHaveValue("02:00");
      await userEvent.click(screen.getByRole("button", { name: "Save changes" }));
      await screen.findByRole("button", { name: "Review latest version" });
      expect(writes[0].get("If-Match")).toBe(`"vault-config-e${VAULT_CONFIG.edit_epoch}-v1"`);
      expect(JSON.parse(app.requestsWithMethod("PUT")[0].body)).toMatchObject({
        automatic_backup_time_utc: "02:00",
      });
    });
    it.each([412, 503])(
      "%s: reviews a failed policy save before destination writes",
      async (status) => {
        const connection = aStorageConnection({
          id: 7,
          name: "Archive",
          automatic_backup_enabled: false,
        });
        let reads = 0;
        const writes: Headers[] = [];
        const app = renderSettings({
          at: "/settings?section=backup",
          routes: {
            "GET /api/v1/config": () =>
              json({
                ...VAULT_CONFIG,
                edit_version: ++reads,
                automatic_backup_time_utc: reads === 1 ? "02:00" : "06:45",
              }),
            "GET /api/v1/storage-connections": json([connection]),
            "PUT /api/v1/config": (_url, init) => {
              writes.push(new Headers(init?.headers));
              return writes.length === 1
                ? json({ detail: "edit_conflict" }, status)
                : json({
                    ...VAULT_CONFIG,
                    edit_version: 3,
                    automatic_backups_enabled: true,
                    automatic_backup_time_utc: "06:45",
                  });
            },
            "PATCH /api/v1/storage-connections/7": json({
              ...connection,
              edit_version: 2,
              automatic_backup_enabled: true,
            }),
          },
        });
        const enabled = await screen.findByLabelText("Back up every day");
        await waitFor(() => expect(enabled).toBeEnabled());
        await userEvent.click(enabled);
        await userEvent.click(screen.getByLabelText("Use Archive for automatic backups"));
        await userEvent.click(screen.getByRole("button", { name: "Save changes" }));
        await screen.findByRole("button", { name: "Review latest version" });
        expect(app.requestsWithMethod("PATCH")).toHaveLength(0);
        expect(saveBar()).toBeNull();
        await userEvent.click(screen.getByRole("button", { name: "Review latest version" }));
        const latest = await screen.findByRole("region", { name: "Latest saved version" });
        expect(await within(latest).findByText("06:45 UTC")).toBeVisible();
        expect(screen.getByLabelText("Time")).toHaveValue("02:00");
        await userEvent.click(
          screen.getByRole("button", { name: "Save my draft against this version" }),
        );
        await waitFor(() => expect(app.requestsWithMethod("PATCH")).toHaveLength(1));
        expect(writes[1].get("If-Match")).toBe(`"vault-config-e${VAULT_CONFIG.edit_epoch}-v2"`);
        expect(JSON.parse(app.requestsWithMethod("PUT")[1].body)).toMatchObject({
          automatic_backups_enabled: true,
          automatic_backup_time_utc: "06:45",
        });
        expect(JSON.parse(app.requestsWithMethod("PATCH")[0].body)).toEqual({
          automatic_backup_enabled: true,
        });
      },
    );
    it("adopts a reviewed policy without writing destinations", async () => {
      let reads = 0;
      const app = renderSettings({
        at: "/settings?section=backup",
        routes: {
          "GET /api/v1/config": () =>
            json({
              ...VAULT_CONFIG,
              edit_version: ++reads,
              automatic_backup_time_utc: reads === 1 ? "02:00" : "06:45",
            }),
          "PUT /api/v1/config": json({ detail: "edit_conflict" }, 412),
        },
      });
      const enabled = await screen.findByLabelText("Back up every day");
      await waitFor(() => expect(enabled).toBeEnabled());
      await userEvent.click(enabled);
      await userEvent.click(screen.getByRole("button", { name: "Save changes" }));
      await userEvent.click(await screen.findByRole("button", { name: "Review latest version" }));
      await userEvent.click(await screen.findByRole("button", { name: "Use latest version" }));
      expect(enabled).not.toBeChecked();
      expect(screen.getByLabelText("Time")).toHaveValue("06:45");
      expect(app.requestsWithMethod("PUT")).toHaveLength(1);
      expect(app.requestsWithMethod("PATCH")).toHaveLength(0);
    });
    it("preserves confirmed destination receipts after partial failure", async () => {
      const first = aStorageConnection({ id: 7, name: "First", automatic_backup_enabled: false });
      const second = aStorageConnection({ id: 8, name: "Second", automatic_backup_enabled: false });
      let version = 1;
      const app = renderSettings({
        at: "/settings?section=backup",
        routes: {
          "GET /api/v1/storage-connections": json([first, second]),
          "PUT /api/v1/config": () => json({ ...VAULT_CONFIG, edit_version: ++version }),
          "PATCH /api/v1/storage-connections/7": json({
            ...first,
            automatic_backup_enabled: true,
            edit_version: 2,
          }),
          "PATCH /api/v1/storage-connections/8": json({ detail: "unavailable" }, 503),
        },
      });
      const enabled = await screen.findByLabelText("Use First for automatic backups");
      await waitFor(() => expect(enabled).toBeEnabled());
      await userEvent.click(enabled);
      await userEvent.click(screen.getByLabelText("Use Second for automatic backups"));
      await userEvent.click(screen.getByRole("button", { name: "Save changes" }));
      await waitFor(() => expect(app.requestsWithMethod("PATCH")).toHaveLength(2));
      await waitFor(() => expect(saveBar()).toBeNull());
      expect(app.client.getQueryData(storageConnectionKeys.all)).toContainEqual({
        ...first,
        edit_version: 2,
        automatic_backup_enabled: true,
      });
      app.route({
        "PATCH /api/v1/storage-connections/8": json({
          ...second,
          automatic_backup_enabled: true,
          edit_version: 2,
        }),
      });
      await userEvent.click(screen.getByRole("button", { name: "Review current values" }));
      await userEvent.click(await screen.findByRole("button", { name: "Save revised changes" }));
      await waitFor(() => expect(app.requestsWithMethod("PATCH")).toHaveLength(3));
      expect(app.requestsWithMethod("PATCH").map((request) => request.url)).toEqual([
        "/api/v1/storage-connections/7",
        "/api/v1/storage-connections/8",
        "/api/v1/storage-connections/8",
      ]);
      expect(enabled).toBeChecked();
      expect(app.requestsWithMethod("PUT")).toHaveLength(1);
    });
    it.each([403, 503])("%s: blocks policy retry after an unavailable review", async (status) => {
      let reads = 0;
      const app = renderSettings({
        at: "/settings?section=backup",
        routes: {
          "GET /api/v1/config": () =>
            ++reads === 1 ? json(VAULT_CONFIG) : json({ detail: "unavailable" }, status),
          "PUT /api/v1/config": json({ detail: "edit_conflict" }, 412),
        },
      });
      const enabled = await screen.findByLabelText("Back up every day");
      await waitFor(() => expect(enabled).toBeEnabled());
      await userEvent.click(enabled);
      await userEvent.click(screen.getByRole("button", { name: "Save changes" }));
      await userEvent.click(await screen.findByRole("button", { name: "Review latest version" }));
      await waitFor(() =>
        expect(screen.getByRole("button", { name: "Review latest version" })).toBeEnabled(),
      );
      expect(
        screen.queryByRole("button", { name: "Save my draft against this version" }),
      ).toBeNull();
      expect(app.requestsWithMethod("PUT")).toHaveLength(1);
      expect(app.requestsWithMethod("PATCH")).toHaveLength(0);
    });
    it("retires a pending policy review on logout", async () => {
      let reads = 0;
      const pending = Promise.withResolvers<Response>();
      const app = renderSettings({
        at: "/settings?section=backup",
        routes: {
          "GET /api/v1/config": () => (++reads === 1 ? json(VAULT_CONFIG) : pending.promise),
          "PUT /api/v1/config": json({ detail: "edit_conflict" }, 412),
        },
      });
      const enabled = await screen.findByLabelText("Back up every day");
      await waitFor(() => expect(enabled).toBeEnabled());
      await userEvent.click(enabled);
      await userEvent.click(screen.getByRole("button", { name: "Save changes" }));
      await userEvent.click(await screen.findByRole("button", { name: "Review latest version" }));
      await act(async () => {
        clearLogin();
        pending.resolve(json({ ...VAULT_CONFIG, edit_version: 2 }));
      });
      expect(screen.queryByRole("region", { name: "Latest saved version" })).toBeNull();
      expect(
        screen.queryByRole("button", { name: "Save my draft against this version" }),
      ).toBeNull();
      expect(app.requestsWithMethod("PATCH")).toHaveLength(0);
    });
  });

  describe("restoring a backup", () => {
    const BACKUP_META = {
      backup_id: "2026-01-01T000000Z",
      created_at: "2026-01-15T12:00:00Z",
      location: "local",
      app_version: "0.12.1",
      file_count: 42,
      size_bytes: 1024,
      storage_backend: "local",
      source_ref: "local-source",
      namespace: "vault-backups",
      archive_sha256: "b".repeat(64),
    };

    it("restores the backup once confirmed", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderSettings({
        at: "/settings?section=backup",
        routes: {
          "GET /api/v1/backups/sources": json([BACKUP_META]),
          "POST /api/v1/backups/2026-01-01T000000Z/restore": json({
            restored_files: 42,
            lost_credentials: [],
          }),
        },
      });
      await user.click(await screen.findByRole("button", { name: "Restore" }));

      await user.click(
        within(await screen.findByRole("dialog")).getByRole("button", { name: "Restore" }),
      );

      await waitFor(() =>
        expect(
          requestsWithMethod("POST").some((call) =>
            call.url.includes("/restore?source_ref=local-source"),
          ),
        ).toBe(true),
      );
    });

    describe("when the restore signs everybody out", () => {
      async function restoreWhileSignedOut(answer: Response) {
        const user = userEvent.setup();
        storeLogin("", { id: 1, username: "admin", email: null, is_superuser: true });
        const restore = Promise.withResolvers<Response>();
        renderSettings({
          at: "/settings?section=backup",
          routes: {
            "GET /api/v1/backups/sources": json([BACKUP_META]),
            "POST /api/v1/backups/2026-01-01T000000Z/restore": () => restore.promise,
          },
        });
        await user.click(await screen.findByRole("button", { name: "Restore" }));
        await user.click(
          within(await screen.findByRole("dialog")).getByRole("button", { name: "Restore" }),
        );
        act(() => emitUnauthorized());
        await act(async () => restore.resolve(answer));
      }

      it("shows the outcome before it ends the session", async () => {
        await restoreWhileSignedOut(json({ restored_files: 42, lost_credentials: [] }));

        expect(await screen.findByText("Backup restored — 42 files")).toBeVisible();
        await waitFor(() => expect(isLoggedIn()).toBe(false), { timeout: 2_000 });
      });

      it("ends the session after a restore that failed", async () => {
        await restoreWhileSignedOut(json({ detail: "backup_restore_failed" }, 500));

        await waitFor(() => expect(isLoggedIn()).toBe(false));
      });
    });

    describe("when the server lacks the key of the backup", () => {
      async function restoreWithoutKey(lost: LostCredential[]) {
        const user = userEvent.setup();
        storeLogin("", { id: 1, username: "admin", email: null, is_superuser: true });
        renderSettings({
          at: "/settings?section=backup",
          routes: {
            "GET /api/v1/backups/sources": json([BACKUP_META]),
            "POST /api/v1/backups/2026-01-01T000000Z/restore": json({
              restored_files: 42,
              lost_credentials: lost,
            }),
          },
        });
        await user.click(await screen.findByRole("button", { name: "Restore" }));
        await user.click(
          within(await screen.findByRole("dialog")).getByRole("button", { name: "Restore" }),
        );
        const dialog = await screen.findByRole("dialog", {
          name: "Backup restored. Enter these again",
        });
        return { user, dialog };
      }

      it("names each credential to enter again", async () => {
        const { dialog } = await restoreWithoutKey([
          { kind: "spoolman", name: null },
          { kind: "printer", name: "Voron" },
          { kind: "printer", name: "Voron" },
        ]);

        expect(
          within(dialog)
            .getAllByRole("listitem")
            .map((item) => item.textContent),
        ).toEqual(["Spoolman API key", "Printer: Voron", "Printer: Voron"]);
      });

      it.each([
        {
          case: "are back",
          lost: "printer" as const,
          says: "Your files and Library are back.",
        },
        {
          case: "wait for their storage",
          lost: "storage" as const,
          says: "Your Library is back, but its files cannot be opened until you enter the credentials of their storage again.",
        },
      ])("says that the files $case", async ({ lost, says }) => {
        const { dialog } = await restoreWithoutKey([{ kind: lost, name: "vault" }]);

        expect(dialog).toHaveTextContent(says);
        expect(dialog).toHaveTextContent(
          "The backup did not bring credentials this server can use for the items below.",
        );
      });

      it("keeps the list on screen until it is dismissed", async () => {
        const { user, dialog } = await restoreWithoutKey([{ kind: "printer", name: "Voron" }]);
        act(() => emitUnauthorized());
        expect(dialog).toBeVisible();
        expect(isLoggedIn()).toBe(true);

        await user.click(within(dialog).getByRole("button", { name: "Continue" }));

        await waitFor(() => expect(isLoggedIn()).toBe(false));
        await waitFor(() => expect(dialog).not.toBeInTheDocument());
      });
    });

    it("uses the singular file count after restoring a backup", async () => {
      renderSettings({
        at: "/settings?section=backup",
        routes: {
          "GET /api/v1/backups/sources": json([BACKUP_META]),
          "POST /api/v1/backups/2026-01-01T000000Z/restore": json({
            restored_files: 1,
            lost_credentials: [],
          }),
        },
      });
      await userEvent.click(await screen.findByRole("button", { name: "Restore" }));
      await userEvent.click(
        within(await screen.findByRole("dialog")).getByRole("button", { name: "Restore" }),
      );

      expect(await screen.findByText("Backup restored — 1 file")).toBeVisible();
    });

    it("says what a restore is about to replace", async () => {
      // It overwrites the database and every stored file; the sentence is the
      // only warning between a click and that.
      const user = userEvent.setup();
      renderSettings({
        at: "/settings?section=backup",
        routes: { "GET /api/v1/backups/sources": json([BACKUP_META]) },
      });

      await user.click(await screen.findByRole("button", { name: "Restore" }));

      const dialog = await screen.findByRole("dialog");
      expect(dialog).toHaveTextContent(
        "This replaces the current database and stored files with the selected backup.",
      );
      expect(dialog).toHaveTextContent(
        "Exact source: local · local-source · namespace vault-backups",
      );
      expect(dialog).toHaveTextContent("SHA-256 bbbbbbbbbbbbbbbb");
    });

    it("downloads a backup off the server", async () => {
      const user = userEvent.setup();
      const { requests } = renderSettings({
        at: "/settings?section=backup",
        routes: {
          "GET /api/v1/backups/sources": json([BACKUP_META]),
          "GET /api/v1/backups/2026-01-01T000000Z/download": json([]),
        },
      });

      await chooseFromMenu("Download");

      await waitFor(() =>
        expect(requests().some((call) => call.url.includes("/download"))).toBe(true),
      );
    });
  });
});
