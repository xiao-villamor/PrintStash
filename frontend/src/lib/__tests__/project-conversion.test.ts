/** Converting an OrcaSlicer or Bambu Studio project waits for it and names refusals. */
// @vitest-environment node
import { describe, expect, it, vi } from "vitest";
import type { getDerivedBlob, getDerivedJson, saveBlob } from "@/lib/api/request";
import { ApiError } from "@/lib/errors";
import {
  convertedProjectFilename,
  downloadConvertedProject,
  slicerLink,
  type ConversionReview,
  type SlicerLink,
} from "../project-conversion";

const REVIEW: ConversionReview = {
  target: "bambu_studio",
  digest: "review-digest",
  report: { direction: "orca_to_bambu", properties: [] },
};

const ORIGINAL: SlicerLink = { url: "/api/v1/files/7/slicer/t/bracket.3mf", converted_for: null };
const CONVERTED: SlicerLink = {
  url: "/api/v1/files/7/slicer/t/project-conversion/bracket%20(Converted%20for%20Bambu%20Studio).3mf",
  converted_for: "bambu_studio",
};

function refusal(code: string): ApiError {
  return new ApiError(422, code, code);
}

function linkRequests(...answers: (SlicerLink | ConversionReview | null | Error)[]) {
  const fetch = vi.fn<typeof getDerivedJson<SlicerLink | ConversionReview>>();
  for (const answer of answers) {
    if (answer instanceof Error) fetch.mockRejectedValueOnce(answer);
    else if (answer === null) fetch.mockResolvedValueOnce({ ready: false });
    else fetch.mockResolvedValueOnce({ ready: true, value: answer });
  }
  const wait = vi.fn<(ms: number) => Promise<void>>().mockResolvedValue();
  let clock = 0;
  const now = vi.fn<() => number>(() => (clock += 1000));
  const onPreparing = vi.fn<() => void>();
  return { fetch, wait, now, onPreparing };
}

describe("convertedProjectFilename", () => {
  it("names the slicer the project was converted for", () => {
    expect(convertedProjectFilename("bracket v2.3mf", "bambu_studio")).toBe(
      "bracket v2 (Converted for Bambu Studio).3mf",
    );
    expect(convertedProjectFilename("shelf.3mf", "orca_slicer")).toBe(
      "shelf (Converted for OrcaSlicer).3mf",
    );
  });
});

describe("downloadConvertedProject", () => {
  it("saves the converted project once it is ready", async () => {
    const fetch = vi.fn<typeof getDerivedBlob>();
    fetch.mockResolvedValueOnce({ ready: false });
    fetch.mockResolvedValueOnce({ ready: true, blob: new Blob(["PK"]) });
    const save = vi.fn<typeof saveBlob>();
    const wait = vi.fn<(ms: number) => Promise<void>>().mockResolvedValue();

    const outcome = await downloadConvertedProject(7, "bracket.3mf", REVIEW, {
      fetch,
      save,
      wait,
    });

    expect(outcome).toEqual({ saved: true });
    expect(fetch).toHaveBeenCalledWith(
      "/api/v1/files/7/project-conversion?acknowledged_report=review-digest",
    );
    expect(save).toHaveBeenCalledWith(expect.any(Blob), "bracket (Converted for Bambu Studio).3mf");
  });

  it("explains a project it could not convert", async () => {
    const fetch = vi.fn<typeof getDerivedBlob>();
    fetch.mockRejectedValueOnce(refusal("sliced_project"));
    const save = vi.fn<typeof saveBlob>();

    const outcome = await downloadConvertedProject(7, "bracket.3mf", REVIEW, {
      fetch,
      save,
    });

    expect(outcome).toEqual({
      saved: false,
      message:
        "This project already holds sliced G-code, which can't be moved to another slicer. Download the original instead.",
    });
    expect(save).not.toHaveBeenCalled();
  });
});

describe("slicerLink", () => {
  it("asks for the original when no slicer is named", async () => {
    const io = linkRequests(ORIGINAL);

    const outcome = await slicerLink(7, null, io);

    expect(io.fetch).toHaveBeenCalledWith("/api/v1/files/7/slicer-url");
    expect(outcome).toEqual({ ready: true, link: ORIGINAL, waitedMs: 0 });
  });

  it("names the slicer so a foreign project can be converted", async () => {
    const io = linkRequests(ORIGINAL);

    await slicerLink(7, "bambu_studio", io);

    expect(io.fetch).toHaveBeenCalledWith("/api/v1/files/7/slicer-url?slicer=bambu_studio");
    expect(io.onPreparing).not.toHaveBeenCalled();
  });

  it("waits while the conversion is prepared", async () => {
    const io = linkRequests(null, null, CONVERTED);

    const outcome = await slicerLink(7, "bambu_studio", io);

    expect(outcome).toEqual({ ready: true, link: CONVERTED, waitedMs: 1000 });
    expect(io.onPreparing).toHaveBeenCalledTimes(1);
    expect(io.wait).toHaveBeenCalledTimes(2);
  });

  it("returns a review before asking for a handoff token bound to its digest", async () => {
    const initial = linkRequests(REVIEW);
    expect(await slicerLink(7, "bambu_studio", initial)).toEqual({ ready: true, review: REVIEW });

    const approved = linkRequests(CONVERTED);
    await slicerLink(7, "bambu_studio", { ...approved, acknowledgedReport: REVIEW.digest });

    expect(approved.fetch).toHaveBeenCalledWith(
      "/api/v1/files/7/slicer-url?slicer=bambu_studio&acknowledged_report=review-digest",
    );
  });

  it("explains a refused conversion", async () => {
    const io = linkRequests(refusal("unsupported_project_setting"));

    const outcome = await slicerLink(7, "bambu_studio", io);

    expect(outcome).toEqual({
      ready: false,
      message:
        "This project uses a setting that can't be translated safely, such as a per-object override or nozzles of different sizes. Download the original instead.",
    });
  });

  it("rejects on any other error", async () => {
    const failure = new ApiError(500, "boom", "boom");
    const io = linkRequests(failure);

    await expect(slicerLink(7, "bambu_studio", io)).rejects.toBe(failure);
  });
});
