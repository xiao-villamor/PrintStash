/**
 * The upload coordinator owns browser resume state and provider-neutral plans.
 * A failure here can persist signed authority or restart already-received bytes.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  cancelArtifactUpload,
  rememberedArtifactUploads,
  resumeArtifactUpload,
  sha256Blob,
  uploadArtifact,
  type ArtifactUploadApi,
} from "@/lib/artifact-upload";
import { isArtifactUploadActive, pauseArtifactUpload } from "@/lib/upload-activity";
import { clearLogin, getUser, storeLogin } from "@/lib/auth-store";
import type { ArtifactUploadStatus } from "@/lib/api/artifact-uploads";
import { ApiError } from "@/lib/errors";
import { UploadServer, type UploadStep } from "@/test-support/upload-server";

const NOW = "2026-09-09T00:00:00Z";

function aSession(overrides: Partial<ArtifactUploadStatus> = {}): ArtifactUploadStatus {
  return {
    id: "session-1",
    purpose: "model",
    target_role: "new_model",
    target_id: null,
    filename: "part.stl",
    media_type: "model/stl",
    size_bytes: 8,
    state: "uploading",
    mode: "api_chunks",
    received_bytes: 0,
    verified_size: null,
    verified_sha256: null,
    job_id: null,
    retryable: false,
    error_code: null,
    created_at: NOW,
    updated_at: NOW,
    expires_at: NOW,
    parts: [],
    ...overrides,
  };
}

function anApi(): ArtifactUploadApi {
  return {
    abortArtifactUpload: vi.fn<ArtifactUploadApi["abortArtifactUpload"]>(),
    createArtifactUpload: vi.fn<ArtifactUploadApi["createArtifactUpload"]>(),
    finalizeArtifactUpload: vi.fn<ArtifactUploadApi["finalizeArtifactUpload"]>(),
    getArtifactUpload: vi.fn<ArtifactUploadApi["getArtifactUpload"]>(),
    getArtifactUploadPlan: vi.fn<ArtifactUploadApi["getArtifactUploadPlan"]>(),
    putArtifactUploadChunk: vi.fn<ArtifactUploadApi["putArtifactUploadChunk"]>(),
    recordArtifactUploadPart: vi.fn<ArtifactUploadApi["recordArtifactUploadPart"]>(),
    signArtifactUploadPart: vi.fn<ArtifactUploadApi["signArtifactUploadPart"]>(),
  };
}

const digest = async (blob: Blob) => (blob.size === 8 ? "a" : "b").repeat(64);

beforeEach(() => {
  localStorage.clear();
  vi.clearAllMocks();
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe("uploadArtifact", () => {
  it("persists only the opaque session id", async () => {
    const api = anApi();
    vi.mocked(api.createArtifactUpload).mockResolvedValue(aSession());
    vi.mocked(api.getArtifactUploadPlan).mockResolvedValue({
      session_id: "session-1",
      mode: "api_chunks",
      chunk_size: 4,
      max_parallel: 2,
      upload_path: "/opaque/chunks/{index}",
      uploaded_parts: [],
      expires_at: NOW,
    });
    vi.mocked(api.putArtifactUploadChunk).mockResolvedValue(aSession());
    vi.mocked(api.finalizeArtifactUpload).mockResolvedValue(
      aSession({ state: "ingesting", job_id: "job-1" }),
    );
    const phases: string[] = [];
    const sessions: string[] = [];
    const controller = new AbortController();

    await uploadArtifact(
      new File(["12345678"], "part.stl", { type: "model/stl" }),
      { purpose: "model", target_role: "new_model" },
      {
        api,
        digest,
        signal: controller.signal,
        onSession: (id) => sessions.push(id),
        onProgress: ({ phase }) => phases.push(phase),
      },
    );

    expect(api.createArtifactUpload).toHaveBeenCalledWith(
      {
        purpose: "model",
        target_role: "new_model",
        filename: "part.stl",
        media_type: "model/stl",
        size_bytes: 8,
        sha256: "a".repeat(64),
      },
      expect.any(AbortSignal),
    );
    expect(rememberedArtifactUploads()).toEqual(["session-1"]);
    expect(localStorage.getItem("printstash.artifact-upload-session-ids")).toBe("session-1");
    expect(sessions).toEqual(["session-1"]);
    expect(phases).toEqual(["hashing", "transferring", "transferring", "verifying", "ingesting"]);
  });

  it("resumes from a fresh plan without repeating received parts", async () => {
    const api = anApi();
    vi.mocked(api.getArtifactUpload).mockResolvedValue(aSession());
    vi.mocked(api.getArtifactUploadPlan).mockResolvedValue({
      session_id: "session-1",
      mode: "api_chunks",
      chunk_size: 4,
      max_parallel: 2,
      upload_path: "/opaque/chunks/{index}",
      uploaded_parts: [{ index: 0, offset: 0, size_bytes: 4, sha256: "b".repeat(64) }],
      expires_at: NOW,
    });
    vi.mocked(api.putArtifactUploadChunk).mockResolvedValue(aSession());
    vi.mocked(api.finalizeArtifactUpload).mockResolvedValue(aSession({ state: "completed" }));

    await resumeArtifactUpload("session-1", new File(["12345678"], "part.stl"), {
      api,
      digest,
    });

    expect(api.getArtifactUploadPlan).toHaveBeenCalledWith("session-1", expect.any(AbortSignal));
    expect(api.putArtifactUploadChunk).toHaveBeenCalledOnce();
    expect(api.putArtifactUploadChunk).toHaveBeenCalledWith(
      "session-1",
      1,
      4,
      expect.any(Blob),
      "b".repeat(64),
      expect.any(AbortSignal),
    );
    expect(rememberedArtifactUploads()).toEqual([]);
  });

  it("forgets resume state after cancelling on the server", async () => {
    const api = anApi();
    localStorage.setItem("printstash.artifact-upload-session-ids", "session-1");
    vi.mocked(api.abortArtifactUpload).mockResolvedValue(aSession({ state: "aborted" }));

    const result = await cancelArtifactUpload("session-1", { api });

    expect(result.state).toBe("aborted");
    expect(rememberedArtifactUploads()).toEqual([]);
  });

  it("sends native part bytes only to the short-lived signed URL", async () => {
    const api = anApi();
    vi.mocked(api.createArtifactUpload).mockResolvedValue(aSession({ mode: "native_parts" }));
    vi.mocked(api.getArtifactUploadPlan).mockResolvedValue({
      session_id: "session-1",
      mode: "native_parts",
      chunk_size: 8,
      max_parallel: 1,
      upload_path: "/opaque/parts/{part_number}",
      uploaded_parts: [],
      expires_at: NOW,
    });
    vi.mocked(api.signArtifactUploadPart).mockResolvedValue({
      url: "https://objects.example.test/private-part?signature=temporary",
      method: "PUT",
      headers: { "x-checksum": "required" },
      expires_at: NOW,
    });
    vi.mocked(api.recordArtifactUploadPart).mockResolvedValue({
      session: aSession({ mode: "native_parts", received_bytes: 8 }),
      part: { index: 0, offset: 0, size_bytes: 8, sha256: "a".repeat(64) },
    });
    vi.mocked(api.finalizeArtifactUpload).mockResolvedValue(
      aSession({ mode: "native_parts", state: "ingesting", job_id: "job-1" }),
    );
    const directFetch = vi
      .fn<typeof fetch>()
      .mockResolvedValue(new Response(null, { status: 200, headers: { etag: '"part-1"' } }));
    vi.stubGlobal("fetch", directFetch);

    await uploadArtifact(
      new File(["12345678"], "part.stl", { type: "model/stl" }),
      { purpose: "model", target_role: "new_model" },
      { api, digest },
    );

    expect(directFetch).toHaveBeenCalledOnce();
    expect(directFetch.mock.calls[0][0]).toContain("objects.example.test/private-part");
    expect(api.putArtifactUploadChunk).not.toHaveBeenCalled();
    expect(api.recordArtifactUploadPart).toHaveBeenCalledWith(
      "session-1",
      1,
      {
        size_bytes: 8,
        checksum_sha256: "a".repeat(64),
        etag: '"part-1"',
      },
      expect.any(AbortSignal),
    );
    expect(localStorage.getItem("printstash.artifact-upload-session-ids")).toBe("session-1");
  });

  it.each([
    {
      label: "is rejected",
      response: () => new Response(null, { status: 403 }),
      error: "artifact_upload_part_failed",
    },
    {
      label: "has no receipt",
      response: () => new Response(null, { status: 200 }),
      error: "artifact_upload_receipt_missing",
    },
  ])("preserves the upload session after a signed part $label", async ({ response, error }) => {
    const api = anApi();
    vi.mocked(api.getArtifactUpload).mockResolvedValue(aSession({ mode: "native_parts" }));
    vi.mocked(api.getArtifactUploadPlan).mockResolvedValue({
      session_id: "session-1",
      mode: "native_parts",
      chunk_size: 8,
      max_parallel: 1,
      upload_path: "/opaque/parts/{part_number}",
      uploaded_parts: [],
      expires_at: NOW,
    });
    vi.mocked(api.signArtifactUploadPart).mockResolvedValue({
      url: "https://objects.example.test/private-part?signature=temporary",
      method: "PUT",
      headers: {},
      expires_at: NOW,
    });
    vi.stubGlobal(
      "fetch",
      vi.fn<typeof fetch>().mockImplementation(async () => response()),
    );

    await expect(
      resumeArtifactUpload("session-1", new File(["12345678"], "part.stl"), { api, digest }),
    ).rejects.toThrow(error);

    expect(rememberedArtifactUploads()).toEqual(["session-1"]);
    expect(isArtifactUploadActive("session-1")).toBe(false);
    expect(api.recordArtifactUploadPart).not.toHaveBeenCalled();
    expect(api.finalizeArtifactUpload).not.toHaveBeenCalled();
  });

  it.each([
    { label: "filename", file: () => new File(["12345678"], "different.stl") },
    { label: "byte length", file: () => new File(["1234"], "part.stl") },
  ])("rejects a resumed file with a different $label", async ({ file }) => {
    const api = anApi();
    vi.mocked(api.getArtifactUpload).mockResolvedValue(aSession());

    await expect(resumeArtifactUpload("session-1", file(), { api, digest })).rejects.toThrow(
      "artifact_upload_file_mismatch",
    );

    expect(api.getArtifactUploadPlan).not.toHaveBeenCalled();
    expect(rememberedArtifactUploads()).toEqual([]);
  });

  it("pauses an active transfer without aborting its durable server session", async () => {
    const api = anApi();
    vi.mocked(api.createArtifactUpload).mockResolvedValue(aSession());
    vi.mocked(api.getArtifactUploadPlan).mockResolvedValue({
      session_id: "session-1",
      mode: "api_chunks",
      chunk_size: 8,
      max_parallel: 1,
      upload_path: "/opaque/chunks/{index}",
      uploaded_parts: [],
      expires_at: NOW,
    });
    vi.mocked(api.putArtifactUploadChunk).mockImplementation(
      (_id, _index, _offset, _bytes, _checksum, signal) =>
        new Promise((_resolve, reject) => {
          signal?.addEventListener("abort", () =>
            reject(signal.reason ?? new DOMException("Upload paused", "AbortError")),
          );
        }),
    );
    let sessionId: string | undefined;
    const transfer = uploadArtifact(
      new File(["12345678"], "part.stl", { type: "model/stl" }),
      { purpose: "model", target_role: "new_model" },
      { api, digest, onSession: (id) => (sessionId = id) },
    );
    await vi.waitFor(() => expect(sessionId).toBe("session-1"));

    expect(pauseArtifactUpload("session-1")).toBe(true);

    await expect(transfer).rejects.toMatchObject({ name: "AbortError" });
    expect(api.abortArtifactUpload).not.toHaveBeenCalled();
    expect(rememberedArtifactUploads()).toEqual(["session-1"]);
  });
});

describe("sha256Blob", () => {
  // SHA-256("abc"), FIPS 180-2 appendix B.1.
  const ABC = "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad";

  // What a plain-HTTP LAN origin sees: `crypto` exists, `crypto.subtle` does not.
  const withoutSubtleCrypto = () =>
    vi.stubGlobal("crypto", { getRandomValues: crypto.getRandomValues.bind(crypto) });

  it("hashes with SubtleCrypto when the page is a secure context", async () => {
    await expect(sha256Blob(new Blob(["abc"]))).resolves.toBe(ABC);
  });

  it("hashes without SubtleCrypto on a plain-HTTP LAN origin", async () => {
    withoutSubtleCrypto();
    expect(globalThis.crypto.subtle).toBeUndefined();

    await expect(sha256Blob(new Blob(["abc"]))).resolves.toBe(ABC);
  });

  it("streams a Blob larger than one fallback chunk to the same digest", async () => {
    const bytes = new Uint8Array(8 * 1024 * 1024 + 3).map((_, index) => index % 251);
    const blob = new Blob([bytes]);
    const native = await sha256Blob(blob);
    withoutSubtleCrypto();

    await expect(sha256Blob(blob)).resolves.toBe(native);
  });
});

/** Authentication bounds the entire upload workflow, including local hashing and signed bytes. */
describe("upload session isolation", () => {
  it("stops an upload retired during hashing", async () => {
    const api = anApi();
    const hash = Promise.withResolvers<string>();
    const pending = uploadArtifact(
      new File(["12345678"], "part.stl"),
      { purpose: "model", target_role: "new_model" },
      { api, digest: () => hash.promise },
    );
    const outcome = pending.catch((error: Error) => error);
    clearLogin();
    hash.resolve("a".repeat(64));
    expect(await outcome).toMatchObject({ name: "AbortError" });
    expect(api.createArtifactUpload).not.toHaveBeenCalled();
    expect(rememberedArtifactUploads()).toEqual([]);
  });

  it("never records a signed-part receipt after session retirement", async () => {
    const api = anApi();
    vi.mocked(api.getArtifactUpload).mockResolvedValue(aSession({ mode: "native_parts" }));
    vi.mocked(api.getArtifactUploadPlan).mockResolvedValue({
      session_id: "session-1",
      mode: "native_parts",
      chunk_size: 8,
      max_parallel: 1,
      upload_path: "/opaque/parts/{part_number}",
      uploaded_parts: [],
      expires_at: NOW,
    });
    vi.mocked(api.signArtifactUploadPart).mockResolvedValue({
      url: "https://objects.example.test/private-part?signature=temporary",
      method: "PUT",
      headers: { "x-checksum": "required" },
      expires_at: NOW,
    });
    const headers = Promise.withResolvers<Response>();
    const fetcher = vi.fn<typeof fetch>().mockReturnValueOnce(headers.promise);
    vi.stubGlobal("fetch", fetcher);
    const pending = resumeArtifactUpload("session-1", new File(["12345678"], "part.stl"), {
      api,
      digest,
    });
    const outcome = pending.catch((error: Error) => error);
    await vi.waitFor(() => expect(fetcher).toHaveBeenCalledOnce());
    clearLogin();
    expect(fetcher.mock.calls[0][1]?.signal?.aborted).toBe(true);
    headers.resolve(new Response(null, { headers: { etag: '"part-1"' } }));
    expect(await outcome).toMatchObject({ name: "AbortError" });
    expect(api.recordArtifactUploadPart).not.toHaveBeenCalled();
    expect(api.finalizeArtifactUpload).not.toHaveBeenCalled();
  });
});

/** Expiring the cookie session must not erase the server's genuine upload rejection. */
describe("upload unauthorized failure", () => {
  it("preserves a genuine unauthorized upload error", async () => {
    storeLogin("", { id: 7, username: "maker", email: null, is_superuser: false });
    vi.stubGlobal(
      "fetch",
      vi
        .fn<typeof fetch>()
        .mockResolvedValue(new Response('{"detail":"invalid_or_expired_token"}', { status: 401 })),
    );
    await expect(
      uploadArtifact(
        new File(["12345678"], "part.stl"),
        { purpose: "model", target_role: "new_model" },
        { digest },
      ),
    ).rejects.toMatchObject({ status: 401, code: "invalid_or_expired_token" });
    expect(getUser()).toBeNull();
  });
});

/** A retired upload failure remains cancellation, never a new account's expiry. */
describe("retired upload unauthorized failure", () => {
  it("ignores a retired upload's unauthorized response", async () => {
    storeLogin("", { id: 7, username: "maker", email: null, is_superuser: false });
    const headers = Promise.withResolvers<Response>();
    const fetcher = vi.fn<typeof fetch>().mockReturnValueOnce(headers.promise);
    vi.stubGlobal("fetch", fetcher);
    const pending = uploadArtifact(
      new File(["12345678"], "part.stl"),
      { purpose: "model", target_role: "new_model" },
      { digest },
    );
    const outcome = pending.catch((error: Error) => error);
    await vi.waitFor(() => expect(fetcher).toHaveBeenCalledOnce());
    storeLogin("", { id: 9, username: "new-owner", email: null, is_superuser: false });
    headers.resolve(new Response('{"detail":"invalid_or_expired_token"}', { status: 401 }));
    expect(await outcome).toMatchObject({ name: "AbortError" });
    expect(getUser()?.id).toBe(9);
  });
});

/** Callback delivery belongs inside the transfer's cleanup boundary. */
describe("upload session callback lifetime", () => {
  it.each(["upload", "resume"] as const)(
    "releases the %s transfer when its session callback retires authentication",
    async (mode) => {
      const id = `retired-callback-${mode}`;
      const api = anApi();
      vi.mocked(api.createArtifactUpload).mockResolvedValue(aSession({ id }));
      vi.mocked(api.getArtifactUpload).mockResolvedValue(aSession({ id }));
      const file = new File(["12345678"], "part.stl");
      const options = { api, digest, onSession: () => clearLogin() };
      try {
        const pending =
          mode === "upload"
            ? uploadArtifact(file, { purpose: "model", target_role: "new_model" }, options)
            : resumeArtifactUpload(id, file, options);
        await expect(pending).rejects.toMatchObject({ name: "AbortError" });
        expect(isArtifactUploadActive(id)).toBe(false);
        expect(api.getArtifactUploadPlan).not.toHaveBeenCalled();
      } finally {
        pauseArtifactUpload(id);
      }
    },
  );

  it.each(["upload", "resume"] as const)(
    "releases the %s transfer when its session callback fails",
    async (mode) => {
      const id = `failed-callback-${mode}`;
      const api = anApi();
      vi.mocked(api.createArtifactUpload).mockResolvedValue(aSession({ id }));
      vi.mocked(api.getArtifactUpload).mockResolvedValue(aSession({ id }));
      const failure = new Error("callback failed");
      const file = new File(["12345678"], "part.stl");
      const options = {
        api,
        digest,
        onSession: () => {
          throw failure;
        },
      };
      try {
        const pending =
          mode === "upload"
            ? uploadArtifact(file, { purpose: "model", target_role: "new_model" }, options)
            : resumeArtifactUpload(id, file, options);
        await expect(pending).rejects.toBe(failure);
        expect(isArtifactUploadActive(id)).toBe(false);
        expect(api.getArtifactUploadPlan).not.toHaveBeenCalled();
      } finally {
        pauseArtifactUpload(id);
      }
    },
  );

  it.each(["upload", "resume"] as const)(
    "allows the %s session callback to pause its transfer",
    async (mode) => {
      const id = `paused-callback-${mode}`;
      const api = anApi();
      vi.mocked(api.createArtifactUpload).mockResolvedValue(aSession({ id }));
      vi.mocked(api.getArtifactUpload).mockResolvedValue(aSession({ id }));
      const file = new File(["12345678"], "part.stl");
      const options = {
        api,
        digest,
        onSession: (id: string) => {
          expect(pauseArtifactUpload(id)).toBe(true);
        },
      };
      const pending =
        mode === "upload"
          ? uploadArtifact(file, { purpose: "model", target_role: "new_model" }, options)
          : resumeArtifactUpload(id, file, options);
      await expect(pending).rejects.toMatchObject({ name: "AbortError" });
      expect(isArtifactUploadActive(id)).toBe(false);
      expect(api.getArtifactUploadPlan).not.toHaveBeenCalled();
    },
  );
});

describe("upload admission", () => {
  const file = () => new File(["12345678"], "part.stl", { type: "model/stl" });
  const request = { purpose: "model", target_role: "new_model" } as const;

  function admittingApi(): ArtifactUploadApi {
    const api = anApi();
    vi.mocked(api.createArtifactUpload).mockResolvedValue(aSession());
    vi.mocked(api.getArtifactUploadPlan).mockResolvedValue({
      session_id: "session-1",
      mode: "api_chunks",
      chunk_size: 8,
      max_parallel: 2,
      upload_path: "/opaque/chunks/{index}",
      uploaded_parts: [],
      expires_at: NOW,
    });
    vi.mocked(api.putArtifactUploadChunk).mockResolvedValue(aSession());
    vi.mocked(api.finalizeArtifactUpload).mockResolvedValue(
      aSession({ state: "ingesting", job_id: "job-1" }),
    );
    return api;
  }

  it("waits out a rate-limited session request", async () => {
    const api = admittingApi();
    vi.mocked(api.createArtifactUpload)
      .mockRejectedValueOnce(new ApiError(429, "rate_limited", "rate_limited"))
      .mockResolvedValueOnce(aSession());
    const pauses: number[] = [];

    const result = await uploadArtifact(file(), request, {
      api,
      digest,
      pause: async (milliseconds) => void pauses.push(milliseconds),
    });

    expect(result.job_id).toBe("job-1");
    expect(pauses).toEqual([500]);
  });

  it("respects the busy admission delay before retrying", async () => {
    vi.useFakeTimers();
    const api = admittingApi();
    vi.mocked(api.createArtifactUpload)
      .mockRejectedValueOnce(new ApiError(429, "rate_limited", "rate_limited"))
      .mockResolvedValueOnce(aSession());

    const pending = uploadArtifact(file(), request, { api, digest });
    await vi.advanceTimersByTimeAsync(499);
    expect(api.createArtifactUpload).toHaveBeenCalledOnce();
    await vi.advanceTimersByTimeAsync(1);

    await expect(pending).resolves.toMatchObject({ state: "ingesting", job_id: "job-1" });
    expect(api.createArtifactUpload).toHaveBeenCalledTimes(2);
  });

  it("waits for staging room without opening a second session", async () => {
    const api = admittingApi();
    vi.mocked(api.finalizeArtifactUpload)
      .mockReset()
      .mockRejectedValueOnce(new ApiError(507, "staging_capacity_exceeded", "full"))
      .mockRejectedValueOnce(new ApiError(507, "staging_capacity_exceeded", "full"))
      .mockResolvedValueOnce(aSession({ state: "ingesting", job_id: "job-1" }));
    const pauses: number[] = [];

    const result = await uploadArtifact(file(), request, {
      api,
      digest,
      pause: async (milliseconds) => void pauses.push(milliseconds),
    });

    expect(result.job_id).toBe("job-1");
    expect(pauses).toEqual([500, 1_000]);
    expect(api.createArtifactUpload).toHaveBeenCalledOnce();
    expect(api.putArtifactUploadChunk).toHaveBeenCalledOnce();
  });

  it("reports any other refusal without waiting", async () => {
    const api = admittingApi();
    vi.mocked(api.createArtifactUpload)
      .mockReset()
      .mockRejectedValue(new ApiError(400, "unsupported_file_type", "no"));
    const pauses: number[] = [];

    await expect(
      uploadArtifact(file(), request, {
        api,
        digest,
        pause: async (milliseconds) => void pauses.push(milliseconds),
      }),
    ).rejects.toThrow("unsupported_file_type");
    expect(pauses).toEqual([]);
  });

  it("stops waiting once the server has stayed full for ten minutes", async () => {
    const api = admittingApi();
    vi.mocked(api.createArtifactUpload)
      .mockReset()
      .mockRejectedValue(new ApiError(507, "staging_capacity_exceeded", "full"));
    let waited = 0;

    await expect(
      uploadArtifact(file(), request, {
        api,
        digest,
        pause: async (milliseconds) => void (waited += milliseconds),
      }),
    ).rejects.toThrow("staging_capacity_exceeded");
    expect(waited).toBeGreaterThanOrEqual(10 * 60_000);
    expect(waited).toBeLessThan(10 * 60_000 + 4_000);
  });

  it("stops waiting when the upload is paused", async () => {
    const api = admittingApi();
    vi.mocked(api.createArtifactUpload)
      .mockReset()
      .mockRejectedValue(new ApiError(429, "rate_limited", "rate_limited"));
    const controller = new AbortController();

    await expect(
      uploadArtifact(file(), request, {
        api,
        digest,
        signal: controller.signal,
        pause: async () => controller.abort(new DOMException("Upload paused", "AbortError")),
      }),
    ).rejects.toThrow("Upload paused");
    expect(api.createArtifactUpload).toHaveBeenCalledOnce();
  });
});

describe("upload across a lost connection", () => {
  const request = { purpose: "model", target_role: "new_model" } as const;
  const file = (content = "0123456789ab") => new File([content], "part.stl", { type: "model/stl" });

  function connect(server: UploadServer) {
    vi.stubGlobal("fetch", server.fetch);
    const waits: number[] = [];
    const phases: string[] = [];
    const options = {
      digest,
      pause: async (milliseconds: number) => void waits.push(milliseconds),
      onProgress: ({ phase }: { phase: string }) => void phases.push(phase),
    };
    return { waits, phases, options };
  }

  it("sends the same requests as before while the connection holds", async () => {
    const server = new UploadServer();
    const { options, waits } = connect(server);

    await uploadArtifact(file(), request, options);

    expect(server.steps).toEqual(["create", "plan", "chunk", "chunk", "chunk", "finalize"]);
    expect(server.sentBytes).toBe(12);
    expect(waits).toEqual([]);
  });

  it.each<{ step: UploadStep; lost: "request" | "answer"; at: number; resent: number }>([
    { step: "create", lost: "request", at: 1, resent: 0 },
    { step: "create", lost: "answer", at: 1, resent: 0 },
    { step: "plan", lost: "request", at: 1, resent: 0 },
    { step: "chunk", lost: "request", at: 3, resent: 4 },
    { step: "chunk", lost: "answer", at: 2, resent: 0 },
    { step: "finalize", lost: "request", at: 1, resent: 0 },
    { step: "finalize", lost: "answer", at: 1, resent: 0 },
  ])(
    "creates one Model when the $step $lost is lost, resending $resent bytes",
    async ({ step, lost, at, resent }) => {
      const server = new UploadServer().lose(step, lost, { at, refusals: 3 });
      const { options, phases, waits } = connect(server);

      const result = await uploadArtifact(file(), request, options);

      expect(result.job_id).toBe("job-upload-1");
      expect(server.models).toEqual(["part.stl"]);
      expect(server.sessions.size).toBe(1);
      expect(server.sentBytes).toBe(12 + resent);
      expect(waits).toEqual([1_000, 2_000, 4_000, 8_000]);
      expect(phases.filter((phase) => phase === "waiting")).toHaveLength(1);
      expect(phases.at(-1)).toBe("ingesting");
    },
  );

  it("resumes between parts from the bytes the server already has", async () => {
    const server = new UploadServer().lose("chunk", "request", { at: 2 });
    const { options } = connect(server);
    const progress: [string, number][] = [];

    await uploadArtifact(file(), request, {
      ...options,
      onProgress: ({ phase, transferredBytes }) => void progress.push([phase, transferredBytes]),
    });

    expect(progress).toEqual([
      ["hashing", 0],
      ["transferring", 4],
      ["waiting", 4],
      ["transferring", 4],
      ["transferring", 8],
      ["transferring", 12],
      ["verifying", 12],
      ["ingesting", 12],
    ]);
  });

  it("waits while a proxy answers for a server that is restarting", async () => {
    const server = new UploadServer().answerOnce("plan", 502, "<html>Bad Gateway</html>");
    const { options, waits } = connect(server);

    await expect(uploadArtifact(file(), request, options)).resolves.toMatchObject({
      job_id: "job-upload-1",
    });
    expect(waits).toEqual([1_000]);
  });

  it.each([
    { status: 403, detail: "collection_forbidden" },
    { status: 409, detail: "artifact_upload_chunk_conflict" },
    { status: 413, detail: "upload_too_large" },
    { status: 503, detail: "restore_in_progress" },
  ])("reports a $status refusal at once", async ({ status, detail }) => {
    const server = new UploadServer().answerOnce("chunk", status, JSON.stringify({ detail }));
    const { options, waits } = connect(server);

    await expect(uploadArtifact(file(), request, options)).rejects.toMatchObject({
      status,
      code: detail,
    });
    expect(waits).toEqual([]);
    expect(server.count("chunk")).toBe(1);
  });

  it("ends with the expiry once the outage outlives the session", async () => {
    vi.useFakeTimers();
    const server = new UploadServer(4, 60_000).lose("chunk", "request", { refusals: 1_000 });
    const { options, waits } = connect(server);

    await expect(
      uploadArtifact(file(), request, {
        ...options,
        pause: async (milliseconds) => {
          waits.push(milliseconds);
          vi.advanceTimersByTime(milliseconds);
        },
      }),
    ).rejects.toMatchObject({ status: 410, code: "artifact_upload_expired" });

    expect(waits).toEqual([1_000, 2_000, 4_000, 8_000, 15_000, 30_000]);
  });

  it("ends with the expiry the server reports after the outage", async () => {
    vi.useFakeTimers();
    const server = new UploadServer(4, 60_000).lose("chunk", "request");
    const { options } = connect(server);

    await expect(
      uploadArtifact(file(), request, {
        ...options,
        pause: async () => void vi.advanceTimersByTime(60_000),
      }),
    ).rejects.toMatchObject({ status: 410, code: "artifact_upload_expired" });
    expect(server.count("plan")).toBe(2);
  });

  it("gives up on a part that is lost every time while the server answers", async () => {
    const server = new UploadServer();
    for (let at = 1; at <= 7; at += 1) server.lose("chunk", "request", { at });
    const { options } = connect(server);

    await expect(uploadArtifact(file(), request, options)).rejects.toThrow("Failed to fetch");
    expect(server.count("chunk")).toBe(7);
  });

  it("stops waiting when the user signs out", async () => {
    const server = new UploadServer().lose("chunk", "request", { refusals: 1_000 });
    vi.stubGlobal("fetch", server.fetch);
    const waiting = Promise.withResolvers<void>();
    const pending = uploadArtifact(file(), request, {
      digest,
      onProgress: ({ phase }) => phase === "waiting" && waiting.resolve(),
    });
    const outcome = pending.catch((error: Error) => error);
    await waiting.promise;
    const sent = server.steps.length;

    clearLogin();

    expect(await outcome).toMatchObject({ name: "AbortError" });
    window.dispatchEvent(new Event("online"));
    expect(server.steps).toHaveLength(sent);
  });

  it("continues as soon as the browser is online again", async () => {
    const server = new UploadServer().lose("chunk", "request");
    vi.stubGlobal("fetch", server.fetch);

    const result = await uploadArtifact(file(), request, {
      digest,
      pause: () => new Promise(() => {}),
      onProgress: ({ phase }) => {
        if (phase === "waiting") setTimeout(() => window.dispatchEvent(new Event("online")));
      },
    });

    expect(result.job_id).toBe("job-upload-1");
  });

  it("shares one Model between two tabs that upload the same file", async () => {
    const server = new UploadServer().lose("chunk", "request", { at: 2, refusals: 2 });
    const { options } = connect(server);

    const [first, second] = await Promise.all([
      uploadArtifact(file(), request, options),
      uploadArtifact(file(), request, options),
    ]);

    expect(first.job_id).toBe(second.job_id);
    expect(server.models).toEqual(["part.stl"]);
  });

  it("adopts the import another tab started after losing a part to it", async () => {
    const api = anApi();
    vi.mocked(api.createArtifactUpload).mockResolvedValue(aSession());
    vi.mocked(api.getArtifactUploadPlan).mockResolvedValue({
      session_id: "session-1",
      mode: "api_chunks",
      chunk_size: 8,
      max_parallel: 1,
      upload_path: "",
      uploaded_parts: [],
      expires_at: NOW,
    });
    vi.mocked(api.putArtifactUploadChunk).mockRejectedValue(
      new ApiError(409, "artifact_upload_state_conflict", "conflict"),
    );
    vi.mocked(api.getArtifactUpload)
      .mockResolvedValueOnce(aSession({ state: "verifying" }))
      .mockResolvedValueOnce(aSession({ state: "ingesting", job_id: "job-1" }));

    const result = await uploadArtifact(file("12345678"), request, {
      api,
      digest,
      pause: async () => {},
    });

    expect(result.job_id).toBe("job-1");
    expect(api.finalizeArtifactUpload).not.toHaveBeenCalled();
  });

  it("reports an upload another tab cancelled", async () => {
    const server = new UploadServer().lose("chunk", "request", { at: 2 });
    const { options } = connect(server);

    await expect(
      uploadArtifact(file(), request, {
        ...options,
        pause: async () => {
          const session = server.sessions.get("upload-1");
          if (session) session.state = "aborted";
        },
      }),
    ).rejects.toMatchObject({ code: "artifact_upload_state_conflict" });
    expect(server.models).toEqual([]);
  });
});

describe("cancelling without a connection", () => {
  it("discards the server's copy once the connection returns", async () => {
    const server = new UploadServer().lose("chunk", "request", { at: 2, refusals: 4 });
    vi.stubGlobal("fetch", server.fetch);
    const waiting = Promise.withResolvers<void>();
    const outcome = uploadArtifact(
      new File(["0123456789ab"], "part.stl"),
      { purpose: "model", target_role: "new_model" },
      { digest, onProgress: ({ phase }) => phase === "waiting" && waiting.resolve() },
    ).catch((error: Error) => error);
    await waiting.promise;
    let told = 0;

    const cancelled = await cancelArtifactUpload("upload-1", {
      pause: async () => {},
      onWaiting: () => void (told += 1),
    });

    expect(await outcome).toMatchObject({ name: "AbortError" });
    expect(cancelled.state).toBe("aborted");
    expect(told).toBeGreaterThan(0);
    expect(server.models).toEqual([]);
    expect(rememberedArtifactUploads()).toEqual([]);
  });

  it("returns the import that already started", async () => {
    const server = new UploadServer();
    vi.stubGlobal("fetch", server.fetch);
    await uploadArtifact(
      new File(["0123"], "part.stl"),
      { purpose: "model", target_role: "new_model" },
      { digest },
    );

    await expect(cancelArtifactUpload("upload-1")).resolves.toMatchObject({
      state: "ingesting",
      job_id: "job-upload-1",
    });
  });
});
