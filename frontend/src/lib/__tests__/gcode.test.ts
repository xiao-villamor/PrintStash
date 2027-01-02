/** Geometry reflects machine coordinates, extrusion deltas and circular interpolation. */
// @vitest-environment node
import * as fc from "fast-check";
import { describe, expect, it } from "vitest";
import { holds } from "@/test-support/properties";
import { parseGcode } from "../gcode";
import { TEST_HEIGHT_RAMP } from "@/test-support/toolpath";

const coordinate = fc.integer({ min: -20, max: 20 }).map((tenths) => String(tenths / 10));
const linearMove = fc
  .record(
    { X: coordinate, Y: coordinate, Z: coordinate, E: fc.constantFrom("1", "-1") },
    { requiredKeys: [] },
  )
  .map((axes) => `G1 ${Object.entries(axes).flat().join("")}`);
const command = fc.oneof(
  { weight: 6, arbitrary: linearMove },
  { weight: 1, arbitrary: fc.constantFrom("G20", "G21", "G90", "G91", "G92", "M82", "M83") },
);

const STARTUP = [
  "; total layer number: 2",
  "M83",
  "; FEATURE: Custom",
  "G1 X1 Z.2 E1",
  "G1 X2 Z.3 E1",
  "G1 X3 Z.2 E1",
].join("\n");
const FIRST = "; CHANGE_LAYER\n; Z_HEIGHT: 0.2\n; FEATURE: Brim\nG1 X4 Z.2 E1";
const SECOND = "; CHANGE_LAYER\n; Z_HEIGHT: 0.4\n; FEATURE: Outer wall\nG1 X5 Z.4 E1";
const ORCA = [STARTUP, FIRST, SECOND].join("\n");

describe("Orca startup extrusion", () => {
  it("indexes every custom startup vertex with the first Orca layer", () => {
    const result = parseGcode(ORCA, TEST_HEIGHT_RAMP);
    const physical = parseGcode(ORCA.replaceAll("; CHANGE_LAYER", ""), TEST_HEIGHT_RAMP);

    expect(result.layerRanges).toEqual([
      { z: 0.2, vertexStart: 0, vertexCount: 8 },
      { z: 0.4, vertexStart: 8, vertexCount: 2 },
    ]);
    expect(Array.from(result.cumulativeVertices)).toEqual([0, 8, 10]);
    expect(result.extrudePositions).toEqual(physical.extrudePositions);
    expect(result.extrudeFeatures).toEqual(physical.extrudeFeatures);
    expect(result.extrudeColors).toEqual(physical.extrudeColors);
  });

  it("starts the slider at the model height after a distinct Klipper purge", () => {
    const source = [
      "; total layer number: 1",
      ";TYPE:Custom",
      "G1 X1 Z.15 E1",
      ";LAYER_CHANGE",
      ";Z:0.2",
      ";TYPE:Skirt",
      "G1 Z.6",
      "G1 Z.2",
      "G1 X2 E2",
      "; total layers count = 1",
    ].join("\r\n");
    const result = parseGcode(source, TEST_HEIGHT_RAMP);

    expect(result.layerRanges).toEqual([{ z: 0.2, vertexStart: 0, vertexCount: 4 }]);
    expect(Array.from(result.cumulativeVertices)).toEqual([0, 4]);
  });

  it.each([
    ["no count", ORCA.replace("; total layer number: 2", "")],
    ["invalid count", ORCA.replace("number: 2", "number: two")],
    ["mismatched count", ORCA.replace("number: 2", "number: 3")],
    ["conflicting counts", `${ORCA}\n; total layer number: 3`],
    ["malformed footer", `${ORCA}\n; total layers count = 2.5`],
    ["invalid marker", ORCA.replace("; CHANGE_LAYER", "; CHANGE_LAYER ?")],
    ["extra malformed marker", `${ORCA}\n; CHANGE_LAYER ?`],
    ["no custom feature", ORCA.replace("; FEATURE: Custom", "")],
    ["earlier object feature", ORCA.replace("Custom", "Inner wall")],
    ["unknown feature", ORCA.replace("Custom", "Unrecognised")],
    ["late custom feature", ORCA.replace("; FEATURE: Custom", "G1 X.1 Z.2 E1\n; FEATURE: Custom")],
    ["no first model feature", ORCA.replace("; FEATURE: Brim", "")],
    ["late first model feature", ORCA.replace("; FEATURE: Brim", "G1 X3.5 E1\n; FEATURE: Brim")],
    ["contradictory height", ORCA.replace("Z_HEIGHT: 0.4", "Z_HEIGHT: 0.3")],
    ["unreadable height", ORCA.replace("Z_HEIGHT: 0.2", "Z_HEIGHT: ?")],
    ["malformed height", ORCA.replace("Z_HEIGHT: 0.2", "Z_HEIGHT 0.2")],
  ])("keeps physical layers for uncertain startup metadata (%s)", (_, source) => {
    const result = parseGcode(source, TEST_HEIGHT_RAMP);
    expect(result.layerRanges.map((range) => range.z)).toEqual([0.2, 0.3, 0.2, 0.4]);
    expect(result.cumulativeVertices.at(-1)).toBe(result.extrudePositions.length / 3);
  });

  it.each([
    ["empty first", FIRST.replace("G1 X4 Z.2 E1", ""), SECOND],
    ["empty last", `${FIRST}\nG1 X5 Z.4 E1`, SECOND.replace("G1 X5 Z.4 E1", "")],
    ["early", FIRST, SECOND.replace("G1 X5", "G1 X4.5 E1\nG1 X5")],
    ["late", `${FIRST}\nG1 X4.5 Z.4 E1`, SECOND],
  ])(
    "keeps physical layers when a marker misses its extrusion boundary (%s)",
    (_, first, second) => {
      const result = parseGcode([STARTUP, first, second].join("\n"), TEST_HEIGHT_RAMP);
      expect(result.layerRanges.map((range) => range.z)).toEqual([0.2, 0.3, 0.2, 0.4]);
    },
  );

  it.each([
    ["retraction", "G1 E-.3"],
    ["relative", "G1 E-.3\nG1 Z.6 E.3"],
    ["T7 recovery", "T7\nG1 E-.3\nG1 Z.6 E.3"],
    ["T7 reselected", "T7\nG1 E-.3\nT1\nG1 E.3\nT7\nG1 Z.6 E.3"],
    ["Marlin absolute", "; gcode_flavor = marlin\nG90\nG92 E5\nG1 E4.7\nG1 Z.6 E5"],
    [
      "explicit Marlin profile",
      ";FLAVOR:Klipper\r\n; gcode_flavor = marlin2\r\nG90\nG92 E5\nG1 E4.7\nG1 Z.6 E5",
    ],
    [
      "Marlin profile before Klipper header",
      "; gcode_flavor = marlin2\n;FLAVOR:Klipper\nG90\nG92 E5\nG1 E4.7\nG1 Z.6 E5",
    ],
    ["Marlin relative", ";FLAVOR:Marlin\nM82\nG91\nG92 E-.3\nG1 E-.6\nG1 Z.2 E.6"],
    ["absolute", "M82\nG92 E5\nG1 E4.7\nG1 Z.6 E5"],
    ["reset", "G1 E-.3\nG92 E0\nM82\nG1 Z.6 E.3"],
    ["partial recovery", "G1 E-.3\nG1 E.15\nG1 Z.6 E.15"],
    ["return to slot", "T0\nG1 E-.3\nT1\nG1 E.3\nT0\nG1 Z.6 E.3"],
  ])("groups startup moves when the last marker has only travel (%s)", (_, recovery) => {
    const source = [
      ORCA.replace("number: 2", "number: 3"),
      "; CHANGE_LAYER",
      "; Z_HEIGHT: 0.6",
      recovery,
      "G0 Z1.2",
      "; FEATURE: Custom",
    ].join("\n");
    const result = parseGcode(source, TEST_HEIGHT_RAMP);
    const printed = parseGcode(ORCA, TEST_HEIGHT_RAMP);

    expect(result.declaredLayers).toBe(3);
    expect(result.totalLayers).toBe(2);
    expect(result.layerRanges).toEqual(printed.layerRanges);
    expect(result.cumulativeVertices).toEqual(printed.cumulativeVertices);
    expect(result.extrudePositions).toEqual(printed.extrudePositions);
  });

  it.each([
    ["missing", ""],
    ["invalid", "; Z_HEIGHT: ?"],
    ["lower", "; Z_HEIGHT: 0.3"],
    ["same", "; Z_HEIGHT: 0.4"],
    ["duplicate", "; Z_HEIGHT: 0.6\n; Z_HEIGHT: 0.6"],
  ])("keeps physical ranges for an ambiguous empty last marker (%s)", (_, height) => {
    const source = [ORCA.replace("number: 2", "number: 3"), "; CHANGE_LAYER", height, "G0 Z1"].join(
      "\n",
    );

    const result = parseGcode(source, TEST_HEIGHT_RAMP);

    expect(result.layerRanges.map((range) => range.z)).toEqual([0.2, 0.3, 0.2, 0.4]);
    expect(result.cumulativeVertices.at(-1)).toBe(result.extrudePositions.length / 3);
  });

  it("preserves an ironing pass above a declared layer", () => {
    const source = `${ORCA}\n; FEATURE: Ironing\nG1 X6 Z.42 E1`;
    const result = parseGcode(source, TEST_HEIGHT_RAMP);
    expect(result.layerRanges.map((range) => range.z)).toEqual([0.2, 0.3, 0.2, 0.4, 0.42]);
  });
});

describe("Toolpath geometry", () => {
  it("puts every extruded vertex of any program on a layer", async () => {
    await holds(
      fc.property(fc.array(command, { maxLength: 12 }), (program) => {
        const result = parseGcode(["M83", ...program].join("\n"), TEST_HEIGHT_RAMP);

        expect(result.cumulativeVertices.at(-1)).toBe(result.extrudePositions.length / 3);
      }),
    );
  });

  it.each([
    [";LAYER_COUNT:25", 25],
    ["; total layer number: 25", 25],
    ["; total layers count = 25", 25],
    ["; layer_height = 0.2", null],
  ])("keeps the declared layer count apart from the calculated one: %s", (line, declared) => {
    const result = parseGcode(
      [line, "M83", "G1 Z0.2", "G1 X1 E1", "G1 Z0.4", "G1 X2 E1"].join("\n"),
      TEST_HEIGHT_RAMP,
    );
    expect([result.totalLayers, result.declaredLayers]).toEqual([2, declared]);
  });

  it("keeps a layer printed below the bed's zero", () => {
    const result = parseGcode(
      "M83\nG1 Z-0.05\nG1 X10 E1\nG1 Y10 E1\nG1 Z0.15\nG1 X0 E1",
      TEST_HEIGHT_RAMP,
    );

    expect(result.layerRanges.map((layer) => layer.vertexCount)).toEqual([4, 2]);
  });

  it("previews arc-heavy builds at every printable layer", () => {
    const layers = Array.from(
      { length: 750 },
      (_, index) => `G1 Z${(index + 1) * 0.2}\nG2 I-100 E1\nG2 I-100 E1`,
    );

    const result = parseGcode(`G1 X100\nM83\n${layers.join("\n")}`, TEST_HEIGHT_RAMP);

    expect(result.totalLayers).toBe(750);
    expect(result.layerRanges.every((layer) => layer.vertexCount > 0)).toBe(true);
    expect(result.bounds.sizeX).toBeCloseTo(200, 1);
    expect(result.bounds.sizeY).toBeCloseTo(200, 1);
    expect(result.bounds.sizeZ).toBeCloseTo(149.8);
  });

  // Coverage instrumentation adds overhead to this million-line input.
  it("previews more than one million linear moves", { timeout: 20_000 }, () => {
    const count = 1_000_001;

    const result = parseGcode(`G91\nM83\n${"G1 X.001 E.001\n".repeat(count)}`, TEST_HEIGHT_RAMP);

    expect(result.extrudePositions).toHaveLength(count * 6);
    expect(result.totalLayers).toBe(1);
    expect(result.bounds.sizeX).toBeCloseTo(count * 0.001, 4);
    expect(result.cumulativeVertices.at(-1)).toBe(count * 2);
  });

  it.each([16383, 16384, 16385, 32769])(
    "preserves geometry across storage chunks (%s moves)",
    (count) => {
      const result = parseGcode(
        `G91\nM83\n${"G1 X1 E1\nG1 Y1\n".repeat(count)}G1 Z1\nG1 X1 E1`,
        TEST_HEIGHT_RAMP,
      );

      expect(result.extrudePositions).toHaveLength((count + 1) * 6);
      expect(result.travelPositions).toHaveLength((count + 1) * 6);
      expect(Array.from(result.extrudePositions.filter((_, index) => index % 6 === 0))).toEqual(
        Array.from({ length: count + 1 }, (_, index) => index - (count + 1) / 2),
      );
      expect(Array.from(result.travelPositions.filter((_, index) => index % 6 === 0))).toEqual(
        Array.from(
          { length: count + 1 },
          (_, index) => Math.min(index + 1, count) - (count + 1) / 2,
        ),
      );
      expect(Array.from(result.extrudePositions.slice(-6))).toEqual([
        (count - 1) / 2,
        0.5,
        -count / 2,
        (count + 1) / 2,
        0.5,
        -count / 2,
      ]);
      expect(Array.from(result.travelPositions.slice(-6))).toEqual([
        (count - 1) / 2,
        -0.5,
        -count / 2,
        (count - 1) / 2,
        0.5,
        -count / 2,
      ]);
      expect(result.layerRanges).toEqual([
        { z: 0, vertexStart: 0, vertexCount: count * 2 },
        { z: 1, vertexStart: count * 2, vertexCount: 2 },
      ]);
      expect(Array.from(result.cumulativeVertices)).toEqual([0, count * 2, (count + 1) * 2]);
    },
  );

  it("includes a full-circle extrusion in its printable layer", () => {
    const result = parseGcode("G1 X10 Z.2\nG2 I-10 J0 E1", TEST_HEIGHT_RAMP);
    expect(result.layerRanges).toHaveLength(1);
    expect(result.layerRanges[0].z).toBe(0.2);
    expect(result.layerRanges[0].vertexCount).toBe(result.extrudePositions.length / 3);
    expect(result.layerRanges[0].vertexCount).toBeGreaterThan(4);
  });
  it.each([
    ["surplus", "G1 Z.6 E.4"],
    ["Klipper absolute positioning", "; gcode_flavor = klipper\nG90\nG92 E5\nG1 E4.7\nG1 Z.6 E5"],
    [
      "Marlin header with Klipper profile",
      ";FLAVOR:Marlin\n; gcode_flavor = klipper\nG90\nG92 E5\nG1 E4.7\nG1 Z.6 E5",
    ],
    [
      "Klipper profile before Marlin header",
      "; gcode_flavor = klipper\n;FLAVOR:Marlin\nG90\nG92 E5\nG1 E4.7\nG1 Z.6 E5",
    ],
    [
      "Klipper profile at the end",
      ";FLAVOR:Marlin\nG90\nG92 E5\nG1 E4.7\nG1 Z.6 E5\n; gcode_flavor = klipper",
    ],
    ["unknown dialect", "G90\nG92 E5\nG1 E4.7\nG1 Z.6 E5"],
    ["moving in XY", "G1 X12 Z.6 E.3"],
    ["new tool", "T1\nG1 Z.6 E.3"],
    ["already recovered", "G1 E.3\nG1 Z.6 E.3"],
  ])("retains deposition after a retraction (%s)", (_, command) => {
    const source = ["M83", "T0", "G1 X10 Z.2 E1", "G1 E-.3", command].join("\n");
    const result = parseGcode(source, TEST_HEIGHT_RAMP, undefined, true);
    expect(result.layerRanges.map((range) => range.z)).toEqual([0.2, 0.6]);
    expect(result.extrudePositions).toHaveLength(12);
  });

  it("ignores travel lifts when defining printable layers", () => {
    const result = parseGcode(
      "G1 Z5\nG1 Z.2\nG1 X10 E1\nG1 Z1\nG1 X20\nG1 Z.2\nG1 X30 E2\nG1 Z.4\nG1 X40 E3",
      TEST_HEIGHT_RAMP,
    );
    expect(result.layerRanges.map((layer) => layer.z)).toEqual([0.2, 0.4]);
    expect(result.layerRanges.map((layer) => layer.vertexCount)).toEqual([4, 2]);
    expect(result.cumulativeVertices.at(-1)).toBe(result.extrudePositions.length / 3);
  });
  it("keeps physical coordinates continuous after G92", () => {
    const result = parseGcode("G1 X10 Z.2\nG1 X20 E1\nG92 X0 E0\nG1 X10 E1", TEST_HEIGHT_RAMP);
    expect(result.bounds.sizeX).toBe(20);
    const expected = [-10, 0, 0, 0, 0, 0, 0, 0, 0, 10, 0, 0];
    result.extrudePositions.forEach((value, index) =>
      expect(value).toBeCloseTo(expected[index], 6),
    );
  });
  it("uses the relative extrusion delta to classify a retraction", () => {
    const result = parseGcode("G1 X10 E10\nM83\nG1 X20 E-1", TEST_HEIGHT_RAMP);
    expect(result.extrudePositions.length).toBe(6);
    expect(result.travelPositions.length).toBe(6);
  });
  it("includes the start of an extrusion in its bounds", () => {
    expect(parseGcode("G1 X20 E1", TEST_HEIGHT_RAMP).bounds.sizeX).toBe(20);
  });
  it("parses compact G-code without spaces", () => {
    expect(parseGcode("G1X20Y10E1", TEST_HEIGHT_RAMP).bounds.sizeX).toBe(20);
  });
  it("tessellates a clockwise semicircle with relative I/J", () => {
    const result = parseGcode("G1 X10 Z.2\nG2 X-10 Y0 I-10 J0 E1", TEST_HEIGHT_RAMP);
    expect(result.extrudePositions.length).toBeGreaterThan(12);
    expect(result.bounds.sizeX).toBeCloseTo(20);
    expect(result.bounds.sizeY).toBeCloseTo(10, 1);
  });
  it("tessellates a counterclockwise radius arc", () => {
    const result = parseGcode("G1 X10 Z.2\nG3 X-10 Y0 R10 E1", TEST_HEIGHT_RAMP);
    expect(result.bounds.sizeX).toBeCloseTo(20);
    expect(result.bounds.sizeY).toBeCloseTo(10, 1);
  });
  it("rejects an impossible radius rather than drawing a false line", () => {
    expect(() => parseGcode("G1 X10\nG2 X-10 R1 E1", TEST_HEIGHT_RAMP)).toThrow(
      "toolpath_invalid_arc",
    );
  });
  it("enforces a combined segment limit", () => {
    expect(() => parseGcode("G1 X1\nG1 X2 E1", TEST_HEIGHT_RAMP, 1)).toThrow(
      "toolpath_segment_limit",
    );
  });
  it("returns physical bounds after switching from relative to absolute positioning", () => {
    const result = parseGcode("G91\nG1 X10 E1\nG1 X5 E2\nG90\nG1 X20 E3", TEST_HEIGHT_RAMP);

    expect(result.bounds.sizeX).toBe(20);
  });
  it("classifies retraction after returning to absolute extrusion", () => {
    const result = parseGcode("G1 X10 E10\nM83\nG1 X20 E1\nM82\nG1 X30 E5", TEST_HEIGHT_RAMP);

    expect(result.extrudePositions).toHaveLength(12);
    expect(result.travelPositions).toHaveLength(6);
  });
  it("converts inch moves before returning to millimetres", () => {
    const result = parseGcode("G20\nG1 X1 E1\nG21\nG1 X50.8 E30", TEST_HEIGHT_RAMP);

    expect(result.bounds.sizeX).toBeCloseTo(50.8);
  });
  it.each([
    { label: "absolute", mode: "G90.1", center: "I0 J0" },
    { label: "relative", mode: "G90.1\nG91.1", center: "I-10 J0" },
  ])("uses $label arc centers", ({ mode, center }) => {
    const result = parseGcode(`G1 X10\n${mode}\nG3 X-10 ${center} E1`, TEST_HEIGHT_RAMP);

    expect(result.bounds.sizeX).toBeCloseTo(20);
    expect(result.bounds.sizeY).toBeCloseTo(10, 1);
  });
  it.each([
    { label: "XY", program: "G17\nG1 X10\nG2 X-10 I-10 E1", width: "sizeX", height: "sizeY" },
    { label: "XZ", program: "G18\nG1 X10\nG2 X-10 I-10 E1", width: "sizeX", height: "sizeZ" },
    { label: "YZ", program: "G19\nG1 Y10\nG2 Y-10 J-10 E1", width: "sizeY", height: "sizeZ" },
  ] as const)("interpolates arcs in the $label plane", ({ program, width, height }) => {
    const result = parseGcode(program, TEST_HEIGHT_RAMP);

    expect(result.bounds[width]).toBeCloseTo(20);
    expect(result.bounds[height]).toBeCloseTo(10, 1);
  });
  it("resets every logical axis when G92 has no coordinates", () => {
    const result = parseGcode("G1 X10 Y10 Z10 E1\nG92\nG1 X5 Y5 Z5 E1", TEST_HEIGHT_RAMP);

    expect(result.bounds).toMatchObject({ sizeX: 15, sizeY: 15, sizeZ: 15, maxDim: 15 });
  });
  it("rejects coordinates outside finite numeric range", () => {
    expect(() => parseGcode(`G1 X${"9".repeat(400)} E1`, TEST_HEIGHT_RAMP)).toThrow(
      "toolpath_invalid_coordinate",
    );
  });
});
