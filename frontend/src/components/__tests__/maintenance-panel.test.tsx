/*
 * The audit that checks the vault against itself.
 *
 * The database says a file exists; the storage backend is where it actually
 * lives, and the two can drift — a blob deleted out from under the row, a
 * checksum that no longer matches, an external volume that unmounted. Nobody
 * notices until they try to print, which is the worst possible moment. This
 * panel is the only place that difference is visible.
 *
 * Severity is the whole point of the list. A missing artifact is data loss; an
 * unreferenced thumbnail is housekeeping. Presenting them alike buries the one
 * finding worth acting on tonight among forty that can wait, so the filter is
 * load-bearing rather than a convenience.
 *
 * Repair mutates storage, so it stops at a confirmation. "Ignore" does not — it
 * only silences a finding — and conflating the two would put a destructive
 * action one click away.
 *
 * A code this build has no wording for renders as the raw code. A blank label
 * would hide a finding entirely, which is the one outcome an integrity check
 * must never produce.
 */

import "@testing-library/jest-dom/vitest";
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { clearLogin } from "@/lib/auth-store";
import { MaintenancePanel } from "@/components/maintenance-panel";
import { json, renderApp, type RenderAppOptions } from "@/test-support/render";
import type { VaultAuditFinding, VaultAuditRun } from "@/types";

const FROZEN_NOW = "2026-01-01T00:00:00Z";

function aFinding(over: Partial<VaultAuditFinding> = {}): VaultAuditFinding {
  return {
    id: 11,
    run_id: 1,
    code: "owned_blob_missing",
    severity: "critical",
    resource_type: "file",
    resource_identifier: "files/1/cube.stl",
    repair_action: "requeue",
    state: "open",
    details: {},
    details_unreadable: false,
    created_at: FROZEN_NOW,
    resolved_at: null,
    resolved_by: null,
    ...over,
  };
}

const ARCHIVE = "printstash-backup-20260101-000000-abc123.tar.gz";

function aStoppedDeletion(over: Partial<VaultAuditFinding> = {}): VaultAuditFinding {
  return aFinding({
    code: "backup_deletion_blocked",
    severity: "warning",
    resource_type: "backup",
    resource_identifier: ARCHIVE,
    repair_action: "retry_backup_deletion",
    details: {
      deletion_intent_id: 7,
      destination: "Offsite MinIO",
      location: "bucket/offsite/printstash-backups",
      version_id: "version-a",
      authorized_at: "2026-01-02T12:00:00+00:00",
    },
    ...over,
  });
}

function anAudit(over: Partial<VaultAuditRun> = {}): VaultAuditRun {
  return {
    id: 1,
    requested_by: 1,
    mode: "quick",
    state: "completed",
    info_count: 0,
    warning_count: 0,
    critical_count: 1,
    progress: 100,
    current_phase: null,
    error_code: null,
    started_at: FROZEN_NOW,
    finished_at: FROZEN_NOW,
    created_at: FROZEN_NOW,
    findings: [aFinding()],
    ...over,
  };
}

const A_BACKUP = {
  backup_id: "2026-01-01T000000Z",
  created_at: FROZEN_NOW,
  location: "local",
  app_version: "0.12.1",
  file_count: 42,
  size_bytes: 1024,
  storage_backend: "local",
  source_ref: "local-source",
  provider_ref: "local",
  namespace: "vault-backups",
  key: "printstash-backups/2026-01-01T000000Z.tar.gz",
  prefix: "printstash-backups/",
  archive_sha256: "a".repeat(64),
};

function renderPanel(options: RenderAppOptions & { audit?: VaultAuditRun | null } = {}) {
  const { audit = anAudit(), routes = {}, ...rest } = options;
  return renderApp(<MaintenancePanel />, {
    routes: {
      "GET /api/v1/maintenance/audits": json(audit ? [audit] : []),
      "GET /api/v1/backups/sources": json([]),
      ...routes,
    },
    ...rest,
  });
}

beforeEach(() => {
  window.localStorage.clear();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("MaintenancePanel", () => {
  it("shares audit history between maintenance readers", async () => {
    const view = renderPanel();
    await screen.findByText("Recent checks");
    expect(
      view
        .requestsWithMethod("GET")
        .filter((request) => request.url.endsWith("/maintenance/audits")),
    ).toHaveLength(1);
  });
  it("distinguishes failed audit reads from an empty history", async () => {
    renderPanel({
      routes: { "GET /api/v1/maintenance/audits": json({ detail: "unavailable" }, 503) },
    });
    expect(await screen.findByRole("button", { name: "Retry check history" })).toBeVisible();
    expect(screen.getAllByText("Check history could not be loaded.")).toHaveLength(1);
    expect(screen.queryByText("No checks yet. Start with a quick check.")).not.toBeInTheDocument();
  });
  it("retires maintenance command feedback on unmount", async () => {
    const pending = Promise.withResolvers<Response>();
    let signal: AbortSignal | null | undefined;
    const view = renderPanel({
      audit: null,
      routes: {
        "POST /api/v1/maintenance/audits": (_url, init) => {
          signal = init?.signal;
          return pending.promise;
        },
      },
    });
    await userEvent.click(await screen.findByRole("button", { name: "Run quick check" }));
    view.unmount();
    expect(signal?.aborted).toBe(true);
    await act(async () => pending.resolve(json(anAudit())));
    expect(view.client.getQueryData(["maintenance", "audits"])).toEqual([]);
  });
  it("retires an audit command on session change", async () => {
    const pending = Promise.withResolvers<Response>();
    let signal: AbortSignal | null | undefined;
    const view = renderPanel({
      audit: null,
      routes: {
        "POST /api/v1/maintenance/audits": (_url, init) => {
          signal = init?.signal;
          return pending.promise;
        },
      },
    });
    await userEvent.click(await screen.findByRole("button", { name: "Run quick check" }));
    await act(async () => clearLogin());
    expect(signal?.aborted).toBe(true);
    await act(async () => pending.resolve(json(anAudit())));
    expect(view.client.getQueryData(["maintenance", "audits"])).toBeUndefined();
    expect(screen.queryByText("Owned Artifact is missing")).not.toBeInTheDocument();
  });
  it("reports audit cancellation failure", async () => {
    renderPanel({
      audit: anAudit({ state: "running" }),
      routes: {
        "POST /api/v1/maintenance/audits/1/cancel": json({ detail: "cancel_unavailable" }, 503),
      },
    });
    await userEvent.click(await screen.findByRole("button", { name: "Cancel" }));
    expect(
      await screen.findByText(
        "The server had a problem. Try again in a moment. Error: cancel_unavailable",
      ),
    ).toBeVisible();
  });
  it("keeps failed repair confirmation open", async () => {
    renderPanel({
      audit: anAudit({ findings: [aFinding()] }),
      routes: {
        "POST /api/v1/maintenance/findings/11/repair": json({ detail: "repair_unavailable" }, 503),
      },
    });
    await userEvent.click(await screen.findByRole("button", { name: "Repair" }));
    const dialog = await screen.findByRole("dialog");
    await userEvent.click(within(dialog).getByRole("button", { name: "Repair" }));
    expect(
      await screen.findByText(
        "The server had a problem. Try again in a moment. Error: repair_unavailable",
      ),
    ).toBeVisible();
    expect(dialog).toBeVisible();
  });
  it("groups the maintenance heading with its check controls", async () => {
    renderPanel({ audit: null });

    const section = screen.getByRole("region", { name: "Check your files now" });
    expect(
      within(section).getByText(
        "Check whether PrintStash can still find the files it tracks and whether the library records match.",
      ),
    ).toBeVisible();
    expect(await within(section).findByRole("button", { name: "Run quick check" })).toBeVisible();
  });

  describe("before anything has been audited", () => {
    it("says so", async () => {
      const view = renderPanel({ audit: null });

      expect(
        await screen.findByText("No checks yet. Start with a quick check."),
      ).toBeInTheDocument();
      expect(
        view
          .requestsWithMethod("GET")
          .some((request) => request.url.includes("/maintenance/audits/latest")),
      ).toBe(false);
    });

    it("offers a quick audit", async () => {
      renderPanel({ audit: null });

      await waitFor(() =>
        expect(screen.getByRole("button", { name: "Run quick check" })).toBeEnabled(),
      );
    });

    it("offers a full audit as well", async () => {
      // Quick skips checksum reads, which is the difference between a minute
      // and an hour on a large vault — they are not interchangeable.
      renderPanel({ audit: null });

      await waitFor(() =>
        expect(screen.getByRole("button", { name: "Run full check" })).toBeEnabled(),
      );
    });
  });

  describe("starting one", () => {
    it("asks for the mode the operator chose", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderPanel({
        audit: null,
        routes: { "POST /api/v1/maintenance/audits": json(anAudit({ mode: "full" })) },
      });

      await user.click(await screen.findByRole("button", { name: "Run full check" }));

      await waitFor(() =>
        expect(JSON.parse(requestsWithMethod("POST").at(-1)?.body ?? "{}")).toMatchObject({
          mode: "full",
        }),
      );
    });

    it("will not start a second one while the first is running", async () => {
      // Two audits over the same storage double the read load for no extra
      // information.
      renderPanel({ audit: anAudit({ state: "running", progress: 40 }) });

      expect(await screen.findByRole("button", { name: "Run quick check" })).toBeDisabled();
    });

    it("offers a way to stop one mid-run", async () => {
      renderPanel({ audit: anAudit({ state: "running", progress: 40 }) });

      expect(await screen.findByRole("button", { name: "Cancel" })).toBeInTheDocument();
    });

    it("keeps cancellation available while a completed audit repairs derived data", async () => {
      renderPanel({
        audit: anAudit({ state: "completed", current_phase: "auto_repair", progress: 100 }),
      });

      expect(await screen.findByRole("button", { name: "Cancel" })).toBeInTheDocument();
      expect(screen.getByRole("button", { name: "Run quick check" })).toBeDisabled();
    });

    it("reports how far along it is", async () => {
      renderPanel({ audit: anAudit({ state: "running", progress: 40 }) });

      expect(await screen.findByLabelText("40 percent complete")).toBeInTheDocument();
    });
  });

  describe("what the audit found", () => {
    it("names a finding in words rather than codes", async () => {
      renderPanel();

      expect(await screen.findByText("Owned Artifact is missing")).toBeInTheDocument();
    });

    it.each([
      ["owned_blob_missing", "Verwaltetes Artefakt fehlt"],
      ["artifact_cache_corrupt", "Artefaktcache ist beschädigt"],
      ["backup_digest_mismatch", "Prüfsumme des Backups stimmt nicht überein"],
    ])("localizes the Vault Audit finding %s", async (code, label) => {
      renderPanel({ locale: "de", audit: anAudit({ findings: [aFinding({ code })] }) });

      expect(await screen.findByText(label)).toBeVisible();
    });

    it("falls back to the raw code for a finding this build does not know", async () => {
      // A blank label hides a finding entirely, which is the one outcome an
      // integrity check must never produce.
      renderPanel({ audit: anAudit({ findings: [aFinding({ code: "brand_new_check" })] }) });

      expect(await screen.findByText("brand_new_check")).toBeInTheDocument();
    });

    it("says which resource it is about", async () => {
      renderPanel();

      expect(await screen.findByText(/files\/1\/cube\.stl/)).toBeInTheDocument();
    });

    it("explains the space retained by unlinked files", async () => {
      renderPanel({
        audit: anAudit({
          critical_count: 0,
          info_count: 2,
          findings: [
            aFinding({
              code: "unowned_blob_detected",
              severity: "info",
              resource_identifier: "retained.stl",
              repair_action: null,
              details: { actual_size: 2048 },
            }),
            aFinding({
              id: 12,
              code: "unowned_blob_detected",
              severity: "info",
              resource_identifier: "retained.gcode",
              repair_action: null,
              details: { actual_size: 2048 },
            }),
          ],
        }),
      });

      expect(await screen.findByText("Retained unlinked files")).toBeInTheDocument();
      expect(screen.getByText("2 files · 4 KB potentially reclaimable after review")).toBeVisible();
      expect(
        screen.getByText(/PrintStash keeps them because it cannot prove they are safe to delete/),
      ).toBeVisible();
    });

    it("describes retained file metadata in human terms", async () => {
      renderPanel({
        audit: anAudit({
          critical_count: 0,
          info_count: 1,
          findings: [
            aFinding({
              code: "unowned_blob_detected",
              severity: "info",
              resource_identifier: "retained.stl",
              repair_action: null,
              details: {
                actual_size: 2048,
                modified_at: "2026-01-01T00:00:00Z",
              },
            }),
          ],
        }),
      });

      expect(await screen.findByText(/STL file · 2 KB · Modified/)).toBeVisible();
    });

    it("admits when retained file metadata is unavailable", async () => {
      renderPanel({
        audit: anAudit({
          critical_count: 0,
          info_count: 1,
          findings: [
            aFinding({
              code: "unowned_blob_detected",
              severity: "info",
              resource_identifier: "retained.stl",
              repair_action: null,
            }),
          ],
        }),
      });

      expect(await screen.findByText("1 file · Size unavailable")).toBeVisible();
      expect(screen.getByText("STL file · Size and modification time unavailable")).toBeVisible();
    });

    it("loads findings omitted from the audit summary", async () => {
      renderPanel({
        audit: anAudit({ findings: [] }),
        routes: { "GET /api/v1/maintenance/audits/1": json(anAudit()) },
      });

      expect(await screen.findByText("1 finding")).toBeVisible();
      expect(await screen.findByText("Owned Artifact is missing")).toBeVisible();
      expect(screen.queryByText("No problems found in this check.")).not.toBeInTheDocument();
    });

    it("reports when details are unavailable for a check with findings", async () => {
      renderPanel({
        audit: anAudit({ findings: [] }),
        routes: { "GET /api/v1/maintenance/audits/1": json({ detail: "unavailable" }, 503) },
      });

      expect(await screen.findByText("Could not load the finding details.")).toBeVisible();
      expect(screen.queryByText("No problems found in this check.")).not.toBeInTheDocument();
    });

    it("describes the phase of a running check", async () => {
      renderPanel({
        audit: anAudit({
          state: "running",
          current_phase: "database",
          critical_count: 0,
          findings: [],
        }),
      });

      expect(await screen.findByText("Checking records in the library catalog…")).toBeVisible();
    });

    it("says so when the audit found nothing", async () => {
      renderPanel({ audit: anAudit({ critical_count: 0, findings: [] }) });

      expect(await screen.findByText("No problems found in this check.")).toBeInTheDocument();
      expect(screen.queryByLabelText("100 percent complete")).not.toBeInTheDocument();
    });

    it("narrows the list to one severity", async () => {
      // Data loss and housekeeping presented alike buries the one finding worth
      // acting on tonight.
      const user = userEvent.setup();
      renderPanel({
        audit: anAudit({
          warning_count: 1,
          findings: [
            aFinding(),
            aFinding({ id: 12, code: "thumbnail_missing", severity: "warning" }),
          ],
        }),
      });
      await screen.findByText("Owned Artifact is missing");

      await user.click(screen.getByRole("button", { name: "warning 1" }));

      expect(screen.queryByText("Owned Artifact is missing")).toBeNull();
    });
  });

  describe("acting on a finding", () => {
    it("asks before repairing", async () => {
      // A repair mutates storage; there is nothing behind it.
      const user = userEvent.setup();
      const { requestsWithMethod } = renderPanel();
      await screen.findByText("Owned Artifact is missing");

      await user.click(screen.getByRole("button", { name: /Repair/ }));

      expect(requestsWithMethod("POST").some((call) => call.url.includes("/repair"))).toBe(false);
    });

    it("repairs once confirmed", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderPanel({
        routes: {
          "POST /api/v1/maintenance/findings/11/repair": json(aFinding({ state: "resolved" })),
          "GET /api/v1/maintenance/audits/1": json(anAudit({ findings: [] })),
        },
      });
      await screen.findByText("Owned Artifact is missing");
      await user.click(screen.getByRole("button", { name: /Repair/ }));

      await user.click(
        within(await screen.findByRole("dialog")).getByRole("button", { name: "Repair" }),
      );

      await waitFor(() =>
        expect(
          requestsWithMethod("POST").some((call) => call.url.endsWith("/findings/11/repair")),
        ).toBe(true),
      );
    });

    it("tells two stopped deletions of one archive apart", async () => {
      renderPanel({
        audit: anAudit({
          findings: [
            aStoppedDeletion(),
            aStoppedDeletion({
              id: 12,
              details: {
                deletion_intent_id: 8,
                destination: "NAS",
                location: "nas-bucket/printstash-backups",
                version_id: "version-b",
                authorized_at: "2026-02-03T12:00:00+00:00",
              },
            }),
          ],
        }),
      });

      expect(await screen.findAllByText(ARCHIVE)).toHaveLength(2);
      for (const fact of [
        "Offsite MinIO",
        "bucket/offsite/printstash-backups",
        "version-a",
        /Jan 2, 2026/,
        "NAS",
        "nas-bucket/printstash-backups",
        "version-b",
        /Feb 3, 2026/,
      ]) {
        expect(screen.getByText(fact)).toBeVisible();
      }
    });

    it("says when a stopped deletion recorded no version", async () => {
      renderPanel({
        audit: anAudit({
          findings: [
            aStoppedDeletion({
              repair_action: null,
              details: { ...aStoppedDeletion().details, version_id: null },
            }),
          ],
        }),
      });

      expect(await screen.findByText("Not recorded")).toBeVisible();
      expect(
        screen.queryByRole("button", { name: "Delete backup version" }),
      ).not.toBeInTheDocument();
    });

    it("confirms which backup version a retried deletion removes", async () => {
      const user = userEvent.setup();
      renderPanel({ audit: anAudit({ findings: [aStoppedDeletion()] }) });

      await user.click(await screen.findByRole("button", { name: "Delete backup version" }));
      const dialog = await screen.findByRole("dialog", { name: "Delete backup version?" });

      expect(dialog).toHaveTextContent("permanently delete this exact backup version");
      for (const fact of [
        ARCHIVE,
        "Offsite MinIO",
        "bucket/offsite/printstash-backups",
        "version-a",
        /Jan 2, 2026/,
      ]) {
        expect(within(dialog).getByText(fact)).toBeVisible();
      }
      expect(within(dialog).getByRole("button", { name: "Delete backup version" })).toBeEnabled();
      expect(within(dialog).queryByRole("button", { name: "Repair" })).not.toBeInTheDocument();
    });

    it("localizes the confirmation of a retried deletion", async () => {
      const user = userEvent.setup();
      renderPanel({ locale: "es", audit: anAudit({ findings: [aStoppedDeletion()] }) });

      await user.click(await screen.findByRole("button", { name: "Eliminar versión de la copia" }));

      const dialog = await screen.findByRole("dialog", {
        name: "¿Eliminar esta versión de la copia?",
      });
      expect(within(dialog).getByText("Eliminación solicitada")).toBeVisible();
    });

    it("explains why a retried deletion kept the copy", async () => {
      const user = userEvent.setup();
      renderPanel({
        audit: anAudit({ findings: [aStoppedDeletion()] }),
        routes: {
          "POST /api/v1/maintenance/findings/11/repair": json(
            { detail: "backup_deletion_target_unavailable" },
            409,
          ),
        },
      });
      await user.click(await screen.findByRole("button", { name: "Delete backup version" }));
      const dialog = await screen.findByRole("dialog");

      await user.click(within(dialog).getByRole("button", { name: "Delete backup version" }));

      expect(
        await screen.findByText(
          "The destination that holds this copy is disconnected or has changed, so nothing was deleted. Restore its original settings, then try again.",
        ),
      ).toBeVisible();
    });

    it("marks a finding reviewed without asking", async () => {
      // Review only acknowledges it; nothing on disk changes, so a confirmation
      // would train the operator to click through the one that matters.
      const user = userEvent.setup();
      const { requestsWithMethod } = renderPanel({
        routes: {
          "POST /api/v1/maintenance/findings/11/ignore": json(aFinding({ state: "ignored" })),
          "GET /api/v1/maintenance/audits/1": json(anAudit({ findings: [] })),
        },
      });
      await screen.findByText("Owned Artifact is missing");

      await user.click(screen.getByRole("button", { name: "Mark reviewed" }));

      await waitFor(() =>
        expect(
          requestsWithMethod("POST").some((call) => call.url.endsWith("/findings/11/ignore")),
        ).toBe(true),
      );
      expect(await screen.findByText("Marked as reviewed. No files were changed.")).toBeVisible();
    });

    it("explains a finding whose stored details are damaged", async () => {
      renderPanel({
        audit: anAudit({ findings: [aFinding({ details_unreadable: true })] }),
      });

      expect(
        await screen.findByText(
          "This finding's stored details can't be read, so it can't be repaired automatically. Mark it reviewed and run the audit again.",
        ),
      ).toBeVisible();
      expect(screen.queryByRole("button", { name: /Repair/ })).toBeNull();
      expect(screen.getByRole("button", { name: "Mark reviewed" })).toBeEnabled();
    });

    it("explains a repair the server refused for damaged details", async () => {
      const user = userEvent.setup();
      renderPanel({
        routes: {
          "POST /api/v1/maintenance/findings/11/repair": json(
            { detail: "audit_finding_details_unreadable" },
            422,
          ),
        },
      });
      await screen.findByText("Owned Artifact is missing");
      await user.click(screen.getByRole("button", { name: /Repair/ }));

      await user.click(
        within(await screen.findByRole("dialog")).getByRole("button", { name: "Repair" }),
      );

      expect(
        await screen.findByText(
          "This finding's stored details can't be read, so it can't be repaired automatically. Mark it reviewed and run the audit again.",
        ),
      ).toBeVisible();
    });

    it("offers no repair for a finding nothing can fix", async () => {
      // An unclaimed storage object has no repair action; a button that 400s
      // reads as the audit being broken.
      renderPanel({ audit: anAudit({ findings: [aFinding({ repair_action: null })] }) });

      await screen.findByText("Owned Artifact is missing");
      expect(screen.queryByRole("button", { name: /Repair/ })).toBeNull();
    });
  });

  describe("verifying a backup", () => {
    it("shows the credential-free source details", async () => {
      renderPanel({ routes: { "GET /api/v1/backups/sources": json([A_BACKUP]) } });

      const user = userEvent.setup();
      await user.click(await screen.findByText("Storage details"));
      expect(screen.getByText("Locator: local-source")).toBeInTheDocument();
      expect(screen.getByText("Provider: local…")).toBeInTheDocument();
      expect(
        screen.getByText("Exact key: printstash-backups/2026-01-01T000000Z.tar.gz"),
      ).toBeInTheDocument();
      expect(screen.getByText("Prefix: printstash-backups/")).toBeInTheDocument();
      expect(screen.getByText(/SHA-256 a{16}/)).toBeInTheDocument();
    });

    it("says a backup has not been checked this session", async () => {
      // Verification reads the whole archive, so it is never done implicitly —
      // and an unverified backup must not read as a verified one.
      renderPanel({ routes: { "GET /api/v1/backups/sources": json([A_BACKUP]) } });

      expect(await screen.findByText("Not verified this session")).toBeInTheDocument();
    });

    it("reports what a good archive contained", async () => {
      const user = userEvent.setup();
      renderPanel({
        routes: {
          "GET /api/v1/backups/sources": json([A_BACKUP]),
          "POST /api/v1/backups/2026-01-01T000000Z/verify": json({
            backup_id: A_BACKUP.backup_id,
            valid: true,
            app_compatible: true,
            manifest_version: "1",
            checked_members: 42,
            findings: [],
          }),
        },
      });

      await user.click(await screen.findByRole("button", { name: /Verify/ }));

      expect(await screen.findByText("42 members verified")).toBeInTheDocument();
    });

    it("keeps verification state keyed by exact source", async () => {
      const user = userEvent.setup();
      const { requests } = renderPanel({
        routes: {
          "GET /api/v1/backups/sources": json([
            { ...A_BACKUP, source_ref: "local-source" },
            { ...A_BACKUP, source_ref: "s3-source", location: "s3" },
          ]),
          "POST /api/v1/backups/2026-01-01T000000Z/verify": json({
            backup_id: A_BACKUP.backup_id,
            valid: true,
            app_compatible: true,
            manifest_version: "1",
            checked_members: 42,
            findings: [],
          }),
        },
      });

      await screen.findAllByRole("button", { name: /Verify/ });
      expect(requests().some((call) => call.url.endsWith("/api/v1/backups/sources"))).toBe(true);
      const verifyButtons = await screen.findAllByRole("button", { name: /Verify/ });
      await user.click(verifyButtons[0]);
      await waitFor(() =>
        expect(requests().some((call) => call.url.includes("verify?source_ref=local-source"))).toBe(
          true,
        ),
      );
      await user.click(verifyButtons[1]);
      await waitFor(() =>
        expect(requests().some((call) => call.url.includes("verify?source_ref=s3-source"))).toBe(
          true,
        ),
      );
    });

    it("reports an archive that did not verify", async () => {
      // A backup nobody can restore is worse than no backup, because it is
      // counted on.
      const user = userEvent.setup();
      renderPanel({
        routes: {
          "GET /api/v1/backups/sources": json([A_BACKUP]),
          "POST /api/v1/backups/2026-01-01T000000Z/verify": json({
            backup_id: A_BACKUP.backup_id,
            valid: false,
            app_compatible: true,
            manifest_version: "1",
            checked_members: 42,
            findings: [{ code: "backup_member_missing", member: "files/1/cube.stl" }],
          }),
        },
      });

      await user.click(await screen.findByRole("button", { name: /Verify/ }));

      expect(await screen.findByText("1 verification findings")).toBeInTheDocument();
    });
  });
});
