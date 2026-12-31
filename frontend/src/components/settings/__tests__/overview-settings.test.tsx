/*
 * The Overview answers one question first: is this Vault safe?
 *
 * A Vault that was never backed up says so with the way to fix it, and each fact
 * opens the section it comes from. A failed read must not read as "never": that
 * would send an administrator to repair something that is only unreachable.
 */
import "@testing-library/jest-dom/vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { queryKeys } from "@/lib/query-client";
import { storageUsage, vaultStats } from "@/test-support/factories";
import { json, memberSession } from "@/test-support/render";
import { IdleIntersectionObserver, VAULT_CONFIG, renderSettings } from "@/test-support/settings";

const BACKUP = {
  backup_id: "2026-01-15T120000Z",
  created_at: "2026-01-15T12:00:00Z",
  location: "local",
  app_version: "0.12.1",
  file_count: 42,
  size_bytes: 1024 * 1024,
  storage_backend: "local",
  source_ref: "local-source-ref",
};

const NEVER = "This Vault has never been backed up";

const dataSafety = () => screen.findByRole("group", { name: "Data safety" });

beforeEach(() => {
  vi.stubGlobal("IntersectionObserver", IdleIntersectionObserver);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("OverviewSettings", () => {
  it("starts the first backup from the warning", async () => {
    const app = renderSettings({
      at: "/settings",
      routes: {
        "POST /api/v1/backups": json({ job_id: "first", state: "queued", message: "queued" }, 202),
      },
    });
    await screen.findByText(NEVER);

    await userEvent.click(screen.getByRole("button", { name: "Back up now" }));

    await waitFor(() =>
      expect(app.requestsWithMethod("POST").map((call) => call.url)).toContain("/api/v1/backups"),
    );
  });

  it("drops the warning once a backup exists", async () => {
    renderSettings({
      at: "/settings",
      routes: { "GET /api/v1/backups/sources": json([BACKUP]) },
    });

    expect(await within(await dataSafety()).findByText(/Jan 15, 2026/)).toBeVisible();
    expect(screen.queryByText(NEVER)).toBeNull();
  });

  it("does not claim a missing backup when the list is unreachable", async () => {
    renderSettings({
      at: "/settings",
      routes: { "GET /api/v1/backups/sources": json({ detail: "Not reachable" }, 503) },
    });

    const lastBackup = await within(await dataSafety()).findByRole("button", {
      name: /^Last backup/,
    });
    await waitFor(() => expect(lastBackup).toHaveTextContent("Unavailable"));
    expect(screen.queryByText(NEVER)).toBeNull();
  });

  it("tells recorded sizes from space measured on disk", async () => {
    renderSettings({
      at: "/settings",
      seed: [
        [
          queryKeys.vaultStats,
          vaultStats({
            indexed_size_bytes: 131 * 1024 ** 2,
            storage: storageUsage({ object_count: 40, total_size_bytes: 132 * 1024 ** 2 }),
          }),
        ],
      ],
    });

    expect(await screen.findByText("Local, 131 MB recorded for library files")).toBeVisible();
    const tile = screen.getByText("Recorded storage").parentElement?.parentElement;
    expect(tile).toHaveTextContent("132 MB");
    expect(tile).toHaveTextContent("40 stored objects, by their recorded size");
  });

  it("says that daily backups are off", async () => {
    renderSettings({ at: "/settings" });

    const automatic = await within(await dataSafety()).findByRole("button", {
      name: /^Automatic backups/,
    });
    await waitFor(() => expect(automatic).toHaveTextContent("Off"));
  });

  it("says when the daily backup runs", async () => {
    renderSettings({
      at: "/settings",
      routes: {
        "GET /api/v1/config": json({ ...VAULT_CONFIG, automatic_backups_enabled: true }),
      },
    });

    const automatic = await within(await dataSafety()).findByRole("button", {
      name: /^Automatic backups/,
    });
    await waitFor(() => expect(automatic).toHaveTextContent(/\d{1,2}:00/));
  });

  it.each([
    { fact: /^Last backup/, opens: "Backups" },
    { fact: /^Last file check/, opens: "Maintenance" },
    { fact: /^Encryption key/, opens: "Backups" },
  ])("opens $opens from the fact $fact", async ({ fact, opens }) => {
    renderSettings({ at: "/settings" });

    await userEvent.click(await within(await dataSafety()).findByRole("button", { name: fact }));

    expect(await screen.findByRole("heading", { level: 1, name: opens })).toBeVisible();
  });

  it("keeps data safety to administrators", async () => {
    const app = renderSettings({ at: "/settings", auth: memberSession() });
    await screen.findByRole("group", { name: "System" });

    expect(screen.queryByRole("group", { name: "Data safety" })).toBeNull();
    expect(app.requests().some((call) => call.url.includes("/backups"))).toBe(false);
  });

  it("leaves sample content out of the overview", async () => {
    renderSettings({ at: "/settings" });
    await dataSafety();

    expect(screen.queryByText(/sample/i)).toBeNull();
  });
});
