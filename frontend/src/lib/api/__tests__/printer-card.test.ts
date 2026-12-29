/**
 * A file on the memory card is named in the query, never in the path, so a name can
 * not reach another folder. A deletion carries the tag of the listing it was decided on.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { deleteCardFile, downloadCardFile, downloadPrinterFile } from "@/lib/api/printer-card";
import { watchDownloads } from "@/test-support/downloads";

const fetchMock = vi.fn<typeof fetch>();

beforeEach(() => {
  fetchMock.mockReset();
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function sent() {
  const [url, init] = fetchMock.mock.calls[0]!;
  return { url: String(url), headers: new Headers(init?.headers), method: init?.method };
}

describe("deleteCardFile", () => {
  it("sends the tag of the listing", async () => {
    fetchMock.mockResolvedValue(new Response(null, { status: 204 }));

    await deleteCardFile(3, "timelapse", { name: "a&b #1.mp4", delete_etag: '"tag"' });

    expect(sent().method).toBe("DELETE");
    expect(sent().url).toContain("/api/v1/printers/3/card/timelapse?name=a%26b+%231.mp4");
    expect(sent().headers.get("If-Match")).toBe('"tag"');
  });

  it("refuses a tag that is no tag", async () => {
    await expect(deleteCardFile(3, "root", { name: "a.3mf", delete_etag: "*" })).rejects.toThrow(
      "Invalid card file ETag",
    );
    expect(fetchMock).not.toHaveBeenCalled();
  });
});

describe("downloadCardFile", () => {
  it("saves the file under its own name", async () => {
    const saved = watchDownloads();
    fetchMock.mockResolvedValue(new Response("frames"));

    await downloadCardFile(3, "timelapse", "video_1.mp4");

    expect(sent().url).toContain("/api/v1/printers/3/card/timelapse/content?name=video_1.mp4");
    expect(saved.map(({ name }) => name)).toEqual(["video_1.mp4"]);
  });
});

describe("downloadPrinterFile", () => {
  it("saves a print without its folder", async () => {
    const saved = watchDownloads();
    fetchMock.mockResolvedValue(new Response("project"));

    await downloadPrinterFile({ id: 8, printer_id: 3, remote_filename: "parts/a.gcode.3mf" });

    expect(sent().url).toContain("/api/v1/printers/3/files/8/content");
    expect(saved.map(({ name }) => name)).toEqual(["a.gcode.3mf"]);
  });
});
