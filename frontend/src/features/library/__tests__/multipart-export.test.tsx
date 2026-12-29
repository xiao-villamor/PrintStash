/**
 * What an export asks for is decided here, before any request: which parts, how
 * many copies and on what bed. A quantity or a bed that reads as something else
 * than the person typed would print the wrong set, so unusable text stops the
 * request instead of being corrected. The last bed is a browser preference: it is
 * offered again, and stored text that is no longer usable is ignored.
 */
import { act, renderHook } from "@testing-library/react";
import type { ReactNode } from "react";
import { QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  bedOfPrinter,
  BED_RANGE,
  initialChoices,
  layoutRequest,
  parseLength,
  parseQuantity,
  startExport,
  useBedDraft,
  type BedDraft,
} from "@/features/library/multipart-export";
import { queryClient, queryKeys } from "@/lib/query-client";
import { listTasks, resetTasksForNewSetup } from "@/lib/task-center";
import { aPrinter } from "@/test-support/factories";
import { json } from "@/test-support/render";
import type { ExportPartRead } from "@/types/multipart-exports";

const BED: BedDraft = { printerId: null, width: "250", depth: "210", spacing: "4" };
const BED_KEY = "printstash:multipart-export-bed:v1";

function aPart(over: Partial<ExportPartRead> = {}): ExportPartRead {
  return {
    id: 1,
    name: "Wheel",
    quantity: 4,
    files: [
      { id: 11, model_name: "Wheel", filename: "wheel.stl", width_mm: 40, depth_mm: 40 },
      { id: 12, model_name: "Wide", filename: "wide.stl", width_mm: 40, depth_mm: 60 },
    ],
    reason: null,
    ...over,
  };
}

describe("initialChoices", () => {
  it("starts from every exportable part at the quantity of the set", () => {
    const refused = aPart({ id: 2, files: [], reason: "no_mesh" });

    expect([...initialChoices([aPart(), refused])]).toEqual([
      [1, { included: true, fileId: 11, quantity: "4" }],
    ]);
  });
});

describe("parseQuantity", () => {
  it.each([
    ["1", 1],
    ["1000", 1000],
    [" 7", 7],
  ])("reads %j as copies", (text, quantity) => {
    expect(parseQuantity(text)).toBe(quantity);
  });

  it.each(["", "0", "1001", "-1", "1.5", "2e2", "two"])("refuses %j", (text) => {
    expect(parseQuantity(text)).toBeNull();
  });
});

describe("parseLength", () => {
  it.each(["10", "5000", "220.5"])("accepts %s mm", (text) => {
    expect(parseLength(text, BED_RANGE)).toBe(Number(text));
  });

  it.each(["", "9.9", "5001", "wide"])("refuses %j", (text) => {
    expect(parseLength(text, BED_RANGE)).toBeNull();
  });
});

describe("layoutRequest", () => {
  it("sends only the included parts with their chosen file", () => {
    const choices = new Map([
      [1, { included: true, fileId: 12, quantity: "2" }],
      [2, { included: false, fileId: 21, quantity: "nonsense" }],
    ]);

    expect(layoutRequest(choices, BED)).toEqual({
      request: {
        parts: [{ part_id: 1, file_id: 12, quantity: 2 }],
        bed_width_mm: 250,
        bed_depth_mm: 210,
        spacing_mm: 4,
      },
    });
  });

  it.each([
    { problem: "no_parts", choice: { included: false }, bed: {} },
    { problem: "quantity", choice: { quantity: "0" }, bed: {} },
    { problem: "bed", choice: {}, bed: { width: "" } },
    { problem: "bed", choice: {}, bed: { depth: "5" } },
    { problem: "bed", choice: {}, bed: { spacing: "101" } },
  ])("stops at $problem for $choice $bed", ({ problem, choice, bed }) => {
    const choices = new Map([[1, { included: true, fileId: 11, quantity: "1", ...choice }]]);

    expect(layoutRequest(choices, { ...BED, ...bed })).toEqual({ problem });
  });
});

describe("useBedDraft", () => {
  function draft() {
    const wrapper = ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
    );
    return renderHook(() => useBedDraft(), { wrapper }).result;
  }

  beforeEach(() => {
    vi.stubGlobal(
      "fetch",
      vi.fn<typeof fetch>(async () => json([])),
    );
    queryClient.clear();
    queryClient.setDefaultOptions({ queries: { retry: false, staleTime: Infinity } });
    queryClient.setQueryData(queryKeys.printers, [
      aPrinter({ id: 1, name: "Mini", model_name: "Prusa MINI+", is_default: false }),
      aPrinter({ id: 2, name: "Unknown", model_name: "Home built", is_default: false }),
      aPrinter({ id: 3, name: "Main", model_name: "Voron 2.4 300", is_default: true }),
    ]);
  });

  afterEach(() => {
    queryClient.clear();
    vi.unstubAllGlobals();
  });

  it("offers the printers whose bed is known, starting with the default one", () => {
    const { bed, known } = draft().current;

    expect(known.map(({ name }) => name)).toEqual(["Main", "Mini"]);
    expect(bed).toEqual({ printerId: 3, width: "300", depth: "300", spacing: "4" });
  });

  it("starts from the last bed used in this browser", () => {
    localStorage.setItem(BED_KEY, JSON.stringify({ ...BED, spacing: "6" }));

    expect(draft().current.bed).toEqual({ ...BED, spacing: "6" });
  });

  it.each([
    ["damaged text", "{"],
    ["a bed out of range", JSON.stringify({ ...BED, width: "1" })],
    ["another shape", JSON.stringify({ width: 250 })],
    ["nothing", "null"],
  ])("ignores %s in storage", (_label, stored) => {
    localStorage.setItem(BED_KEY, stored);

    expect(draft().current.bed.printerId).toBe(3);
  });

  it("asks for a size when no printer bed is known", () => {
    queryClient.setQueryData(queryKeys.printers, []);

    expect(draft().current.bed).toEqual({ printerId: null, width: "", depth: "", spacing: "4" });
  });

  it("keeps what was typed over the remembered bed", () => {
    localStorage.setItem(BED_KEY, JSON.stringify(BED));
    const result = draft();
    act(() => result.current.setBed({ ...BED, width: "400" }));

    expect(result.current.bed.width).toBe("400");
  });
});

describe("bedOfPrinter", () => {
  it("takes the size of the printer without changing the spacing", () => {
    const known = { printerId: 5, name: "Main", size: { x: 256, y: 200 } };

    expect(bedOfPrinter(known, "7")).toEqual({
      printerId: 5,
      width: "256",
      depth: "200",
      spacing: "7",
    });
  });
});

describe("startExport", () => {
  const layout = {
    parts: [{ part_id: 1, file_id: 11, quantity: 1 }],
    bed_width_mm: 250,
    bed_depth_mm: 210,
    spacing_mm: 4,
  };

  function answer(response: Response) {
    const fetchMock = vi.fn<typeof fetch>(async (input) =>
      String(input).endsWith("/export") ? response.clone() : json([]),
    );
    vi.stubGlobal("fetch", fetchMock);
  }

  afterEach(() => {
    resetTasksForNewSetup();
    vi.unstubAllGlobals();
  });

  it("follows the accepted Job under the name of the set", async () => {
    answer(json({ job_id: "export-1", state: "queued", message: "" }, 202));

    await expect(startExport({ id: 7, name: "Rover" }, layout, BED)).resolves.toBe("export-1");
    expect(listTasks()).toMatchObject([{ jobId: "export-1", title: "Export Rover" }]);
    expect(JSON.parse(localStorage.getItem(BED_KEY) ?? "null")).toEqual(BED);
  });

  it("leaves no trace of a refused export", async () => {
    answer(json({ detail: "multipart_export_file_unavailable" }, 409));

    await expect(startExport({ id: 7, name: "Rover" }, layout, BED)).rejects.toMatchObject({
      code: "multipart_export_file_unavailable",
    });
    expect(listTasks()).toEqual([]);
    expect(localStorage.getItem(BED_KEY)).toBeNull();
  });
});
