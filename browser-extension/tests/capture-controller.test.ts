/** A capture resolves before PrintStash holds anything, and recovers an expired link once. */
import { describe, expect, it, vi } from "vitest";
import { buildBrowserCaptureMessage, type BrowserCaptureMessage } from "../capture-adapter.ts";
import {
  transferManualFile,
  transferSelection,
  type CaptureTransport,
} from "../capture-controller.ts";
import { CaptureFailure } from "../capture-failure.ts";
import type { CaptureCandidate, ProviderAdapter, ProviderPage } from "../provider-adapter.ts";
import type { TransferUpdate } from "../transfer-progress.ts";

const page = {
  tabId: 1,
  url: "https://www.printables.com/model/9-widget",
  title: "Widget",
  signal: new AbortController().signal,
  inPage: async () => undefined,
  requireOrigins: async () => {},
  notify: () => {},
} as ProviderPage;

const candidates: CaptureCandidate[] = [
  { id: "a", filename: "a.stl", fileType: "stl" },
  { id: "b", filename: "b.stl", fileType: "stl" },
];

function draft(): BrowserCaptureMessage {
  return {
    ...buildBrowserCaptureMessage({
      provider: "Printables",
      pageUrl: page.url,
      pageTitle: page.title,
      jsonLd: [],
    }),
    candidates,
  };
}

/** A PrintStash server that records each request. */
function vault() {
  const requests: string[] = [];
  const sessions: Array<{ files?: unknown[] }> = [];
  const declared: Array<{ id: string; filename: string }> = [];
  const fetchImpl: typeof fetch = async (input, init) => {
    const path = new URL(String(input)).pathname;
    requests.push(`${init?.method ?? "GET"} ${path}`);
    if (path.endsWith("capture-capabilities"))
      return Response.json({ resumable_slots: true, owner_user_id: 7 });
    if (path.endsWith("capture-sessions")) {
      sessions.push(JSON.parse(String(init?.body)));
      return Response.json({ item: { id: 5, state: "captured" }, recoverable: true, slots: [] });
    }
    if (path.endsWith("capture-files")) {
      const body = JSON.parse(String(init?.body));
      declared.push(body);
      return Response.json({ ...body, source_file_id: body.id });
    }
    if (init?.method === "DELETE") return new Response(null, { status: 204 });
    if (path.includes("capture-upload-slots/")) return Response.json({});
    return Response.json({ id: 5, state: "review" });
  };
  const transport: CaptureTransport = {
    vault: "https://vault.test",
    authorization: "device",
    fetchImpl,
    retryDelaysMs: [],
    storage: { get: async () => ({}), set: async () => {}, remove: async () => {} },
    progress: () => {},
  };
  return { requests, sessions, declared, transport };
}

function adapter(overrides: Partial<ProviderAdapter<string>> = {}): ProviderAdapter<string> {
  return {
    label: "Printables",
    discover: async () => draft(),
    resolve: async (_page, _draft, selected) =>
      new Map(selected.map((candidate) => [candidate.id, `link-${candidate.id}`])),
    download: async (_page, candidate) => ({
      id: candidate.id,
      filename: candidate.filename,
      mediaType: "model/stl",
      file: new Blob([candidate.id]),
    }),
    ...overrides,
  };
}

describe("transferSelection", () => {
  it("creates nothing in PrintStash when the provider refuses the files", async () => {
    const server = vault();
    const refusal = new CaptureFailure("printables_links_http", "Sign in.", "sign_in");
    await expect(
      transferSelection({
        adapter: adapter({
          resolve: async () => {
            throw refusal;
          },
        }),
        page,
        draft: draft(),
        selected: candidates,
        transport: server.transport,
      }),
    ).rejects.toBe(refusal);
    expect(server.requests).toEqual([]);
  });

  it("downloads each file with the link resolved for it", async () => {
    const server = vault();
    const download = vi.fn(adapter().download);
    await expect(
      transferSelection({
        adapter: adapter({ download }),
        page,
        draft: draft(),
        selected: candidates,
        transport: server.transport,
      }),
    ).resolves.toMatchObject({ id: 5 });
    expect(download.mock.calls.map((call) => call[2])).toEqual(["link-a", "link-b"]);
  });

  it("resolves a file again once when its link fails mid-transfer", async () => {
    const server = vault();
    const resolve = vi.fn(adapter().resolve);
    let expired = true;
    const download = vi.fn(async (...args: Parameters<ProviderAdapter<string>["download"]>) => {
      if (args[1].id === "b" && expired) {
        expired = false;
        throw new CaptureFailure("capture_download_failed", "Link expired.", "attach_file");
      }
      return adapter().download(...args);
    });
    await expect(
      transferSelection({
        adapter: adapter({ resolve, download }),
        page,
        draft: draft(),
        selected: candidates,
        transport: server.transport,
      }),
    ).resolves.toMatchObject({ id: 5 });
    expect(resolve).toHaveBeenCalledTimes(2);
    expect(resolve.mock.calls[1]?.[2]).toEqual([candidates[1]]);
    expect(download.mock.calls.filter((call) => call[1].id === "b")).toHaveLength(2);
  });

  it("does not resolve again when the provider asks the user to sign in", async () => {
    const server = vault();
    const resolve = vi.fn(adapter().resolve);
    await expect(
      transferSelection({
        adapter: adapter({
          resolve,
          download: async () => {
            throw new CaptureFailure("capture_download_failed", "Sign in.", "sign_in");
          },
        }),
        page,
        draft: draft(),
        selected: candidates,
        transport: server.transport,
      }),
    ).rejects.toMatchObject({ recovery: "sign_in" });
    expect(resolve).toHaveBeenCalledTimes(1);
    // Nothing was confirmed, so the import is released.
    expect(server.requests).toContain("DELETE /api/v1/inbox/5/capture-upload");
  });

  it("stops after the second failure of the same file", async () => {
    const server = vault();
    const resolve = vi.fn(adapter().resolve);
    await expect(
      transferSelection({
        adapter: adapter({
          resolve,
          download: async () => {
            throw new CaptureFailure("capture_download_failed", "Gone.", "attach_file");
          },
        }),
        page,
        draft: draft(),
        selected: candidates,
        transport: server.transport,
      }),
    ).rejects.toMatchObject({ diagnosticCode: "capture_download_failed" });
    expect(resolve).toHaveBeenCalledTimes(2);
  });

  it("keeps the file's step while its download reports bytes", async () => {
    const server = vault();
    const messages: string[] = [];
    const updates: TransferUpdate[] = [];
    await transferSelection({
      adapter: adapter({
        download: async (_page, candidate, _resolved, transfer) => {
          transfer.progress(1, 2);
          return adapter().download(_page, candidate, _resolved, transfer);
        },
      }),
      page,
      draft: draft(),
      selected: candidates.slice(0, 1),
      transport: {
        ...server.transport,
        progress: (message) => messages.push(message),
        transferProgress: (update) => updates.push(update),
      },
    });
    expect(messages).toContain("Preparing the selected file…");
    expect(messages).toContain("Downloading 1/1: a.stl");
    expect(messages.some((message) => message.includes("MiB"))).toBe(false);
    expect(updates).toContainEqual({ fraction: 0.25, phase: "download", loaded: 1, total: 2 });
  });
});

describe("transferManualFile", () => {
  it("sends a chosen file through the publication's capture session", async () => {
    const server = vault();
    const file = new File(["mesh"], "downloaded.3mf", { type: "model/3mf" });
    await expect(
      transferManualFile({ draft: draft(), file, transport: server.transport }),
    ).resolves.toMatchObject({ id: 5 });
    // The session route supersedes an abandoned capture of the same source (#768).
    expect(server.requests).toContain("POST /api/v1/inbox/capture-sessions");
    expect(server.declared).toMatchObject([{ filename: "downloaded.3mf", size_bytes: 4 }]);
    expect(server.sessions[0]?.files).toMatchObject([{ name: "downloaded.3mf", size: 4 }]);
  });

  it("gives the same file the same identity on a retry", async () => {
    const first = vault();
    const second = vault();
    const file = new File(["mesh"], "downloaded.3mf");
    await transferManualFile({ draft: draft(), file, transport: first.transport });
    await transferManualFile({ draft: draft(), file, transport: second.transport });
    expect(first.declared[0]?.id).toBe(second.declared[0]?.id);
  });
});
