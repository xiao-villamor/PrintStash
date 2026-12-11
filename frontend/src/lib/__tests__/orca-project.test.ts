import { describe, expect, it } from "vitest";
import { aRevision } from "@/test-support/factories";
import { editableProjectTarget } from "../orca-project";

describe("editableProjectTarget", () => {
  it("opens an external 3MF as its original project source", () => {
    const source = aRevision({ id: 11, file_type: "3mf", is_external: true });
    expect(editableProjectTarget(source, [source])).toEqual({ sourceId: 11, fileId: 11 });
  });
  it("prefers the latest internal saved version of an external source", () => {
    const source = aRevision({ id: 11, version: 1, file_type: "3mf", is_external: true });
    const first = aRevision({ id: 12, version: 2, file_type: "3mf", project_source_id: 11 });
    const latest = aRevision({ id: 13, version: 3, file_type: "3mf", project_source_id: 11 });
    expect(editableProjectTarget(source, [latest, source, first], true)).toEqual({
      sourceId: 11,
      fileId: 13,
    });
    expect(editableProjectTarget(first, [latest, source, first])).toEqual({
      sourceId: 11,
      fileId: 12,
    });
  });
  it("rejects a saved version whose original source is absent", () => {
    const saved = aRevision({ file_type: "3mf", project_source_id: 11 });
    expect(editableProjectTarget(saved, [saved])).toBeUndefined();
  });
  it("rejects sliced G-code from an external library", () => {
    const sliced = aRevision({ file_type: "gcode", is_external: true });
    expect(editableProjectTarget(sliced, [sliced])).toBeUndefined();
  });
});
