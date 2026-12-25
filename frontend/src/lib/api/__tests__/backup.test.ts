/**
 * Creating, listing, restoring, and downloading a whole-library backup.
 *
 * `downloadBackup` is the reason this file exists in the shape it does: it is the
 * only API client that drives the browser's own download machinery rather than
 * returning data. It builds an object URL, synthesises an anchor, clicks it, and
 * has to clean both up — a leaked blob URL pins the entire archive in memory for
 * the tab's lifetime, and a leaked anchor accumulates in the document on every
 * download.
 *
 * The filename is the visible half of that contract. The server names the file in
 * `Content-Disposition`; when it does not, the fallback has to still be something
 * a user can find on their disk rather than an id.
 *
 * A backup id is a timestamp, so every path that carries one has to survive URL
 * encoding — `restoreBackup` is pinned on the encoded form for that reason.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  adoptLocalBackup,
  adoptRemoteBackup,
  adoptS3Backup,
  backupFromJob,
  createBackup,
  downloadBackup,
  deleteBackup,
  listBackupSources,
  listBackups,
  listBackupRuns,
  retryBackupDestination,
  listUnownedLocalBackups,
  listUnownedRemoteBackups,
  listUnownedS3Backups,
  restoreBackup,
  uploadBackup,
} from "@/lib/api/backup";
import { aJob } from "@/test-support/factories";

import { expectRequest, fetchMock, lastCall, respondWith } from "./_wire";

/** Replace the object-URL machinery, recording what the client created and released. */
function stubDownload() {
  const created: string[] = [];
  const revoked: string[] = [];
  vi.stubGlobal("URL", {
    ...URL,
    createObjectURL: () => {
      created.push("blob:x");
      return "blob:x";
    },
    revokeObjectURL: (url: string) => revoked.push(url),
  });
  return { created, revoked };
}

/** Record the `download` attribute of every anchor the client clicks. */
function recordClicks(): string[] {
  const clicked: string[] = [];
  vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(
    function (this: HTMLAnchorElement) {
      clicked.push(this.download);
    },
  );
  return clicked;
}

beforeEach(() => {
  vi.stubGlobal("fetch", fetchMock);
  fetchMock.mockReset();

  window.localStorage.clear();
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("createBackup", () => {
  it("queues a new archive as a Job", async () => {
    respondWith({ job_id: "backup-job", state: "queued", message: "queued" });

    await expect(createBackup()).resolves.toMatchObject({ job_id: "backup-job" });

    expectRequest("/api/v1/backups", "POST");
  });

  it("surfaces a backup already in progress", async () => {
    respondWith({ detail: "backup_in_progress" }, 409);

    await expect(createBackup()).rejects.toMatchObject({
      status: 409,
      code: "backup_in_progress",
    });
  });
});

describe("backupFromJob", () => {
  const RESULT = {
    backup_id: "2026-01-01T000000Z",
    created_at: "2026-01-01T00:00:00Z",
    size_bytes: 1024,
    file_count: 3,
    storage_backend: "local",
    app_version: "0.14.0",
    location: "local",
    source_ref: "local-source",
    outcome: "completed" as const,
  };

  it("reads the new backup from a completed Job", () => {
    expect(backupFromJob(aJob({ kind: "backups.create", result: RESULT }))).toMatchObject({
      backup_id: RESULT.backup_id,
      file_count: 3,
      source_ref: "local-source",
      outcome: "completed",
    });
  });

  it("has no backup for a Job that failed", () => {
    expect(backupFromJob(aJob({ state: "failed", result: RESULT }))).toBeNull();
  });

  it("has no backup for a result that is not one", () => {
    // A scheduled occurrence that was not due completes with `skipped`.
    expect(backupFromJob(aJob({ result: { name: "not a backup" } }))).toBeNull();
  });
});

describe("uploadBackup", () => {
  it("posts the archive as multipart form data", async () => {
    respondWith({ backup_id: "uploaded" });
    const archive = new File(["archive"], "printstash-backup-upload.tar.gz", {
      type: "application/gzip",
    });

    await uploadBackup(archive);

    expectRequest("/api/v1/backups/upload", "POST");
    expect(fetchMock.mock.calls.at(-1)?.[1]?.body).toBeInstanceOf(FormData);
  });
});

describe("listBackups", () => {
  it("reads the archives the server holds", async () => {
    respondWith([]);

    await listBackups();

    expectRequest("/api/v1/backups");
  });
});

describe("listBackupSources", () => {
  it("reads every exact source without collapsing collisions", async () => {
    const sources = [
      { backup_id: "same-id", source_ref: "local-source", canonical: true },
      { backup_id: "same-id", source_ref: "remote-source", canonical: false },
    ];
    respondWith(sources);

    expect(await listBackupSources()).toEqual(sources);

    expectRequest("/api/v1/backups/sources");
  });
});

describe("legacy local backup adoption", () => {
  it("lists only validated unowned archives", async () => {
    respondWith([{ filename: "nexus3d-backup-2025.tar.gz", file_count: 4 }]);

    await listUnownedLocalBackups();

    expectRequest("/api/v1/backups/unowned-local");
  });

  it("posts the exact candidate filename for explicit adoption", async () => {
    respondWith({ backup_id: "legacy-1" });

    await adoptLocalBackup("nexus3d-backup-2025.tar.gz");

    expectRequest("/api/v1/backups/adopt-local?filename=nexus3d-backup-2025.tar.gz", "POST");
  });
});

describe("listUnownedS3Backups", () => {
  it("lists validated remote candidates", async () => {
    respondWith([{ key: "nexus3d-backups/legacy.tar.gz", prefix: "nexus3d-backups/" }]);

    await listUnownedS3Backups();

    expectRequest("/api/v1/backups/unowned-s3");
  });
});

describe("adoptS3Backup", () => {
  it("serializes the exact remote locator with its archive digest", async () => {
    respondWith({ backup_id: "legacy-1", source_ref: "s3-ref" });

    await adoptS3Backup("nexus3d-backups/legacy one.tar.gz", "s3/ref", "a".repeat(64));

    expectRequest(
      "/api/v1/backups/adopt-s3?key=nexus3d-backups%2Flegacy+one.tar.gz&source_ref=s3%2Fref&expected_archive_sha256=" +
        "a".repeat(64),
      "POST",
    );
  });
});

describe("listUnownedRemoteBackups", () => {
  it("lists validated OpenDAL candidates", async () => {
    respondWith([{ connection_id: 7, key: "remote/backup.tar.gz" }]);

    await listUnownedRemoteBackups();

    expectRequest("/api/v1/backups/unowned-remote");
  });
});

describe("adoptRemoteBackup", () => {
  it("serializes the exact remote identity", async () => {
    respondWith({ backup_id: "remote" });

    await adoptRemoteBackup(7, "remote/backup one.tar.gz", "remote/ref", "b".repeat(64));

    expectRequest(
      "/api/v1/backups/adopt-remote?connection_id=7&key=remote%2Fbackup+one.tar.gz&source_ref=remote%2Fref&expected_archive_sha256=" +
        "b".repeat(64),
      "POST",
    );
  });
});

describe("restoreBackup", () => {
  it("restores one by id", async () => {
    respondWith({ backup_id: "b1", restored_files: 3, lost_credentials: [] });

    await restoreBackup("2026-01-01T00:00:00Z");

    // The id is a timestamp, so it has to survive URL encoding.
    expectRequest("/api/v1/backups/2026-01-01T00%3A00%3A00Z/restore", "POST");
  });

  it("forwards the exact source reference", async () => {
    respondWith({ backup_id: "b1", restored_files: 3, lost_credentials: [] });

    await restoreBackup("same-id", "s3/source");

    expectRequest("/api/v1/backups/same-id/restore?source_ref=s3%2Fsource", "POST");
  });
});

describe("deleteBackup", () => {
  it("deletes only the exact source reference", async () => {
    respondWith({ deleted: true });

    await deleteBackup("same-id", "legacy/source");

    expectRequest("/api/v1/backups/same-id?source_ref=legacy%2Fsource", "DELETE");
  });
});

describe("downloadBackup", () => {
  it("uses the filename the server named", async () => {
    fetchMock.mockResolvedValue(
      new Response("archive", {
        status: 200,
        headers: { "content-disposition": 'attachment; filename="printstash-b1.tar.gz"' },
      }),
    );
    stubDownload();
    const clicked = recordClicks();

    await downloadBackup("b1");

    expect(clicked).toEqual(["printstash-b1.tar.gz"]);
  });

  it("downloads the exact source reference", async () => {
    fetchMock.mockResolvedValue(new Response("archive", { status: 200 }));
    stubDownload();
    recordClicks();

    await downloadBackup("same-id", "s3/source");

    expectRequest("/api/v1/backups/same-id/download?source_ref=s3%2Fsource");
  });

  it("falls back to a sensible filename when the server names none", async () => {
    fetchMock.mockResolvedValue(new Response("archive", { status: 200 }));
    stubDownload();
    const clicked = recordClicks();

    await downloadBackup("b1");

    expect(clicked).toEqual(["printstash-backup-b1.tar.gz"]);
  });

  it("releases the object URL it created", async () => {
    fetchMock.mockResolvedValue(new Response("archive", { status: 200 }));
    const { revoked } = stubDownload();
    recordClicks();

    await downloadBackup("b1");

    // A leaked blob URL pins the whole archive in memory for the tab's life.
    expect(revoked).toEqual(["blob:x"]);
  });

  it("leaves no anchor behind in the document", async () => {
    fetchMock.mockResolvedValue(new Response("archive", { status: 200 }));
    stubDownload();
    recordClicks();

    await downloadBackup("b1");

    expect(document.querySelectorAll("a[download]")).toHaveLength(0);
  });
});

describe("listBackupRuns", () => {
  it("reads fresh execution history", async () => {
    respondWith([]);
    await expect(listBackupRuns()).resolves.toEqual([]);
    expectRequest("/api/v1/backups/runs");
    expect(lastCall().init).toMatchObject({ cache: "no-store" });
  });
  it("cancels native execution reads at the caller boundary", async () => {
    const controller = new AbortController();
    let signal: AbortSignal | null | undefined;
    fetchMock.mockImplementation(
      (_url, init) =>
        new Promise((_resolve, reject) => {
          signal = init?.signal;
          signal?.addEventListener("abort", () => reject(signal?.reason), { once: true });
        }),
    );
    const reading = listBackupRuns({ signal: controller.signal });
    controller.abort();
    await expect(reading).rejects.toMatchObject({ name: "AbortError" });
    expect(signal?.aborted).toBe(true);
    expect(lastCall().init).toMatchObject({ cache: "no-store" });
  });
});
describe("retryBackupDestination", () => {
  it("queues only the encoded failed destination", async () => {
    respondWith({ job_id: "retry-result", state: "queued", message: "queued" }, 202);
    await expect(retryBackupDestination("result / 1")).resolves.toMatchObject({
      job_id: "retry-result",
    });
    expectRequest("/api/v1/backups/runs/destinations/result%20%2F%201/retry", "POST");
    expect(lastCall().init.body).toBeUndefined();
  });
  it("preserves a refused exact retry without repeating the command", async () => {
    respondWith({ detail: "backup_retry_in_progress" }, 409);
    await expect(retryBackupDestination("busy")).rejects.toMatchObject({
      status: 409,
      code: "backup_retry_in_progress",
    });
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
  it("cancels pending retry HTTP at the caller boundary", async () => {
    const controller = new AbortController();
    let signal: AbortSignal | null | undefined;
    fetchMock.mockImplementation(
      (_url, init) =>
        new Promise((_resolve, reject) => {
          signal = init?.signal;
          signal?.addEventListener("abort", () => reject(signal?.reason), { once: true });
        }),
    );
    const retry = retryBackupDestination("pending", { signal: controller.signal });
    controller.abort();
    await expect(retry).rejects.toMatchObject({ name: "AbortError" });
    expect(signal?.aborted).toBe(true);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
});
