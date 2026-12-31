/** Export requests carry the exact selection, and the file is saved under the name of the set. */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  createMultipartExport,
  downloadMultipartExport,
  getMultipartExportOptions,
  planMultipartExport,
} from "../multipart-exports";
import { expectRequest, fetchMock, lastBody } from "./_wire";
import { watchDownloads } from "@/test-support/downloads";
import { json } from "@/test-support/render";

const LAYOUT = {
  parts: [{ part_id: 3, file_id: 9, quantity: 2 }],
  bed_width_mm: 250,
  bed_depth_mm: 210,
  spacing_mm: 4,
};

beforeEach(() => {
  vi.stubGlobal("fetch", fetchMock);
  fetchMock.mockReset();
  fetchMock.mockImplementation(async () => json({}));
});
afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("Multipart export wire contract", () => {
  it("reads what the set can export", async () => {
    await getMultipartExportOptions(7);
    expectRequest("/api/v1/multipart-models/7/export");
  });
  it("plans the selection without starting work", async () => {
    await planMultipartExport(7, LAYOUT);
    expectRequest("/api/v1/multipart-models/7/export/plan", "POST");
    expect(lastBody()).toEqual(LAYOUT);
  });
  it("starts the export of the same selection", async () => {
    await createMultipartExport(7, LAYOUT);
    expectRequest("/api/v1/multipart-models/7/export", "POST");
    expect(lastBody()).toEqual(LAYOUT);
  });
  it("saves the file under its name", async () => {
    const saved = watchDownloads();
    fetchMock.mockImplementation(async () => new Response("3mf"));
    await downloadMultipartExport("abc", "Lunar rover.3mf");
    expectRequest("/api/v1/multipart-exports/abc/file");
    expect(saved.map(({ name }) => name)).toEqual(["Lunar rover.3mf"]);
  });
});
