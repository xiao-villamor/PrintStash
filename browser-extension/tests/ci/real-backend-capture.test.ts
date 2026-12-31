import { randomBytes } from "node:crypto";
import { describe, expect, it } from "vitest";

import { buildBrowserCaptureMessage } from "../../capture-adapter.ts";
import { claimBrowserPairing } from "../../core.ts";
import { captureSequentialFiles } from "../../sequential-capture.ts";
import { captureDestinations } from "../../capture-preferences.ts";
import { captureRichFiles } from "../../capture-transport.ts";
import { transferManualFile, transferSelection } from "../../capture-controller.ts";
import { CaptureFailure } from "../../capture-failure.ts";
import type { ProviderPage } from "../../provider-adapter.ts";
import { prepareCaptureServer, readJson } from "../support/capture-server.ts";

interface CaptureResult {
  id: number;
  state: string;
}

function isCaptureResult(value: unknown): value is CaptureResult {
  return (
    typeof value === "object" &&
    value !== null &&
    "id" in value &&
    typeof value.id === "number" &&
    "state" in value &&
    typeof value.state === "string"
  );
}

function requiredEnvironment(name: string): string {
  const value = process.env[name]?.trim();
  if (!value) throw new Error(`Missing required real-backend capture environment: ${name}`);
  return value;
}

/** First-run setup can happen once per server, so the tests share it. */
let prepared: ReturnType<typeof prepareCaptureServer> | undefined;
function preparedServer() {
  const vault = requiredEnvironment("PRINTSTASH_EXTENSION_CAPTURE_BASE_URL").replace(/\/$/, "");
  prepared ??= prepareCaptureServer(vault);
  return { vault, prepared };
}

describe("production extension capture against a real backend", () => {
  it("enforces the paired-device capture lifecycle", async () => {
    const { vault, prepared } = preparedServer();
    const { accessToken, pairing, suffix } = await prepared;
    expect(accessToken).toBeTruthy();
    expect(pairing.code).toHaveLength(32);
    expect(pairing.expires_at).toBeTruthy();

    const claimed = await claimBrowserPairing({
      vault,
      code: pairing.code,
      name: `CI browser ${suffix}`,
    });
    expect(claimed.device?.name).toBe(`CI browser ${suffix}`);

    const capture = buildBrowserCaptureMessage({
      provider: "Printables",
      pageUrl: "https://www.printables.com/model/321-benchy",
      pageTitle: "3D Benchy",
      jsonLd: [
        JSON.stringify({
          name: "3D Benchy",
          distribution: [
            {
              contentUrl: "https://media.printables.com/files/benchy.3mf?signature=ci",
              encodingFormat: "model/3mf",
            },
          ],
        }),
      ],
    });
    // Printables is a *manual file* provider: its page does not expose a
    // downloadable URL, so the adapter deliberately yields no candidates and
    // reports `manual_file_required` — the browser supplies the bytes and names
    // them. This test previously read `candidates[0]` and threw, which made it a
    // test of a code path Printables no longer has.
    expect(capture.candidates).toHaveLength(0);
    expect(capture.state).toBe("manual_file_required");

    const captureRequest: Parameters<typeof captureRichFiles>[0] = {
      vault,
      authorization: claimed.deviceCredential,
      sourceUrl: capture.source.canonical_url,
      title: capture.source.fields.title?.value,
      captureSource: capture.source,
      files: [
        {
          id: "benchy.3mf",
          file: new Blob(["ci-capture-fixture"], { type: "model/3mf" }),
          filename: "benchy.3mf",
          mediaType: "model/3mf",
        },
      ],
    };
    const captureResult = await captureRichFiles(captureRequest);
    if (!isCaptureResult(captureResult)) throw new Error("Finalize returned an invalid capture");
    const finalized = captureResult;
    expect(finalized.state).toBe("review");
    expect(finalized.id).toBeGreaterThan(0);

    // Recoverable capture negotiates hints and a durable optional cover with the real API.
    const collection = await readJson<{ id: number; name: string }>(
      await fetch(`${vault}/api/v1/collections`, {
        method: "POST",
        headers: {
          Authorization: `Bearer ${accessToken}`,
          "Content-Type": "application/json",
        },
        body: JSON.stringify({ name: `Capture collection ${suffix}` }),
      }),
      "collection creation",
    );
    expect(
      await captureDestinations({
        vault,
        authorization: claimed.deviceCredential,
        query: collection.name,
      }),
    ).toEqual([{ id: collection.id, label: collection.name }]);
    const saved: Record<string, unknown> = {};
    const incremental = await captureSequentialFiles({
      vault,
      authorization: claimed.deviceCredential,
      source: capture.source,
      collectionId: collection.id,
      tags: ["review-me"],
      cover: {
        id: "cover",
        filename: "selected.png",
        mediaType: "image/png",
        file: new Blob([
          Buffer.from(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=",
            "base64",
          ),
        ]),
      },
      candidates: [{ id: "selected", filename: "selected.3mf", fileType: "other" }],
      download: async () => ({
        id: "selected",
        filename: "selected.3mf",
        mediaType: "model/3mf",
        file: new Blob(["controlled profile bytes"]),
      }),
      storage: {
        get: async () => saved,
        set: async (values) => {
          Object.assign(saved, values);
        },
        remove: async (keys) => {
          for (const key of [keys].flat()) delete saved[key];
        },
      },
      progress: () => {},
    });
    const reviewed = await readJson<{
      state: string;
      target_collection_id: number;
      requested_tags: string[];
    }>(
      await fetch(`${vault}/api/v1/inbox/${incremental.id}`, {
        headers: { Authorization: `Bearer ${accessToken}` },
      }),
      "suggestions readback",
    );
    expect(reviewed).toMatchObject({
      state: "review",
      target_collection_id: collection.id,
      requested_tags: ["review-me"],
    });
    const transferred = await readJson<{ slots: Array<{ role: string; state: string }> }>(
      await fetch(`${vault}/api/v1/inbox/${incremental.id}/capture-upload`, {
        headers: { Authorization: `Bearer ${claimed.deviceCredential}` },
      }),
      "cover receipt",
    );
    expect(transferred.slots.map((slot) => ({ role: slot.role, state: slot.state }))).toEqual(
      expect.arrayContaining([
        { role: "file", state: "uploaded" },
        { role: "cover", state: "uploaded" },
      ]),
    );
    expect(transferred.slots).toHaveLength(2);
    expect(saved).toEqual({});

    // Behind a proxy with nginx's default 1 MiB body limit, a 3 MiB file still
    // arrives: the extension sends it in parts the server reassembles.
    const proxyLimit = 1024 * 1024;
    const largest: number[] = [];
    const proxied: typeof fetch = async (input, init) => {
      const body = init?.body;
      const bytes =
        body instanceof Blob ? body.size : body instanceof ArrayBuffer ? body.byteLength : 0;
      largest.push(bytes);
      if (bytes > proxyLimit) return new Response("<html>413</html>", { status: 413 });
      return fetch(input, init);
    };
    const large = randomBytes(3 * 1024 * 1024);
    const progressed: number[] = [];
    const partsSaved: Record<string, unknown> = {};
    const behindProxy = await captureSequentialFiles({
      vault,
      authorization: claimed.deviceCredential,
      source: capture.source,
      fetchImpl: proxied,
      candidates: [{ id: "large", filename: "large.3mf", fileType: "other" }],
      download: async () => ({
        id: "large",
        filename: "large.3mf",
        mediaType: "model/3mf",
        file: new Blob([large]),
      }),
      storage: {
        get: async () => partsSaved,
        set: async (values) => {
          Object.assign(partsSaved, values);
        },
        remove: async (keys) => {
          for (const key of [keys].flat()) delete partsSaved[key];
        },
      },
      progress: () => {},
      transferProgress: ({ phase, loaded }) => {
        if (phase === "upload") progressed.push(loaded);
      },
    });
    const partsReceipt = await readJson<{ slots: Array<{ state: string; size_bytes: number }> }>(
      await fetch(`${vault}/api/v1/inbox/${behindProxy.id}/capture-upload`, {
        headers: { Authorization: `Bearer ${claimed.deviceCredential}` },
      }),
      "parts receipt",
    );
    expect(partsReceipt.slots).toEqual([
      expect.objectContaining({ state: "uploaded", size_bytes: large.length }),
    ]);
    expect(progressed.at(-1)).toBe(large.length);
    expect(largest.some((bytes) => bytes > proxyLimit)).toBe(true);

    const devices = await readJson<Array<{ id: number; name: string }>>(
      await fetch(`${vault}/api/v1/browser-pairings`, {
        headers: { Authorization: `Bearer ${accessToken}` },
      }),
      "paired-device readback",
    );
    expect(devices.some((device) => device.name === `CI browser ${suffix}`)).toBe(true);

    const inbox = await readJson<Array<{ id: number; state: string }>>(
      await fetch(`${vault}/api/v1/inbox?include_completed=true`, {
        headers: { Authorization: `Bearer ${accessToken}` },
      }),
      "Pending Import readback",
    );
    expect(inbox.some((item) => item.id === finalized.id && item.state === "review")).toBe(true);

    const device = devices.find((candidate) => candidate.name === `CI browser ${suffix}`);
    if (!device) throw new Error("Paired browser missing from its owner's device list");
    const revoked = await fetch(`${vault}/api/v1/browser-pairings/${device.id}`, {
      method: "DELETE",
      headers: { Authorization: `Bearer ${accessToken}` },
    });
    expect(revoked.status).toBe(204);
    await expect(captureRichFiles(captureRequest)).rejects.toMatchObject({
      name: "CaptureAuthenticationError",
      message: "The PrintStash connection expired. Reconnect and try again.",
    });
    const afterRevocation = await readJson<Array<{ id: number; state: string }>>(
      await fetch(`${vault}/api/v1/inbox?include_completed=true`, {
        headers: { Authorization: `Bearer ${accessToken}` },
      }),
      "Pending Import readback after revoked capture",
    );
    expect(afterRevocation.map(({ id, state }) => ({ id, state }))).toEqual(
      inbox.map(({ id, state }) => ({ id, state })),
    );
  });

  it("replaces an abandoned import of a publication with the file the user attaches", async () => {
    const { vault, prepared } = preparedServer();
    const { accessToken, headers, suffix } = await prepared;
    const pairing = await readJson<{ code: string }>(
      await fetch(`${vault}/api/v1/browser-pairings`, { method: "POST", headers }),
      "second pairing code",
    );
    const { deviceCredential } = await claimBrowserPairing({
      vault,
      code: pairing.code,
      name: `CI manual browser ${suffix}`,
    });
    const draft = {
      ...buildBrowserCaptureMessage({
        provider: "Printables",
        pageUrl: `https://www.printables.com/model/${Date.now() % 1_000_000}-recovered`,
        pageTitle: "Recovered widget",
        jsonLd: [],
      }),
      candidates: [{ id: "auto", filename: "auto.3mf", fileType: "other" as const }],
    };
    const page = {
      tabId: 1,
      url: draft.source.canonical_url,
      title: "Recovered widget",
      signal: new AbortController().signal,
      inPage: async () => undefined,
      requireOrigins: async () => {},
      notify: () => {},
    } as ProviderPage;
    const memory = () => {
      const saved: Record<string, unknown> = {};
      return {
        get: async () => ({ ...saved }),
        set: async (values: Record<string, unknown>) => {
          Object.assign(saved, values);
        },
        remove: async (keys: string | string[]) => {
          for (const key of [keys].flat()) delete saved[key];
        },
      };
    };
    const pendingImports = async () =>
      readJson<Array<{ id: number; state: string; source_url: string | null }>>(
        await fetch(`${vault}/api/v1/inbox`, {
          headers: { Authorization: `Bearer ${accessToken}` },
        }),
        "Pending Import readback",
      );
    // The popup states an intent to every server that supports one, which is
    // what makes PrintStash check for a capture of the same publication.
    const transport = {
      vault,
      authorization: deviceCredential,
      onReady: "review" as const,
      storage: memory(),
      retryDelaysMs: [],
      progress: () => {},
    };
    const before = await pendingImports();

    // A provider refusal before the transfer leaves nothing in PrintStash.
    await expect(
      transferSelection({
        adapter: {
          label: "Printables",
          discover: async () => draft,
          resolve: async () => {
            throw new CaptureFailure("printables_links_http", "Sign in.", "sign_in");
          },
          download: async () => {
            throw new Error("No download without a link");
          },
        },
        page,
        draft,
        selected: draft.candidates,
        transport,
      }),
    ).rejects.toMatchObject({ recovery: "sign_in" });
    expect(await pendingImports()).toEqual(before);

    // The popup closes mid-download: the session stays, and its release never arrives.
    const withoutRelease: typeof fetch = async (input, init) =>
      init?.method === "DELETE" ? new Response(null, { status: 503 }) : fetch(input, init);
    await expect(
      transferSelection({
        adapter: {
          label: "Printables",
          discover: async () => draft,
          resolve: async () => new Map([["auto", "link"]]),
          download: async () => {
            throw new CaptureFailure("capture_download_failed", "Closed.", "attach_file");
          },
        },
        page,
        draft,
        selected: draft.candidates,
        transport: { ...transport, fetchImpl: withoutRelease },
      }),
    ).rejects.toBeInstanceOf(CaptureFailure);
    const abandoned = (await pendingImports()).filter(
      (item) => item.source_url === draft.source.canonical_url,
    );
    expect(abandoned).toHaveLength(1);

    // Attaching a downloaded file replaces it instead of answering 409 (#768).
    const attached = await transferManualFile({
      draft,
      file: new File(["downloaded by the user"], "downloaded.3mf", { type: "model/3mf" }),
      transport: { ...transport, storage: memory() },
    });
    const now = (await pendingImports()).filter(
      (item) => item.source_url === draft.source.canonical_url,
    );
    expect(now).toEqual([expect.objectContaining({ id: attached.id, state: "review" })]);
    expect(attached.id).not.toBe(abandoned[0]?.id);
  });
});
