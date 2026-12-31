import { describe, expect, it, vi } from "vitest";
import {
  captureHistoryLabel,
  captureHistoryUrl,
  previousCaptures,
  rememberCapture,
} from "../source-history.ts";

it("does not restore history after a late read", async () => {
  const transfer = new AbortController();
  const storage = {
    async get() {
      transfer.abort();
      return {};
    },
    set: vi.fn(),
  };
  await rememberCapture(
    storage,
    { vault: "https://vault.test", itemId: 7, title: "Private model" },
    transfer.signal,
  );
  expect(storage.set).not.toHaveBeenCalled();
});

describe("previous publication captures", () => {
  it("queries only the source page without its tracking or profile fragment", async () => {
    let requested = "";
    const rows = await previousCaptures(
      "https://vault.test/",
      "test-device",
      "https://makerworld.com/es/models/1-part?from=test#profileId-2",
      async (url) => {
        requested = String(url);
        return Response.json([{ id: 1, state: "completed", completion: "partial" }]);
      },
    );
    expect(new URL(requested).searchParams.get("source_url")).toBe(
      "https://makerworld.com/es/models/1-part",
    );
    expect(captureHistoryLabel(rows[0])).toBe("Partially imported");
  });
  it("reads the Multipart Model an import made and drops an invalid one", async () => {
    const row = { id: 1, state: "completed", completion: "complete", resulting_model_id: 4 };
    const rows = await previousCaptures(
      "https://vault.test",
      "test-device",
      "https://makerworld.com/models/1-part",
      async () =>
        Response.json([
          { ...row, resulting_multipart_model_id: 8 },
          { ...row, resulting_multipart_model_id: "8/../admin" },
        ]),
    );
    expect(rows).toEqual([{ ...row, resulting_multipart_model_id: 8 }, row]);
  });
  it.each([
    ["the Multipart Model", "complete", 8, "/multipart-models/8"],
    ["the Model when nothing was grouped", "complete", null, "/models/4"],
    ["the review of a partial import", "partial", 8, "/inbox/1"],
  ] as const)("opens %s", (_label, completion, multipart, path) => {
    expect(
      captureHistoryUrl("https://vault.test", {
        id: 1,
        state: "completed",
        completion,
        resulting_model_id: 4,
        resulting_multipart_model_id: multipart,
      }),
    ).toBe(`https://vault.test${path}`);
  });
  it("does not present an unavailable query as no duplicates", async () => {
    await expect(
      previousCaptures(
        "https://vault.test",
        "test-device",
        "https://makerworld.com/models/1-part",
        async () => new Response(null, { status: 403 }),
      ),
    ).rejects.toThrow("unavailable");
  });
  it("rejects malformed result identities", async () => {
    await expect(
      previousCaptures(
        "https://vault.test",
        "test-device",
        "https://makerworld.com/models/1-part",
        async () => Response.json([{ id: -1, state: "completed", completion: "complete" }]),
      ),
    ).rejects.toThrow("Invalid");
  });
});
