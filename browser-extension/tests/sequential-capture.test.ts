/** Recovery retains verified source files and rejects mismatched upload receipts. */
import { afterEach, describe, expect, it, vi } from "vitest";
import { CaptureFailure } from "../capture-failure.ts";
import { TRANSFER_STALL_MS, captureSequentialFiles } from "../sequential-capture.ts";
import type { CaptureSourceDraft } from "../capture-adapter.ts";
import type { TransferUpdate } from "../transfer-progress.ts";
import { UploadRequest } from "./support/upload-request.ts";

const source: CaptureSourceDraft = {
  provider: "makerworld",
  canonical_url: "https://makerworld.com/en/models/1234-widget",
  source_item_id: "1234",
  source_revision: null,
  adapter_version: "test-v1",
  tags: [],
  fields: {},
};

describe("captureSequentialFiles", () => {
  it("retains confirmed files after interruption and resolves only missing downloads on recovery", async () => {
    const saved: Record<string, unknown> = {};
    const downloaded: string[] = [];
    const events: string[] = [];
    let requestKey: string | null = null;
    let uploadedA = false;
    let interruptB = true;
    const storage = {
      get: async () => ({ ...saved }),
      set: async (values: Record<string, unknown>) => {
        Object.assign(saved, values);
      },
      remove: async (keys: string | string[]) => {
        for (const key of [keys].flat()) delete saved[key];
      },
    };
    const fetchImpl: typeof fetch = async (input, init) => {
      const url = String(input);
      if (url.endsWith("/capture-capabilities"))
        return Response.json({ resumable_slots: true, owner_user_id: 7 });
      if (url.endsWith("/capture-sessions")) {
        const body = JSON.parse(String(init?.body));
        if (requestKey !== null) expect(body.request_key).toBe(requestKey);
        requestKey = body.request_key;
        return Response.json({
          item: { id: 9, state: "captured" },
          recoverable: true,
          slots: uploadedA ? [{ source_file_id: "a", state: "uploaded", size_bytes: 1 }] : [],
        });
      }
      if (url.endsWith("/capture-files")) {
        const d = JSON.parse(String(init?.body));
        return Response.json({ ...d, source_file_id: d.id });
      }
      if (url.endsWith("/capture-upload-slots/a")) {
        events.push("upload-a");
        uploadedA = true;
        return Response.json({});
      }
      if (url.endsWith("/capture-upload-slots/b")) {
        events.push("upload-b");
        if (interruptB) return new Response(null, { status: 503 });
        return Response.json({});
      }
      if (url.endsWith("/capture-upload-finalize"))
        return Response.json({ id: 9, state: "review" });
      throw new Error(`Unexpected request ${url}`);
    };
    const options = {
      vault: "https://vault.test",
      authorization: "test-credential",
      source,
      storage,
      fetchImpl,
      retryDelaysMs: [],
      candidates: ["a", "b"].map((id) => ({ id, filename: `${id}.stl`, fileType: "stl" as const })),
      download: async (candidate: { id: string; filename: string }) => {
        downloaded.push(candidate.id);
        events.push(`download-${candidate.id}`);
        return {
          id: candidate.id,
          filename: candidate.filename,
          mediaType: "model/stl",
          file: new Blob([candidate.id]),
        };
      },
      progress: () => {},
    };
    await expect(captureSequentialFiles(options)).rejects.toThrow("Transfer interrupted");
    expect(events).toEqual(["download-a", "upload-a", "download-b", "upload-b"]);
    expect(Object.values(saved)).toEqual([requestKey]);
    expect(JSON.stringify(saved)).not.toContain("test-credential");
    interruptB = false;
    expect(await captureSequentialFiles(options)).toEqual({ id: 9, state: "captured" });
    expect(downloaded).toEqual(["a", "b", "b"]);
    expect(saved).toEqual({});
  });

  it("recovers a lost finalization response without downloading the file again", async () => {
    const saved: Record<string, unknown> = {};
    let finalized = false;
    let downloads = 0;
    const options = {
      vault: "https://vault.test",
      authorization: "device-test",
      source,
      candidates: [{ id: "one", filename: "one.stl", fileType: "stl" as const }],
      storage: {
        get: async () => ({ ...saved }),
        set: async (v: Record<string, unknown>) => {
          Object.assign(saved, v);
        },
        remove: async (v: string | string[]) => {
          for (const k of [v].flat()) delete saved[k];
        },
      },
      progress: () => {},
      download: async () => {
        downloads++;
        return {
          id: "one",
          filename: "one.stl",
          mediaType: "model/stl",
          file: new Blob(["solid test"]),
        };
      },
      fetchImpl: (async (url, init) => {
        const path = new URL(String(url)).pathname;
        if (path.endsWith("capture-capabilities"))
          return Response.json({ resumable_slots: true, owner_user_id: 7 });
        if (path.endsWith("capture-sessions"))
          return Response.json({
            item: { id: 42, state: finalized ? "review" : "captured" },
            recoverable: !finalized,
            slots: [],
          });
        if (path.endsWith("capture-files")) {
          const declaration = JSON.parse(String(init?.body));
          return Response.json({ ...declaration, source_file_id: declaration.id });
        }
        if (path.endsWith("capture-upload-slots/one")) return Response.json({ state: "uploaded" });
        if (path.endsWith("capture-upload-finalize")) {
          finalized = true;
          throw new TypeError("Network interrupted");
        }
        throw new Error("Unexpected request");
      }) as typeof fetch,
    };
    await expect(captureSequentialFiles(options)).rejects.toThrow("Network interrupted");
    expect(Object.keys(saved)).toHaveLength(1);
    expect(await captureSequentialFiles(options)).toEqual({ id: 42, state: "review" });
    expect(downloads).toBe(1);
    expect(saved).toEqual({});
  });

  it("does not send bytes to a slot whose receipt describes different content", async () => {
    const requests: string[] = [];
    await expect(
      captureSequentialFiles({
        vault: "https://vault.test",
        authorization: "device-test",
        source,
        candidates: [{ id: "one", filename: "one.stl", fileType: "stl" }],
        storage: { get: async () => ({}), set: async () => {}, remove: async () => {} },
        progress: () => {},
        download: async () => ({
          id: "one",
          filename: "one.stl",
          mediaType: "model/stl",
          file: new Blob(["solid test"]),
        }),
        fetchImpl: async (url, init) => {
          const path = new URL(String(url)).pathname;
          requests.push(`${init?.method ?? "GET"} ${path}`);
          if (path.endsWith("capture-capabilities"))
            return Response.json({ resumable_slots: true, owner_user_id: 7 });
          if (path.endsWith("capture-sessions"))
            return Response.json({
              item: { id: 42, state: "captured" },
              recoverable: true,
              slots: [],
            });
          if (path.endsWith("capture-files")) {
            const d = JSON.parse(String(init?.body));
            return Response.json({ ...d, source_file_id: d.id, sha256: "0".repeat(64) });
          }
          return Response.json({});
        },
      }),
    ).rejects.toThrow("invalid capture slot receipt");
    expect(requests.some((request) => request.startsWith("PUT"))).toBe(false);
    // Nothing was confirmed, so the capture is released rather than left
    // holding the publication.
    expect(requests.filter((request) => request.startsWith("DELETE"))).toEqual([
      "DELETE /api/v1/inbox/42/capture-upload",
    ]);
  });
});

describe("recoverable capture options", () => {
  it("sends review suggestions only when negotiated", async () => {
    const declarations: unknown[] = [];
    const saved: Record<string, unknown> = {};
    await captureSequentialFiles({
      vault: "https://vault.test",
      authorization: "test-device",
      source,
      collectionId: 7,
      tags: ["assembly"],
      candidates: [{ id: "a", filename: "a.stl", fileType: "stl" }],
      storage: {
        get: async () => saved,
        set: async (values) => {
          Object.assign(saved, values);
        },
        remove: async () => {},
      },
      progress: () => {},
      download: async () => {
        throw new Error("Finalized capture must not download again");
      },
      fetchImpl: async (url, init) => {
        if (String(url).endsWith("/capture-capabilities"))
          return Response.json({
            resumable_slots: true,
            owner_user_id: 7,
            capture_preferences: true,
          });
        declarations.push(JSON.parse(String(init?.body)));
        return Response.json({ item: { id: 3, state: "review" }, slots: [], recoverable: false });
      },
    });
    expect(declarations).toEqual([
      expect.objectContaining({ collection_id: 7, tags: ["assembly"] }),
    ]);
  });

  it.each(["pending", "uploaded"] as const)(
    "recovers a %s cover without repeating model downloads",
    async (state) => {
      const file = new Blob(["png"]);
      const sha256 = [
        ...new Uint8Array(await crypto.subtle.digest("SHA-256", await file.arrayBuffer())),
      ]
        .map((byte) => byte.toString(16).padStart(2, "0"))
        .join("");
      const uploaded: Blob[] = [];
      const phases: string[] = [];
      const result = await captureSequentialFiles({
        vault: "https://vault.test",
        authorization: "test-device",
        source,
        ...(state === "pending"
          ? { cover: { id: "cover", filename: "cover.png", mediaType: "image/png", file } }
          : {}),
        candidates: [{ id: "a", filename: "a.stl", fileType: "stl" }],
        storage: { get: async () => ({}), set: async () => {}, remove: async () => {} },
        progress: (message) => phases.push(message),
        download: async () => {
          throw new Error("Confirmed model must not download again");
        },
        fetchImpl: async (url, init) => {
          if (String(url).endsWith("/capture-capabilities"))
            return Response.json({
              resumable_slots: true,
              owner_user_id: 7,
              resumable_cover: true,
            });
          if (String(url).endsWith("/capture-sessions"))
            return Response.json({
              item: { id: 3, state: "captured" },
              recoverable: true,
              slots: [
                { source_file_id: "a", size_bytes: 1, state: "uploaded" },
                {
                  id: "cover-slot",
                  role: "cover",
                  source_file_id: null,
                  filename: "cover.png",
                  media_type: "image/png",
                  size_bytes: file.size,
                  sha256,
                  state,
                },
              ],
            });
          if (String(url).endsWith("/capture-upload-slots/cover-slot")) {
            if (!(init?.body instanceof Blob)) throw new Error("Expected cover bytes");
            uploaded.push(init.body);
            return Response.json({});
          }
          if (String(url).endsWith("/capture-upload-finalize")) return Response.json({});
          throw new Error("Unexpected request");
        },
      });
      expect(result.id).toBe(3);
      expect(uploaded).toEqual(state === "pending" ? [file] : []);
      expect(phases.at(-1)).toBe("Transfer complete. Preparing review…");
    },
  );

  it.each(["missing file", "different file", "invalid receipt"])(
    "preserves the capture when cover recovery has a %s",
    async (problem) => {
      const saved: Record<string, unknown> = {};
      const requests: string[] = [];
      const operation = captureSequentialFiles({
        vault: "https://vault.test",
        authorization: "test-device",
        source,
        ...(problem === "different file"
          ? {
              cover: {
                id: "cover",
                filename: "new.png",
                mediaType: "image/png",
                file: new Blob(["new"]),
              },
            }
          : {}),
        candidates: [{ id: "a", filename: "a.stl", fileType: "stl" }],
        storage: {
          get: async () => saved,
          set: async (values) => {
            Object.assign(saved, values);
          },
          remove: async () => {
            throw new Error("Must preserve recovery identity");
          },
        },
        progress: () => {},
        download: async () => {
          throw new Error("Must require original cover before downloading");
        },
        fetchImpl: async (url) => {
          requests.push(String(url));
          if (String(url).endsWith("/capture-capabilities"))
            return Response.json({
              resumable_slots: true,
              owner_user_id: 7,
              resumable_cover: true,
            });
          return Response.json({
            item: { id: 3, state: "captured" },
            recoverable: true,
            slots: [
              {
                id: "cover-slot",
                role: "cover",
                source_file_id: null,
                filename: "cover.png",
                media_type: "image/png",
                size_bytes: 3,
                sha256: problem === "invalid receipt" ? "invalid" : "a".repeat(64),
                state: "pending",
              },
            ],
          });
        },
      });
      await expect(operation).rejects.toThrow(
        problem === "missing file"
          ? "Reselect the original cover"
          : problem === "different file"
            ? "does not match"
            : "invalid cover receipt",
      );
      expect(requests).toHaveLength(2);
      expect(Object.keys(saved)).toHaveLength(1);
    },
  );

  it.each(["cover", "collection"])(
    "refuses unsupported %s options before downloading",
    async (option) => {
      await expect(
        captureSequentialFiles({
          vault: "https://vault.test",
          authorization: "test-device",
          source,
          ...(option === "cover"
            ? {
                cover: {
                  id: "cover",
                  filename: "cover.png",
                  mediaType: "image/png",
                  file: new Blob(["png"]),
                },
              }
            : { collectionId: 7 }),
          candidates: [{ id: "a", filename: "a.stl", fileType: "stl" }],
          storage: {
            get: async () => ({}),
            set: async () => {
              throw new Error("Must not create a request");
            },
            remove: async () => {},
          },
          progress: () => {},
          download: async () => {
            throw new Error("Must not download");
          },
          fetchImpl: async () => Response.json({ resumable_slots: true, owner_user_id: 7 }),
        }),
      ).rejects.toThrow("Update PrintStash");
    },
  );
});

it("recovers confirmed gallery images after an interrupted transfer", async () => {
  const saved: Record<string, unknown> = {};
  const slots: Record<string, unknown>[] = [];
  const downloads: string[] = [];
  let failSecond = true;
  let finalized = false;
  let fractions: number[] = [];
  const fetchImpl: typeof fetch = async (input, init) => {
    const path = new URL(String(input)).pathname;
    if (path.endsWith("capture-capabilities"))
      return Response.json({ resumable_slots: true, owner_user_id: 7, resumable_gallery: true });
    if (path.endsWith("capture-sessions"))
      return Response.json({ item: { id: 9, state: "captured" }, recoverable: true, slots });
    if (/capture-images\/\d+$/.test(path)) {
      const body = JSON.parse(String(init?.body));
      const position = Number(path.split("/").at(-1));
      const slot = {
        ...body,
        id: `image-${position}`,
        role: "cover",
        image_position: position,
        source_file_id: null,
        state: "pending",
      };
      const index = slots.findIndex((s) => s.id === slot.id);
      if (index < 0) slots.push(slot);
      else slots[index] = slot;
      return Response.json(slot);
    }
    if (path.includes("/capture-upload-slots/")) {
      const slot = slots.find((s) => s.id === path.split("/").at(-1))!;
      if (slot.image_position === 1 && failSecond) return new Response(null, { status: 503 });
      slot.state = "uploaded";
      return Response.json({});
    }
    if (path.endsWith("capture-upload-finalize")) {
      finalized = true;
      return Response.json({ id: 9 });
    }
    throw Error("Unexpected gallery request");
  };
  const options = {
    vault: "https://vault.test",
    authorization: "test",
    source,
    fetchImpl,
    retryDelaysMs: [],
    candidates: [],
    storage: {
      get: async () => saved,
      set: async (value: Record<string, unknown>) => {
        Object.assign(saved, value);
      },
      remove: async (key: string | string[]) => {
        for (const k of [key].flat()) delete saved[k];
      },
    },
    download: async () => {
      throw Error("No model download expected");
    },
    progress: () => {},
    transferProgress: ({ fraction }: { fraction: number }) => fractions.push(fraction),
    gallery: [0, 1, 2].map((position) => ({
      id: String(position).repeat(64),
      filename: `image-${position}.png`,
      download: async () => {
        downloads.push(String(position));
        return {
          id: String(position).repeat(64),
          filename: `image-${position}.png`,
          file: new Blob(["image"]),
          mediaType: "image/png",
        };
      },
    })),
  };
  await expect(captureSequentialFiles(options)).rejects.toThrow("Gallery transfer interrupted");
  expect(finalized).toBe(false);
  expect(downloads).toEqual(["0", "1"]);
  expect(JSON.stringify(saved)).not.toContain("image-");
  failSecond = false;
  fractions = [];
  expect(await captureSequentialFiles(options)).toMatchObject({ id: 9 });
  expect(downloads).toEqual(["0", "1", "1", "2"]);
  // The confirmed first image counts as moved. Each image is half download,
  // half upload, and the bar ends full.
  expect(fractions).toEqual([1 / 3, 1 / 2, 2 / 3, 5 / 6, 1]);
  expect(slots.map((slot) => slot.state)).toEqual(["uploaded", "uploaded", "uploaded"]);
  expect(finalized).toBe(true);
  expect(saved).toEqual({});
});

it("ends the transfer with the bytes of its last upload", async () => {
  UploadRequest.instances = [];
  vi.stubGlobal("XMLHttpRequest", UploadRequest);
  vi.stubGlobal("fetch", async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = new URL(String(input)).pathname;
    if (path.endsWith("capture-capabilities"))
      return Response.json({ resumable_slots: true, owner_user_id: 7 });
    if (path.endsWith("capture-sessions"))
      return Response.json({ item: { id: 5, state: "captured" }, recoverable: true, slots: [] });
    if (path.endsWith("capture-files")) {
      const declared = JSON.parse(String(init?.body));
      return Response.json({ ...declared, source_file_id: declared.id });
    }
    if (path.includes("capture-upload-slots/")) return Response.json({});
    return Response.json({ id: 5, state: "review" });
  });
  const updates: TransferUpdate[] = [];
  try {
    await captureSequentialFiles({
      vault: "https://vault.test",
      authorization: "device",
      source,
      candidates: [{ id: "a", filename: "a.stl", fileType: "stl" }],
      storage: { get: async () => ({}), set: async () => {}, remove: async () => {} },
      progress: () => {},
      transferProgress: (update) => updates.push(update),
      download: async (candidate) => ({
        id: candidate.id,
        filename: candidate.filename,
        mediaType: "model/stl",
        file: new Blob(["abc"]),
      }),
    });
  } finally {
    vi.unstubAllGlobals();
  }
  expect(UploadRequest.instances).toHaveLength(1);
  // A finished transfer reads as the file sent, never as zero bytes sending.
  expect(updates.at(-1)).toEqual({ fraction: 1, phase: "upload", loaded: 3, total: 3 });
});

describe("capture lifecycle after a failure", () => {
  function server(options: { failDownloadOf?: string } = {}) {
    const requests: string[] = [];
    const sessions: string[] = [];
    let uploaded = false;
    const fetchImpl: typeof fetch = async (input, init) => {
      const path = new URL(String(input)).pathname;
      requests.push(`${init?.method ?? "GET"} ${path}`);
      if (path.endsWith("capture-capabilities"))
        return Response.json({ resumable_slots: true, owner_user_id: 7 });
      if (path.endsWith("capture-sessions")) {
        sessions.push(JSON.parse(String(init?.body)).request_key);
        return Response.json({
          item: { id: 5, state: "captured" },
          recoverable: true,
          slots: uploaded ? [{ source_file_id: "a", state: "uploaded", size_bytes: 1 }] : [],
        });
      }
      if (path.endsWith("capture-files")) {
        const d = JSON.parse(String(init?.body));
        return Response.json({ ...d, source_file_id: d.id });
      }
      if (path.includes("capture-upload-slots/")) {
        uploaded = true;
        return Response.json({});
      }
      if (init?.method === "DELETE") return new Response(null, { status: 204 });
      return Response.json({ id: 5, state: "review" });
    };
    const saved: Record<string, unknown> = {};
    const capture = (authorization = "device-a") =>
      captureSequentialFiles({
        vault: "https://vault.test",
        authorization,
        source,
        fetchImpl,
        candidates: ["a", "b"].map((id) => ({
          id,
          filename: `${id}.stl`,
          fileType: "stl" as const,
        })),
        storage: {
          get: async () => ({ ...saved }),
          set: async (values) => {
            Object.assign(saved, values);
          },
          remove: async (keys) => {
            for (const key of [keys].flat()) delete saved[key];
          },
        },
        progress: () => {},
        download: async (candidate) => {
          if (candidate.id === options.failDownloadOf)
            throw new CaptureFailure("capture_download_failed", "Gone.", "attach_file");
          return {
            id: candidate.id,
            filename: candidate.filename,
            mediaType: "model/stl",
            file: new Blob([candidate.id]),
          };
        },
      });
    return { capture, requests, sessions, saved };
  }

  it("releases a capture whose first download fails", async () => {
    const run = server({ failDownloadOf: "a" });
    await expect(run.capture()).rejects.toBeInstanceOf(CaptureFailure);
    expect(run.requests).toContain("DELETE /api/v1/inbox/5/capture-upload");
    expect(run.saved).toEqual({});
  });

  it("keeps a capture with confirmed files when a later download fails", async () => {
    const run = server({ failDownloadOf: "b" });
    await expect(run.capture()).rejects.toBeInstanceOf(CaptureFailure);
    expect(run.requests.some((request) => request.startsWith("DELETE"))).toBe(false);
    expect(Object.keys(run.saved)).toHaveLength(1);
  });

  it("recovers the same capture after the credential changes", async () => {
    const run = server({ failDownloadOf: "b" });
    await expect(run.capture("api-key-session-1")).rejects.toBeInstanceOf(CaptureFailure);
    await expect(run.capture("api-key-session-2")).rejects.toBeInstanceOf(CaptureFailure);
    expect(new Set(run.sessions).size).toBe(1);
  });

  it("refuses a server that does not name the capture account", async () => {
    await expect(
      captureSequentialFiles({
        vault: "https://vault.test",
        authorization: "device",
        source,
        candidates: [{ id: "a", filename: "a.stl", fileType: "stl" }],
        storage: { get: async () => ({}), set: async () => {}, remove: async () => {} },
        progress: () => {},
        download: async () => {
          throw new Error("No download before the session");
        },
        fetchImpl: async () => Response.json({ resumable_slots: true }),
      }),
    ).rejects.toThrow("invalid capture capabilities");
  });
});

describe("transfer stall limit", () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  function stallingCapture(download: Parameters<typeof captureSequentialFiles>[0]["download"]) {
    return captureSequentialFiles({
      vault: "https://vault.test",
      authorization: "device",
      source,
      candidates: [{ id: "a", filename: "a.stl", fileType: "stl" }],
      storage: { get: async () => ({}), set: async () => {}, remove: async () => {} },
      progress: () => {},
      download,
      fetchImpl: async (input, init) => {
        const path = new URL(String(input)).pathname;
        if (path.endsWith("capture-capabilities"))
          return Response.json({ resumable_slots: true, owner_user_id: 7 });
        if (path.endsWith("capture-sessions"))
          return Response.json({
            item: { id: 5, state: "captured" },
            recoverable: true,
            slots: [],
          });
        if (path.endsWith("capture-files")) {
          const d = JSON.parse(String(init?.body));
          return Response.json({ ...d, source_file_id: d.id });
        }
        if (init?.method === "DELETE") return new Response(null, { status: 204 });
        return Response.json({ id: 5, state: "review" });
      },
    });
  }

  /**
   * Step fake time until the capture settles. Responses and Blob hashing
   * settle outside the microtask queue, so each step also yields a real turn
   * and the loop ends on settlement, not on elapsed fake time.
   */
  async function settle(pending: Promise<unknown>) {
    let settled = false;
    pending.then(
      () => (settled = true),
      () => (settled = true),
    );
    for (let step = 0; !settled && step < 5_000; step++) {
      await vi.advanceTimersByTimeAsync(1_000);
      await new Promise((resolve) => setImmediate(resolve));
    }
    return pending;
  }

  it("stops a download that makes no progress", async () => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    const pending = stallingCapture(
      (_candidate, transfer) =>
        new Promise((_resolve, reject) =>
          transfer.signal.addEventListener("abort", () =>
            reject(new DOMException("Stopped", "AbortError")),
          ),
        ),
    );
    await expect(settle(pending)).rejects.toMatchObject({
      diagnosticCode: "capture_download_stalled",
      recovery: "retry",
    });
  }, 20_000);

  it("lets a slow download continue while it reports progress", async () => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    const pending = stallingCapture(async (candidate, transfer) => {
      for (let step = 0; step < 4; step++) {
        await new Promise((resolve) => setTimeout(resolve, TRANSFER_STALL_MS / 2));
        transfer.signal.throwIfAborted();
        transfer.progress(step, null);
      }
      return {
        id: candidate.id,
        filename: candidate.filename,
        mediaType: "model/stl",
        file: new Blob(["slow"]),
      };
    });
    await expect(settle(pending)).resolves.toMatchObject({ id: 5 });
  }, 20_000);
});

describe("a capture whose upload reply is lost", () => {
  /** One file whose upload fails as `reply` describes; reports what was released. */
  async function interrupted(reply: () => Response) {
    const requests: string[] = [];
    const saved: Record<string, unknown> = {};
    const capture = captureSequentialFiles({
      vault: "https://vault.test",
      authorization: "device-a",
      source,
      retryDelaysMs: [],
      candidates: [{ id: "a", filename: "a.stl", fileType: "stl" as const }],
      storage: {
        get: async () => ({ ...saved }),
        set: async (values) => {
          Object.assign(saved, values);
        },
        remove: async (keys) => {
          for (const key of [keys].flat()) delete saved[key];
        },
      },
      progress: () => {},
      download: async (candidate) => ({
        id: candidate.id,
        filename: candidate.filename,
        mediaType: "model/stl",
        file: new Blob([candidate.id]),
      }),
      fetchImpl: async (input, init) => {
        const path = new URL(String(input)).pathname;
        requests.push(`${init?.method ?? "GET"} ${path}`);
        if (path.endsWith("capture-capabilities"))
          return Response.json({ resumable_slots: true, owner_user_id: 7 });
        if (path.endsWith("capture-sessions"))
          return Response.json({
            item: { id: 5, state: "captured" },
            recoverable: true,
            slots: [],
          });
        if (path.endsWith("capture-files")) {
          const declared = JSON.parse(String(init?.body));
          return Response.json({ ...declared, source_file_id: declared.id });
        }
        if (path.includes("capture-upload-slots/")) return reply();
        if (init?.method === "DELETE") return new Response(null, { status: 204 });
        throw new Error(`Unexpected request ${path}`);
      },
    });
    await expect(capture).rejects.toThrow();
    return {
      released: requests.some((request) => request.startsWith("DELETE")),
      recoverable: Object.keys(saved).length > 0,
    };
  }

  it.each([
    {
      name: "no reply at all",
      reply: (): Response => {
        throw new TypeError("Failed to fetch");
      },
    },
    { name: "a proxy timeout", reply: () => new Response(null, { status: 504 }) },
  ])("keeps the capture for recovery after $name", async ({ reply }) => {
    expect(await interrupted(reply)).toEqual({ released: false, recoverable: true });
  });

  it("releases a capture whose upload the server refused", async () => {
    const outcome = await interrupted(() => new Response(null, { status: 422 }));

    expect(outcome).toEqual({ released: true, recoverable: false });
  });

  it.each([
    { chosen: "multipart", server: "advertises it", support: { grouping: true }, sent: true },
    { chosen: "parts", server: "advertises it", support: { grouping: true }, sent: true },
    { chosen: "multipart", server: "does not know it", support: {}, sent: false },
    { chosen: "parts", server: "does not know it", support: {}, sent: false },
  ] as const)("a server that $server gets $chosen: $sent", async ({ chosen, support, sent }) => {
    const sessions: Record<string, unknown>[] = [];
    await captureSequentialFiles({
      vault: "https://vault.test",
      authorization: "device-test",
      source,
      grouping: chosen,
      candidates: [{ id: "one", filename: "one.stl", fileType: "stl" }],
      storage: { get: async () => ({}), set: async () => {}, remove: async () => {} },
      progress: () => {},
      download: async () => {
        throw new Error("Unexpected download");
      },
      fetchImpl: async (url, init) => {
        if (String(url).endsWith("capture-capabilities"))
          return Response.json({ resumable_slots: true, owner_user_id: 7, ...support });
        sessions.push(JSON.parse(String(init?.body)));
        return Response.json({ item: { id: 42, state: "review" }, recoverable: false, slots: [] });
      },
    });

    const [{ grouping, ...rest }] = sessions;
    expect(rest).toMatchObject({ source_url: source.canonical_url });
    expect(grouping === undefined ? {} : { grouping }).toEqual(sent ? { grouping: chosen } : {});
  });
});
