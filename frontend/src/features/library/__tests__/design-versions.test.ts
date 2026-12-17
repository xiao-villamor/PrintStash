/*
 * The design history is drawn from real ancestry, never from upload order.
 * A branch opens a lane, a merge closes one, and the selection a deep link
 * names survives only while that version exists.
 */
import { describe, expect, it } from "vitest";

import {
  layoutDesignGraph,
  requestedVersionNumber,
  selectedDesignVersion,
  versionFiles,
} from "@/features/library/design-versions";
import { cardRevisions } from "@/features/library/card-detail";
import { aModel, aRevision } from "@/test-support/factories";
import type { DesignVersionRead } from "@/types";

function aVersion(number: number, parents: number[] = [], over: Partial<DesignVersionRead> = {}) {
  return {
    id: number * 10,
    model_id: 1,
    number,
    label: null,
    notes: null,
    origin: "created",
    created_at: "2026-12-01T00:00:00Z",
    created_by: null,
    created_by_name: null,
    archived_at: null,
    is_active: false,
    parents: parents.map((parent) => ({ id: parent * 10, number: parent })),
    file_count: 1,
    gcode_count: 0,
    primary_file_id: null,
    recommended_file_id: null,
    prints: { completed: 0, failed: 0, last_printed_at: null },
    estimated_filament_g: null,
    estimated_time_s: null,
    dimensions: null,
    ...over,
  } satisfies DesignVersionRead;
}

describe("layoutDesignGraph", () => {
  it("keeps a linear history in one lane, newest first", () => {
    const graph = layoutDesignGraph([aVersion(1), aVersion(2, [1]), aVersion(3, [2])]);

    expect(graph.nodes.map((node) => [node.version.number, node.row, node.lane])).toEqual([
      [3, 0, 0],
      [2, 1, 0],
      [1, 2, 0],
    ]);
    expect(graph.lanes).toBe(1);
    expect(graph.edges.every((edge) => edge.fromLane === 0 && edge.toLane === 0)).toBe(true);
  });

  it("gives a branch its own lane until the merge", () => {
    // v3 and v4 branch from v2; v5 merges them; v6 continues from v5.
    const graph = layoutDesignGraph([
      aVersion(1),
      aVersion(2, [1]),
      aVersion(3, [2]),
      aVersion(4, [2]),
      aVersion(5, [3, 4]),
      aVersion(6, [5]),
    ]);
    const lane = (number: number) =>
      graph.nodes.find((node) => node.version.number === number)?.lane;

    expect(graph.lanes).toBe(2);
    expect([lane(6), lane(5), lane(3), lane(2), lane(1)]).toEqual([0, 0, 0, 0, 0]);
    expect(lane(4)).toBe(1);
    const merge = graph.edges.find((edge) => edge.merge);
    expect(merge).toMatchObject({ childRow: 1, parentRow: 2, fromLane: 0, viaLane: 1, toLane: 1 });
    // Both branches converge on v2.
    expect(graph.edges.filter((edge) => edge.parentRow === 4)).toHaveLength(2);
  });

  it("draws separate roots without inventing ancestry between them", () => {
    const graph = layoutDesignGraph([aVersion(1), aVersion(2)]);

    expect(graph.edges).toEqual([]);
    expect(graph.nodes.map((node) => node.lane)).toEqual([0, 0]);
  });

  it("skips a parent that is not among the given versions", () => {
    const graph = layoutDesignGraph([aVersion(5, [4])]);

    expect(graph.edges).toEqual([]);
  });
});

describe("version selection", () => {
  const versions = [aVersion(2, [1]), aVersion(1, [], { is_active: true })];

  it("reads only a positive whole number from the URL", () => {
    expect(requestedVersionNumber("2")).toBe(2);
    expect(requestedVersionNumber(null)).toBeNull();
    for (const value of ["0", "-1", "1.5", "two", "", "01"]) {
      expect(requestedVersionNumber(value)).toBeNull();
    }
  });

  it("defaults to the active version", () => {
    expect(selectedDesignVersion(versions, 10, null)?.number).toBe(1);
  });

  it("follows the requested version", () => {
    expect(selectedDesignVersion(versions, 10, 2)?.number).toBe(2);
  });

  it("falls back to the active version when the requested one does not exist", () => {
    expect(selectedDesignVersion(versions, 10, 9)?.number).toBe(1);
  });

  it("keeps each version's files apart", () => {
    const files = [
      aRevision({ id: 1, design_version_id: 10 }),
      aRevision({ id: 2, design_version_id: 20 }),
    ];

    expect(versionFiles(files, 20).map((file) => file.id)).toEqual([2]);
    expect(versionFiles(files, null)).toBe(files);
  });
});

describe("cardRevisions", () => {
  it("offers only the active version's G-code, never a newer version's", () => {
    const model = aModel({
      active_design_version_id: 10,
      files: [
        aRevision({ id: 1, version: 2, design_version_id: 10, is_recommended: true }),
        aRevision({ id: 2, version: 3, design_version_id: 20, is_recommended: true }),
      ],
    });

    expect(cardRevisions(model).map((file) => [file.id, file.is_recommended])).toEqual([[1, true]]);
  });
});
