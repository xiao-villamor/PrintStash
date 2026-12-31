/** A job goes by its Model, unless the printer started it or two of its files are listed. */
// @vitest-environment node
import { describe, expect, it } from "vitest";

import { jobsToTellApart, jobTitle, reportedTitle } from "@/lib/queue-job-name";
import { aPrintJob } from "@/test-support/factories";

const tray = aPrintJob({
  id: 1,
  file_id: 10,
  model_id: 5,
  model_name: "Tool tray",
  display_name: "tray_PLA.gcode",
  source: "vault",
});

describe("jobTitle", () => {
  it.each([
    ["its Model", tray, "Tool tray"],
    ["its file when the Model is hidden", { ...tray, model_name: null }, "tray_PLA.gcode"],
    ["what the printer said", { ...tray, source: "external" as const }, "tray_PLA.gcode"],
  ])("names a job by %s", (_, job, title) => {
    expect(jobTitle(job)).toBe(title);
  });
});

describe("jobsToTellApart", () => {
  it("finds the jobs of a Model with another file in the list", () => {
    const lid = { ...tray, id: 2, file_id: 11 };
    const other = { ...tray, id: 3, model_id: 6, file_id: 12 };
    expect(jobsToTellApart([tray, lid, other])).toEqual(new Set([1, 2]));
  });

  it.each([
    ["copies of one file", [tray, { ...tray, id: 2 }]],
    [
      "jobs that already show their file",
      [
        { ...tray, model_name: null },
        { ...tray, id: 2, file_id: 11, model_name: null },
      ],
    ],
    ["an empty list", []],
  ])("leaves %s alone", (_, jobs) => {
    expect(jobsToTellApart(jobs)).toEqual(new Set());
  });
});

describe("reportedTitle", () => {
  const listed = new Map([[1, tray]]);

  it.each([
    ["a listed job by its Model", 1, "tray_PLA.gcode", "Tool tray"],
    ["another print as the printer reports it", 1, "other.gcode", "other.gcode"],
    ["an unlisted job as the printer reports it", 9, "tray_PLA.gcode", "tray_PLA.gcode"],
    ["a print without a job as the printer reports it", null, "tray_PLA.gcode", "tray_PLA.gcode"],
  ])("names %s", (_, id, reported, title) => {
    expect(reportedTitle(listed, id, reported)).toBe(title);
  });
});
