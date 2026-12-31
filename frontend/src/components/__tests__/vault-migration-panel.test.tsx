/** Vault migration requires a verified plan and explicit cutover; uncertain recovery never resumes writes implicitly. */
import { focusManager } from "@tanstack/react-query";
import { act, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it } from "vitest";
import { migrationKeys } from "@/lib/queries/settings-vault-migration";
import { clearLogin } from "@/lib/auth-store";
import { VaultMigrationPanel } from "@/components/vault-migration-panel";
import { aMigrationBackup, aMigrationProvider, aVaultMigration } from "@/test-support/factories";
import { json, renderApp, type RouteTable } from "@/test-support/render";
import type { VaultMigrationRun } from "@/lib/api/vault-migration";

function setup(runs: VaultMigrationRun[] = [], routes: RouteTable = {}, strictMode = false) {
  return renderApp(<VaultMigrationPanel />, {
    reactStrictMode: strictMode,
    routes: {
      "GET /api/v1/storage/migrations/migration-1/report": () =>
        json({ ...aVaultMigration(), ...runs[0], resource_kind_totals: [], recent_failures: [] }),
      "GET /api/v1/storage/migrations/migration-1": () => json(runs[0] ?? aVaultMigration()),
      "GET /api/v1/storage/migrations": () => json(runs),
      "GET /api/v1/storage/providers": () => json([aMigrationProvider()]),
      "GET /api/v1/backups/sources": () => json([aMigrationBackup()]),
      ...routes,
    },
  });
}
describe("VaultMigrationPanel", () => {
  it("waits for the current startup request", async () => {
    const retired = Promise.withResolvers<Response>();
    const current = Promise.withResolvers<Response>();
    let requests = 0;
    setup(
      [],
      {
        "GET /api/v1/storage/migrations": () =>
          ++requests === 1 ? retired.promise : current.promise,
      },
      true,
    );

    await act(async () => retired.resolve(json([])));
    expect(screen.getByRole("status", { name: "Loading moves…" })).toBeVisible();
    expect(screen.queryByLabelText("Data directory")).not.toBeInTheDocument();
    await act(async () => current.resolve(json([])));
    expect(await screen.findByLabelText("Data directory")).toBeVisible();
  });

  it("preserves edits after a retired startup response", async () => {
    const retired = Promise.withResolvers<Response>();
    let requests = 0;
    setup(
      [],
      {
        "GET /api/v1/storage/migrations": () => (++requests === 1 ? retired.promise : json([])),
      },
      true,
    );
    const user = userEvent.setup();
    await user.type(await screen.findByLabelText("Data directory"), "/new/files");
    await user.type(screen.getByLabelText("Thumbnail directory"), "/new/thumbs");

    await act(async () => retired.resolve(json([])));

    expect(screen.getByLabelText("Data directory")).toHaveValue("/new/files");
    expect(screen.getByLabelText("Thumbnail directory")).toHaveValue("/new/thumbs");
  });

  it("reserves the destination layout while migrations load", async () => {
    let finish: (response: Response) => void = () => {};
    const pending = new Promise<Response>((resolve) => {
      finish = resolve;
    });
    setup([], { "GET /api/v1/storage/migrations": () => pending });

    expect(screen.getByRole("status", { name: "Loading moves…" })).toBeVisible();
    finish(json([]));
    expect(await screen.findByRole("heading", { name: "New place" })).toBeVisible();
    expect(screen.queryByRole("status", { name: "Loading moves…" })).toBeNull();
  });

  it("requires a backup before preflight", async () => {
    setup();
    expect(await screen.findByRole("button", { name: "Check the plan" })).toBeDisabled();
    expect(screen.getByText(/checks this backup now/)).toBeVisible();
  });
  it("confirms the final write pause", async () => {
    setup([aVaultMigration({ state: "ready", verified_objects: 10 })]);
    await userEvent
      .setup()
      .click(await screen.findByRole("button", { name: "Switch to the new place" }));
    expect(await screen.findByRole("dialog")).toHaveTextContent("You cannot add or change files");
  });
  it("requires recovery before resuming a stopped copy", async () => {
    setup([aVaultMigration({ state: "copying", recovery_required: true })]);
    expect(
      await screen.findByRole("button", { name: "Continue the interrupted move" }),
    ).toBeVisible();
    expect(screen.queryByRole("button", { name: "Resume copying" })).not.toBeInTheDocument();
  });
});

describe("Migration safeguards", () => {
  it("renders unknown remote capacity", async () => {
    setup([aVaultMigration({ capacity_warnings: ["capacity_unknown"] })]);
    expect(await screen.findByText(/does not say how much free space/)).toBeVisible();
  });
  it("blocks an expired plan", async () => {
    setup([aVaultMigration({ expires_at: "2020-01-01T00:00:00Z" })]);
    expect(await screen.findByRole("button", { name: "Start copying" })).toBeDisabled();
    expect(screen.getByText(/plan has expired/)).toBeVisible();
  });
  it("retains the source throughout its grace period", async () => {
    setup([aVaultMigration({ state: "active", cleanup_after: "2099-01-01T00:00:00Z" })]);
    await userEvent
      .setup()
      .selectOptions(await screen.findByLabelText("Recent backup"), "backup-1:exact-backup-source");
    expect(screen.getByRole("button", { name: "Delete the old files" })).toBeDisabled();
    expect(screen.getByText(/does not delete them on its own/)).toBeVisible();
  });
  it("keeps candidate bytes when discard is cancelled", async () => {
    const app = setup([aVaultMigration()]);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Cancel the move" }));
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(app.requestsWithMethod("POST")).toHaveLength(0);
  });
  it("reports retained cleanup findings", async () => {
    const current = aVaultMigration({
      state: "active",
      cleanup_after: "2020-01-01T00:00:00Z",
      full_audit: { id: 1, state: "completed", critical_count: 0, warning_count: 0 },
    });
    setup([current], {
      "POST /api/v1/storage/migrations/migration-1/cleanup": () =>
        json({ ...current, cleanup_findings: [{ object_id: 5, code: "identity_changed" }] }),
    });
    const user = userEvent.setup();
    await user.selectOptions(
      await screen.findByLabelText("Recent backup"),
      "backup-1:exact-backup-source",
    );
    await user.click(screen.getByRole("button", { name: "Delete the old files" }));
    await user.click(screen.getAllByRole("button", { name: "Delete the old files" }).at(-1)!);
    expect(await screen.findByText(/Some old files were kept/)).toBeVisible();
  });
  it("rechecks state after an uncertain cutover response", async () => {
    const current = aVaultMigration({ state: "ready", verified_objects: 10 });
    setup([current], {
      "POST /api/v1/storage/migrations/migration-1/cutover": () =>
        json({ detail: "migration_recovery_ambiguous" }, 409),
      "GET /api/v1/storage/migrations/migration-1": () =>
        json({ ...current, state: "activating", recovery_required: true }),
    });
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Switch to the new place" }));
    await user.click(screen.getAllByRole("button", { name: "Switch to the new place" }).at(-1)!);
    expect(
      await screen.findByRole("button", { name: "Continue the interrupted move" }),
    ).toBeVisible();
    expect(screen.queryByText("The new place is in use")).not.toBeInTheDocument();
  });
  it("resumes a bounded copy to readiness", async () => {
    setup([aVaultMigration({ state: "paused" })], {
      "POST /api/v1/storage/migrations/migration-1/resume": () =>
        json(aVaultMigration({ state: "ready", verified_objects: 10 })),
    });
    await userEvent.setup().click(await screen.findByRole("button", { name: "Resume copying" }));
    expect(await screen.findByRole("button", { name: "Switch to the new place" })).toBeVisible();
  });
  it("preflights the selected destination", async () => {
    const app = setup([], {
      "POST /api/v1/storage/migrations/preflight": () => json(aVaultMigration()),
    });
    const user = userEvent.setup();
    await user.type(await screen.findByLabelText("Data directory"), "/new/files");
    await user.type(screen.getByLabelText("Thumbnail directory"), "/new/thumbs");
    await user.selectOptions(
      screen.getByLabelText("Recent backup"),
      "backup-1:exact-backup-source",
    );
    await user.click(screen.getByRole("button", { name: "Check the plan" }));
    expect(await screen.findByRole("button", { name: "Start copying" })).toBeVisible();
    expect(app.requestsWithMethod("POST")[0].body).toBe(
      JSON.stringify({
        destination: { data_dir: "/new/files", thumb_dir: "/new/thumbs", provider: "local" },
        backup_id: "backup-1",
        backup_source_ref: "exact-backup-source",
        policy: { retention_days: 7, concurrency: 1, bandwidth_bytes_per_second: null },
      }),
    );
  });
  it.each([
    { code: "storage_capacity_exceeded", message: "There is not enough space for this move" },
    { code: "migration_destination_collision", message: "The new place is not empty" },
    {
      code: "migration_verified_compatible_backup_required",
      message: "Choose a recent, verified, compatible backup",
    },
  ])("explains preflight refusal $code", async ({ code, message }) => {
    setup([], { "POST /api/v1/storage/migrations/preflight": () => json({ detail: code }, 409) });
    const user = userEvent.setup();
    await user.type(await screen.findByLabelText("Data directory"), "/new/files");
    await user.type(screen.getByLabelText("Thumbnail directory"), "/new/thumbs");
    await user.selectOptions(
      screen.getByLabelText("Recent backup"),
      "backup-1:exact-backup-source",
    );
    await user.click(screen.getByRole("button", { name: "Check the plan" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(message);
  });
});

describe("Migration execution", () => {
  it("requests a durable pause", async () => {
    const current = aVaultMigration({ state: "copying" });
    const app = setup([current], {
      "POST /api/v1/storage/migrations/migration-1/pause": () =>
        json({ ...current, state: "paused" }),
    });
    await userEvent.setup().click(await screen.findByRole("button", { name: "Pause" }));
    expect(await screen.findByRole("button", { name: "Resume copying" })).toBeVisible();
    expect(app.requestsWithMethod("POST")).toHaveLength(1);
  });
  it("starts the reviewed plan before copying", async () => {
    const current = aVaultMigration();
    const app = setup([current], {
      "POST /api/v1/storage/migrations/migration-1/start": () =>
        json({ ...current, state: "ready", verified_objects: 10 }),
      "POST /api/v1/storage/migrations/migration-1/advance": () =>
        json({ ...current, state: "ready", verified_objects: 10 }),
    });
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Start copying" }));
    expect(screen.getByRole("dialog")).toHaveTextContent("source-identity");
    expect(screen.getByRole("dialog")).toHaveTextContent("destination-identity");
    expect(screen.getByRole("dialog")).toHaveTextContent("Backup backup-1 was checked");
    await user.click(screen.getAllByRole("button", { name: "Start copying" }).at(-1)!);
    expect(await screen.findByRole("button", { name: "Switch to the new place" })).toBeVisible();
    expect(app.requestsWithMethod("POST")[0].body).toBe(
      JSON.stringify({ plan_digest: current.plan_digest }),
    );
  });
  it("recovers without starting another copy implicitly", async () => {
    const current = aVaultMigration({ state: "paused", recovery_required: true });
    const app = setup([current], {
      "POST /api/v1/storage/migrations/migration-1/recover": () =>
        json({ ...current, recovery_required: false }),
    });
    await userEvent
      .setup()
      .click(await screen.findByRole("button", { name: "Continue the interrupted move" }));
    expect(await screen.findByRole("button", { name: "Resume copying" })).toBeVisible();
    expect(app.requestsWithMethod("POST")).toHaveLength(1);
  });
  it("shows completed source cleanup", async () => {
    const current = aVaultMigration({
      state: "active",
      cleanup_after: "2020-01-01T00:00:00Z",
      full_audit: { id: 1, state: "completed", critical_count: 0, warning_count: 0 },
    });
    setup([current], {
      "POST /api/v1/storage/migrations/migration-1/cleanup": () =>
        json({ ...current, state: "cleaned", source_retained: false }),
    });
    const user = userEvent.setup();
    await user.selectOptions(
      await screen.findByLabelText("Recent backup"),
      "backup-1:exact-backup-source",
    );
    await user.click(screen.getByRole("button", { name: "Delete the old files" }));
    await user.click(screen.getAllByRole("button", { name: "Delete the old files" }).at(-1)!);
    expect(await screen.findByText("Old files deleted", { exact: true })).toBeVisible();
  });
  it("loads recoverable runs when backup listing fails", async () => {
    setup([aVaultMigration({ state: "activating", recovery_required: true })], {
      "GET /api/v1/backups/sources": () => json({ detail: "maintenance" }, 503),
    });
    expect(
      await screen.findByRole("button", { name: "Continue the interrupted move" }),
    ).toBeVisible();
  });
  it("shows a failed status request", async () => {
    setup([], { "GET /api/v1/storage/migrations": () => json({ detail: "unavailable" }, 503) });
    expect(await screen.findByRole("alert")).toHaveTextContent("could not finish");
  });
  it("prevents incomplete destination submission", async () => {
    const app = setup();
    const user = userEvent.setup();
    await user.selectOptions(
      await screen.findByLabelText("Recent backup"),
      "backup-1:exact-backup-source",
    );
    await user.click(screen.getByRole("button", { name: "Check the plan" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Complete the required destination fields",
    );
    expect(app.requestsWithMethod("POST")).toHaveLength(0);
  });
  it("refreshes a completed operation after a response was lost", async () => {
    const app = setup([aVaultMigration({ state: "activating" })]);
    await screen.findByText("Switching to the new place", { exact: true });
    app.route({
      "GET /api/v1/storage/migrations": () => json([aVaultMigration({ state: "active" })]),
    });
    await userEvent.setup().click(screen.getByRole("button", { name: "Refresh status" }));
    await waitFor(() =>
      expect(screen.getByText("The new place is in use", { exact: true })).toBeVisible(),
    );
  });
});

describe("Migration policy and completion evidence", () => {
  it("submits an explicit migration policy", async () => {
    const app = setup([], {
      "POST /api/v1/storage/migrations/preflight": () => json(aVaultMigration()),
    });
    const user = userEvent.setup();
    await user.type(await screen.findByLabelText("Data directory"), "/new/files");
    await user.type(screen.getByLabelText("Thumbnail directory"), "/new/thumbs");
    await user.clear(screen.getByLabelText("Keep the old files for (days)"));
    await user.type(screen.getByLabelText("Keep the old files for (days)"), "14");
    await user.clear(screen.getByLabelText("Files copied at once"));
    await user.type(screen.getByLabelText("Files copied at once"), "3");
    await user.type(screen.getByLabelText(/Speed limit/), "1048576");
    await user.selectOptions(
      screen.getByLabelText("Recent backup"),
      "backup-1:exact-backup-source",
    );
    await user.click(screen.getByRole("button", { name: "Check the plan" }));
    await screen.findByRole("button", { name: "Start copying" });
    expect(JSON.parse(String(app.requestsWithMethod("POST")[0].body))).toMatchObject({
      policy: { retention_days: 14, concurrency: 3, bandwidth_bytes_per_second: 1048576 },
    });
  });
  it("rejects bandwidth below the supported minimum before requesting a plan", async () => {
    const app = setup();
    const user = userEvent.setup();
    await user.type(await screen.findByLabelText("Data directory"), "/new/files");
    await user.type(screen.getByLabelText("Thumbnail directory"), "/new/thumbs");
    await user.type(screen.getByLabelText(/Speed limit/), "100");
    await user.selectOptions(
      screen.getByLabelText("Recent backup"),
      "backup-1:exact-backup-source",
    );
    await user.click(screen.getByRole("button", { name: "Check the plan" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("at least 1024 bytes per second");
    expect(app.requestsWithMethod("POST")).toHaveLength(0);
  });
  it("shows persisted migration evidence", async () => {
    setup([
      aVaultMigration({
        state: "paused",
        copied_objects: 8,
        copied_bytes: 8192,
        verified_objects: 7,
        verified_bytes: 7168,
        skipped_objects: 2,
        skipped_bytes: 2048,
        failed_objects: 1,
        failed_bytes: 1024,
        delta_objects: 3,
        source_provider_ref: "source-safe-identity",
        destination_provider_ref: "destination-safe-identity",
        capacity_resources: [{ role: "destination", required_bytes: 32768, available_bytes: null }],
        phase_history: [
          { phase: "planned", at: "2026-09-01T10:00:00Z" },
          { phase: "copying", at: "2026-09-01T10:01:00Z" },
        ],
        pre_audit: { id: 4, state: "completed", critical_count: 0, warning_count: 0 },
      }),
    ]);
    expect(await screen.findByText(/source-safe-identity/)).toHaveTextContent(
      "destination-safe-identity",
    );
    expect(screen.getByText("8 files · 8,192 bytes")).toBeVisible();
    expect(screen.getByText("7 files · 7,168 bytes")).toBeVisible();
    expect(screen.getByText("2 files · 2,048 bytes")).toBeVisible();
    expect(screen.getByText("1 files · 1,024 bytes")).toBeVisible();
    expect(screen.getByText(/destination: needs 32,768 bytes · Not measured/)).toBeVisible();
    expect(screen.getByText(/Quick check before the move/)).toBeVisible();
    await userEvent.setup().click(screen.getByText("Steps so far"));
    expect(screen.getByText(/Copying and checking files ·/)).toBeVisible();
  });
  it("keeps cleanup disabled without successful Full audit even after grace", async () => {
    setup([
      aVaultMigration({
        state: "active",
        cleanup_after: "2020-01-01T00:00:00Z",
        full_audit: { id: 4, state: "completed", critical_count: 1, warning_count: 0 },
      }),
    ]);
    await userEvent
      .setup()
      .selectOptions(await screen.findByLabelText("Recent backup"), "backup-1:exact-backup-source");
    expect(screen.getByRole("button", { name: "Delete the old files" })).toBeDisabled();
    expect(screen.getByText(/run a successful full check of the new place/)).toBeVisible();
  });
  it("shows the requested Full audit result", async () => {
    const run = aVaultMigration({ state: "active" });
    const app = setup([run], {
      "POST /api/v1/storage/migrations/migration-1/full-audit": () =>
        json({
          ...run,
          full_audit: { id: 4, state: "completed", critical_count: 0, warning_count: 0 },
        }),
    });
    await userEvent.setup().click(await screen.findByRole("button", { name: "Run full check" }));
    expect(await screen.findByText("completed · 0 serious · 0 warnings")).toBeVisible();
    expect(app.requestsWithMethod("POST")).toHaveLength(1);
    expect(screen.getByText(/The old files are still there/)).toBeVisible();
  });
  it("retains source indefinitely through an explicit action", async () => {
    const run = aVaultMigration({ state: "active" });
    const app = setup([run], {
      "POST /api/v1/storage/migrations/migration-1/retain": () =>
        json({ ...run, cleanup_outcome: "retained_indefinitely", cleanup_after: null }),
    });
    await userEvent
      .setup()
      .click(await screen.findByRole("button", { name: "Keep the old files for good" }));
    expect(await screen.findByText("You chose to keep the old files.")).toBeVisible();
    expect(JSON.parse(String(app.requestsWithMethod("POST")[0].body))).toEqual({
      remove_credentials: false,
    });
  });
  it("requires confirmation before removing credentials for manual cleanup", async () => {
    const run = aVaultMigration({ state: "active" });
    const app = setup([run], {
      "POST /api/v1/storage/migrations/migration-1/retain": () =>
        json({ ...run, cleanup_outcome: "manual_cleanup" }),
    });
    const user = userEvent.setup();
    await user.click(
      await screen.findByRole("button", { name: "Remove access and delete them myself" }),
    );
    expect(screen.getByRole("dialog")).toHaveTextContent("The old files stay");
    expect(app.requestsWithMethod("POST")).toHaveLength(0);
    await user.click(
      screen.getAllByRole("button", { name: "Remove access and delete them myself" }).at(-1)!,
    );
    expect(
      await screen.findByText(
        "PrintStash no longer has access to the old place. Delete the old files there yourself.",
      ),
    ).toBeVisible();
    expect(screen.queryByRole("button", { name: "Delete the old files" })).not.toBeInTheDocument();
    expect(JSON.parse(String(app.requestsWithMethod("POST")[0].body))).toEqual({
      remove_credentials: true,
    });
  });
  it("retries a reported recoverable object failure", async () => {
    const run = aVaultMigration({ state: "failed", retryable: true, failed_objects: 1 });
    const app = setup([run], {
      "GET /api/v1/storage/migrations/migration-1/report": () =>
        json({
          ...run,
          resource_kind_totals: [],
          recent_failures: [
            { object_id: 1, code: "migration_destination_collision", retryable: true },
          ],
        }),
      "POST /api/v1/storage/migrations/migration-1/retry": () =>
        json({ ...run, state: "copying", failed_objects: 0 }),
    });
    expect(await screen.findByText("Recent failures")).toBeVisible();
    expect(screen.getByText(/The new place is not empty/)).toBeVisible();
    await userEvent.setup().click(screen.getByRole("button", { name: "Try failed files again" }));
    expect(await screen.findByText(/Copying goes on if you close/)).toBeVisible();
    expect(app.requestsWithMethod("POST")).toHaveLength(1);
  });
  it("polls durable worker progress without issuing copy or pause mutations", async () => {
    const current = aVaultMigration({ state: "copying" });
    const app = setup([current], {
      "GET /api/v1/storage/migrations/migration-1": () =>
        json({ ...current, state: "ready", verified_objects: 10 }),
    });
    expect(await screen.findByText(/Copying goes on if you close/)).toBeVisible();
    expect(
      await screen.findByRole("button", { name: "Switch to the new place" }, { timeout: 4000 }),
    ).toBeVisible();
    app.unmount();
    expect(app.requestsWithMethod("POST")).toHaveLength(0);
  });
});

describe("Migration report projection", () => {
  it("shows owned byte totals by resource kind", async () => {
    const run = aVaultMigration();
    setup([run], {
      "GET /api/v1/storage/migrations/migration-1/report": () =>
        json({
          ...run,
          recent_failures: [],
          resource_kind_totals: [{ resource_type: "artifact", objects: 8, bytes: 16384 }],
        }),
    });
    await userEvent.setup().click(await screen.findByText("Files by type"));
    expect(screen.getByText("artifact · 8 files · 16,384 bytes")).toBeVisible();
  });
  it("permits cleanup after a successful Full audit with noncritical warnings", async () => {
    setup([
      aVaultMigration({
        state: "active",
        cleanup_after: "2020-01-01T00:00:00Z",
        full_audit: { id: 4, state: "completed", critical_count: 0, warning_count: 1 },
      }),
    ]);
    await userEvent
      .setup()
      .selectOptions(await screen.findByLabelText("Recent backup"), "backup-1:exact-backup-source");
    expect(screen.getByRole("button", { name: "Delete the old files" })).toBeEnabled();
  });
});

describe("Migration recovery navigation", () => {
  it("offers recovery instructions during maintenance", async () => {
    setup([aVaultMigration({ state: "recovery_required", recovery_required: true })]);
    expect(
      await screen.findByRole("link", { name: "How to recover or move back" }),
    ).toHaveAttribute(
      "href",
      "https://github.com/xiao-villamor/PrintStash/blob/main/docs/storage-migration.md",
    );
  });
  it("opens another persisted run from history", async () => {
    setup([aVaultMigration(), aVaultMigration({ id: "older-run", state: "discarded" })]);
    await userEvent
      .setup()
      .selectOptions(await screen.findByLabelText("Previous moves"), "older-run");
    expect(screen.getByText("Move cancelled", { selector: "h4" })).toBeVisible();
    expect(screen.queryByRole("button", { name: "Start copying" })).not.toBeInTheDocument();
  });
  it("prepares a fresh destination after completed cleanup", async () => {
    setup([aVaultMigration({ state: "cleaned", source_retained: false })]);
    await userEvent.setup().click(await screen.findByRole("button", { name: "Plan another move" }));
    expect(screen.getByLabelText("Data directory")).toHaveValue("");
    expect(screen.getByRole("button", { name: "Check the plan" })).toBeDisabled();
  });
  it("discards only the confirmed candidate", async () => {
    const run = aVaultMigration({ state: "paused" });
    const app = setup([run], {
      "POST /api/v1/storage/migrations/migration-1/cleanup": () =>
        json({ ...run, state: "discarded" }),
    });
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Cancel the move" }));
    await user.click(screen.getAllByRole("button", { name: "Cancel the move" }).at(-1)!);
    expect(await screen.findByText("Move cancelled", { selector: "h4" })).toBeVisible();
    expect(JSON.parse(String(app.requestsWithMethod("POST")[0].body))).toEqual({
      confirmation: run.id,
      source: false,
    });
  });
  it("surfaces report download failure without losing saved progress", async () => {
    setup([aVaultMigration()], {
      "GET /api/v1/storage/migrations/migration-1/report": () =>
        json({ detail: "unavailable" }, 503),
    });
    await userEvent.setup().click(await screen.findByRole("button", { name: "Download report" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("could not finish");
    expect(screen.getByRole("button", { name: "Start copying" })).toBeVisible();
  });
});

describe("Migration candidate credentials", () => {
  it("sends fresh candidate credentials without displaying them in the checked plan", async () => {
    const provider = aMigrationProvider({
      id: "s3",
      label: "Object storage",
      fields: [
        {
          name: "bucket",
          label: "Bucket",
          help: "Destination bucket",
          input_type: "text",
          required: true,
          secret: false,
        },
        {
          name: "secret_key",
          label: "Secret key",
          help: "Write-only credential",
          input_type: "password",
          required: true,
          secret: true,
        },
      ],
    });
    const app = setup([], {
      "GET /api/v1/storage/providers": () => json([provider]),
      "POST /api/v1/storage/migrations/preflight": () =>
        json(
          aVaultMigration({
            destination: { provider: "s3", bucket: "candidate-bucket" },
            capacity_warnings: ["capacity_unknown"],
          }),
        ),
    });
    const user = userEvent.setup();
    const secret = await screen.findByLabelText("Secret key");
    expect(secret).toHaveAttribute("type", "password");
    await user.type(screen.getByLabelText("Bucket"), "candidate-bucket");
    await user.type(secret, "migration-test-only-credential");
    await user.selectOptions(
      screen.getByLabelText("Recent backup"),
      "backup-1:exact-backup-source",
    );
    await user.click(screen.getByRole("button", { name: "Check the plan" }));
    await screen.findByRole("button", { name: "Start copying" });
    expect(JSON.parse(String(app.requestsWithMethod("POST")[0].body))).toMatchObject({
      destination: {
        provider: "s3",
        bucket: "candidate-bucket",
        secret_key: "migration-test-only-credential",
      },
    });
    expect(screen.queryByDisplayValue("migration-test-only-credential")).not.toBeInTheDocument();
    expect(screen.queryByText("migration-test-only-credential")).not.toBeInTheDocument();
    expect(screen.getByText("candidate-bucket")).toBeVisible();
  });
  it("blocks destinations unavailable for Vault use", async () => {
    setup([], {
      "GET /api/v1/storage/providers": () =>
        json([aMigrationProvider({ available: false, selectable: false })]),
    });
    await userEvent
      .setup()
      .selectOptions(await screen.findByLabelText("Recent backup"), "backup-1:exact-backup-source");
    expect(screen.getByRole("button", { name: "Check the plan" })).toBeDisabled();
  });
});

describe("Migration read ownership", () => {
  afterEach(() => focusManager.setFocused(undefined));
  it("aborts migration startup when its view is disposed", async () => {
    const held = Promise.withResolvers<Response>();
    let signal: AbortSignal | null | undefined;
    const app = setup([], {
      "GET /api/v1/storage/migrations": (_url, init) => {
        signal = init?.signal;
        return held.promise;
      },
    });
    await waitFor(() => expect(signal).toBeDefined());
    app.unmount();
    expect(signal?.aborted).toBe(true);
    await act(async () => held.resolve(json([])));
  });
  it("exposes backup discovery failure without reporting an empty catalog", async () => {
    setup([aVaultMigration({ state: "paused", recovery_required: true })], {
      "GET /api/v1/backups/sources": () => json({ detail: "unavailable" }, 503),
    });
    expect(
      await screen.findByRole("button", { name: "Continue the interrupted move" }),
    ).toBeVisible();
    expect(screen.getByRole("alert")).toBeVisible();
  });
  it("retires migration confirmations with their private session", async () => {
    const app = setup([aVaultMigration()]);
    await userEvent.click(await screen.findByRole("button", { name: "Cancel the move" }));
    act(() => clearLogin());
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(app.requestsWithMethod("POST")).toHaveLength(0);
  });
  it("cancels an obsolete status read before publishing an acknowledged pause", async () => {
    const held = Promise.withResolvers<Response>();
    let signal: AbortSignal | null | undefined;
    const run = aVaultMigration({ state: "copying" });
    const app = setup([run], {
      "GET /api/v1/storage/migrations/migration-1": (_url, init) => {
        signal = init?.signal;
        return held.promise;
      },
      "POST /api/v1/storage/migrations/migration-1/pause": () => json({ ...run, state: "paused" }),
    });
    await screen.findByRole("button", { name: "Pause" });
    let pending: Promise<void>;
    act(() => {
      pending = app.client.invalidateQueries({ queryKey: migrationKeys.run(run.id), exact: true });
    });
    await waitFor(() => expect(signal).toBeDefined());
    await userEvent.click(screen.getByRole("button", { name: "Pause" }));
    expect(await screen.findByRole("button", { name: "Resume copying" })).toBeVisible();
    expect(signal?.aborted).toBe(true);
    await act(async () => {
      held.resolve(json(run));
      await pending;
    });
    expect(screen.getByRole("button", { name: "Resume copying" })).toBeVisible();
  });
  it("keeps migration commands disabled after access is denied", async () => {
    const app = setup([aVaultMigration()]);
    await screen.findByRole("button", { name: "Start copying" });
    app.route({ "GET /api/v1/storage/migrations": () => json({ detail: "forbidden" }, 403) });
    await userEvent.click(screen.getByRole("button", { name: "Refresh status" }));
    await waitFor(() => expect(screen.queryByRole("button", { name: "Start copying" })).toBeNull());
    expect(screen.queryByText("source-identity")).toBeNull();
    expect(app.requestsWithMethod("POST")).toHaveLength(0);
  });
  it("requires renewed review after the confirmed migration changes", async () => {
    const run = aVaultMigration();
    const app = setup([run]);
    await userEvent.click(await screen.findByRole("button", { name: "Start copying" }));
    act(() =>
      app.client.setQueryData(migrationKeys.run(run.id), { ...run, plan_digest: "different-plan" }),
    );
    await userEvent.click(screen.getAllByRole("button", { name: "Start copying" }).at(-1)!);
    expect(await screen.findByRole("alert")).toBeVisible();
    expect(app.requestsWithMethod("POST")).toHaveLength(0);
  });
  it("preserves migration destination edits across catalog refresh", async () => {
    const app = setup();
    await userEvent.type(await screen.findByLabelText("Data directory"), "/new/kept");
    app.route({ "GET /api/v1/storage/providers": () => json([aMigrationProvider()]) });
    await userEvent.click(screen.getByRole("button", { name: "Refresh status" }));
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Refresh status" })).toBeEnabled(),
    );
    expect(screen.getByLabelText("Data directory")).toHaveValue("/new/kept");
  });

  it("stops automatic status retries after a read failure", async () => {
    let reads = 0;
    const app = setup([aVaultMigration({ state: "copying" })], {
      "GET /api/v1/storage/migrations/migration-1": () => {
        reads += 1;
        return json({ detail: "unavailable" }, 503);
      },
    });
    app.client.setDefaultOptions({
      queries: { retry: false, staleTime: Infinity, refetchOnWindowFocus: true },
    });
    expect(await screen.findByRole("alert", {}, { timeout: 3500 })).toBeVisible();
    act(() => {
      focusManager.setFocused(false);
      focusManager.setFocused(true);
    });
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 2200));
    });
    expect(reads).toBe(1);
    app.route({
      "GET /api/v1/storage/migrations": () => json([aVaultMigration({ state: "ready" })]),
    });
    await userEvent.click(screen.getByRole("button", { name: "Refresh status" }));
    expect(await screen.findByRole("button", { name: "Switch to the new place" })).toBeEnabled();
  }, 10000);
  it("preserves the selected migration across history reorder", async () => {
    const current = aVaultMigration({ source_provider_ref: "selected-source" });
    const another = aVaultMigration({ id: "migration-2", source_provider_ref: "other-source" });
    const app = setup([current, another], {
      "GET /api/v1/storage/migrations/migration-2/report": () =>
        json({ ...another, resource_kind_totals: [], recent_failures: [] }),
    });
    await screen.findByText(/selected-source/);
    app.route({ "GET /api/v1/storage/migrations": () => json([another, current]) });
    await userEvent.click(screen.getByRole("button", { name: "Refresh status" }));
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Refresh status" })).toBeEnabled(),
    );
    expect(screen.getByText(/selected-source/)).toBeVisible();
    expect(screen.queryByText(/other-source/)).toBeNull();
  });

  it("retains required provider defaults when editing a destination", async () => {
    const provider = aMigrationProvider();
    const app = setup([], {
      "GET /api/v1/storage/providers": () =>
        json([
          aMigrationProvider({
            fields: [
              {
                name: "root",
                label: "Root",
                help: "Dedicated folder",
                input_type: "path",
                required: true,
                secret: false,
                default: "vault-data",
              },
              ...provider.fields,
            ],
          }),
        ]),
      "POST /api/v1/storage/migrations/preflight": () => json(aVaultMigration()),
    });
    await userEvent.type(await screen.findByLabelText("Data directory"), "/new/files");
    await userEvent.type(screen.getByLabelText("Thumbnail directory"), "/new/thumbs");
    await userEvent.selectOptions(
      screen.getByLabelText("Recent backup"),
      "backup-1:exact-backup-source",
    );
    await userEvent.click(screen.getByRole("button", { name: "Check the plan" }));
    expect(await screen.findByRole("button", { name: "Start copying" })).toBeVisible();
    expect(JSON.parse(app.requestsWithMethod("POST")[0].body).destination).toEqual({
      provider: "local",
      root: "vault-data",
      data_dir: "/new/files",
      thumb_dir: "/new/thumbs",
    });
  });

  it("hides a migration when command recovery confirms revoked access", async () => {
    setup([aVaultMigration({ state: "copying" })], {
      "POST /api/v1/storage/migrations/migration-1/pause": () => json({ detail: "forbidden" }, 403),
      "GET /api/v1/storage/migrations/migration-1": () => json({ detail: "forbidden" }, 403),
    });
    await userEvent.click(await screen.findByRole("button", { name: "Pause" }));
    await waitFor(() => expect(screen.queryByRole("button", { name: "Pause" })).toBeNull());
    expect(screen.queryByText(/source-identity/)).toBeNull();
  });
});
