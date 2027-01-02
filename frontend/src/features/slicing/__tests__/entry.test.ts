/** Entering the slicer pins the original artifact, even after version changes. */
// @vitest-environment node
import { describe, it, expect } from "vitest";
import { aModel, aRevision } from "@/test-support/factories";
import { sliceHref, sliceSource, modelHref } from "../entry";

const file = aRevision({ id: 9, file_type: "stl", design_version_id: 4 });
const current = aRevision({ id: 21, file_type: "stl", design_version_id: 5 });
const model = aModel({ files: [file, current], active_design_version_id: 5 });

describe("sliceHref", () => {
  it("opens the displayed STL on its original design version", () => {
    const search = new URLSearchParams("tab=files&version=4&artifact=1");
    expect(sliceHref(file, search)).toBe("/models/1?tab=files&version=4&artifact=9&slice=1");
    expect(search.get("artifact")).toBe("1");
  });
});
describe("sliceSource", () => {
  it.each(["3mf", "step"] as const)("opens editable project formats", (file_type) => {
    const source = { ...file, file_type };
    expect(sliceSource({ ...model, files: [source] }, String(file.id))).toEqual(source);
  });
  it("pins the named source through a version change", () => {
    expect(sliceSource(model, "9")).toEqual(file);
    expect(sliceSource(model, null)).toEqual(current);
  });
  it.each([
    {
      label: "read access",
      snapshot: { ...model, effective_role: "view" as const },
      artifact: "9",
    },
    {
      label: "G-code-only project",
      snapshot: {
        ...model,
        files: [{ ...file, file_type: "3mf" as const, sliced_geometry: "gcode_only" as const }],
      },
      artifact: "9",
    },
    { label: "removed", snapshot: model, artifact: "10" },
    { label: "invalid", snapshot: model, artifact: "0x9" },
    { label: "other format", snapshot: aModel({ files: [aRevision()] }), artifact: "1" },
    {
      label: "ambiguous",
      snapshot: aModel({
        files: [current, { ...file, design_version_id: 5 }],
        active_design_version_id: 5,
      }),
      artifact: null,
    },
  ])("withholds slicing when the source is unavailable ($label)", ({ snapshot, artifact }) => {
    expect(sliceSource(snapshot, artifact)).toBeNull();
  });
});

describe("modelHref", () => {
  it("discards a one-time engine selection on navigation", () => {
    const proposals = new URLSearchParams(
      "slice=1&artifact=9&sliceEngine=browser&sliceProfile=bbl-x1c-0.4",
    );
    expect(modelHref(1, proposals)).toBe("/models/1?artifact=9");
    expect(sliceHref(file, proposals, "old")).toBe("/models/1?slice=1&artifact=9&sliceId=old");
    expect(sliceHref(file, proposals)).toBe("/models/1?slice=1&artifact=9");
  });
  it("opens the saved revision without an obsolete version selector", () => {
    const search = new URLSearchParams("slice=1&sliceId=job&artifact=9&version=4&revision=28");
    expect(modelHref(1, search, 51)).toBe("/models/1?tab=revisions&revision=51");
  });
  it("returns to the original file after editing", () => {
    const search = new URLSearchParams("tab=files&version=4&artifact=9&slice=1&sliceId=job");
    expect(modelHref(1, search)).toBe("/models/1?tab=files&version=4&artifact=9");
  });
});
