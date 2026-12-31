/** Shipment transport fences review bodies and strips private validation echoes. */
import { afterEach, describe, expect, it, vi } from "vitest";
import { previewShipment, writeShipment } from "../shipments";

describe("shipment transport", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("omits JSON from an ordinary allocation preview", async () => {
    const fetch = vi
      .fn<typeof globalThis.fetch>()
      .mockResolvedValue(new Response(JSON.stringify({ id: 21, version: 3 })));
    vi.stubGlobal("fetch", fetch);

    await previewShipment(21, null, new AbortController().signal);

    expect(fetch).toHaveBeenCalledWith(
      "/api/v1/shipments/21/preview",
      expect.objectContaining({ method: "POST", cache: "no-store", body: undefined }),
    );
  });

  it("redacts private validation echoes while preserving the rejection status", async () => {
    const fetch = vi
      .fn<typeof globalThis.fetch>()
      .mockResolvedValue(
        new Response(JSON.stringify({ detail: [{ input: "private reference" }] }), { status: 422 }),
      );
    vi.stubGlobal("fetch", fetch);

    await expect(
      writeShipment(
        {
          kind: "edit",
          id: 21,
          key: "command-21",
          body: { version: 3, reference: "private reference" },
        },
        new AbortController().signal,
      ),
    ).rejects.toMatchObject({ status: 422, detail: "", code: "422" });
  });
});
