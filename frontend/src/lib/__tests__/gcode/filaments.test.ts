/** A generated plate's optional color legend follows extrusion commands without changing layer or feature data. */
// @vitest-environment node
import { describe, expect, it } from "vitest";
import { Color } from "three";
import { parseGcode } from "@/lib/gcode";
import { createToolpathLines } from "@/lib/toolpath-lines";
import { TEST_HEIGHT_RAMP } from "@/test-support/toolpath";

const preview = (gcode: string) => parseGcode(gcode, TEST_HEIGHT_RAMP, undefined, true);
const input = [
  "G90",
  "M83",
  "G1 Z0.2",
  "; FEATURE: Outer wall",
  "T0",
  "G1 X1 E1",
  "T1",
  "G1 Y2",
  "G1 Y4 E1",
  "N30 T2*34",
  "G1 X4 E1",
  " t3 ; fourth",
  "G1 Y2 E1",
].join("\n");

describe("Tool changes", () => {
  it("tracks standalone extruder commands on printed segments", () => {
    const data = preview(input);
    expect(data.filaments?.slots).toEqual(new Uint8Array([0, 1, 2, 3]));
    expect(data.filaments?.mask).toBe(0b1111);
    expect(data.extrudePositions.length).toBe(24);
    expect(data.features).toEqual(["outer_wall"]);
  });
  it("ignores auxiliary tool commands", () => {
    const controls = [
      "T1000",
      "T1100",
      "T255",
      "T-1",
      ";T0",
      "M104 S210 T0",
      "M620.1 E4 T0",
      "G1 X15 T1",
      "(T2)",
    ];
    const data = preview(["M83", "T3", "G1 X1 E1", ...controls, "G1 Y4 E2"].join("\n"));
    expect(data.filaments?.slots).toEqual(new Uint8Array([3, 3]));
    expect(data.filaments?.mask).toBe(0b1000);
  });
  it("propagates the active tool through arcs", () => {
    const data = preview("M83\nT1\nG1 X10 Y10\nG3 X20 Y10 I5 J0 E1\nT2\nG1 Y15 E1");
    const slots = data.filaments?.slots;
    expect(slots?.length).toBeGreaterThan(3);
    expect(slots?.length).toBe(data.extrudePositions.length / 6);
    expect(slots?.slice(0, -1).every((slot) => slot === 1)).toBe(true);
    expect(slots?.at(-1)).toBe(2);
  });
  it("avoids color allocation without a palette", () => {
    const standard = parseGcode(input, TEST_HEIGHT_RAMP);
    const { filaments, ...colored } = preview(input);
    expect(filaments).toBeDefined();
    expect(standard).not.toHaveProperty("filaments");
    expect(standard).toEqual(colored);
  });
  it("omits the palette for an unknown printing tool", () => {
    const data = preview("M83\n;TYPE:External perimeter\nT7\nG1 X10 E1\nT0\nG1 X20 E1");
    expect(data.filaments).toBeUndefined();
    expect(data.features).toEqual(["outer_wall"]);
    expect(data.extrudePositions.length).toBe(12);
  });
  it("keeps the extrusion limit with a palette", () => {
    expect(() => parseGcode(input, TEST_HEIGHT_RAMP, 2, true)).toThrow("toolpath_segment_limit");
  });
  it("preserves tool order through chunk boundaries", () => {
    const count = 32769;
    const data = preview("M83\nG91\nT2\n" + "G1 X1 E1\n".repeat(count) + "T3\nG1 X1 E1\n");
    expect(data.filaments?.slots.length).toBe(count + 1);
    expect(data.filaments?.slots.slice(0, -1).every((slot) => slot === 2)).toBe(true);
    expect(data.filaments?.slots.at(-1)).toBe(3);
  });
});

function shaderFor(toolpath: ReturnType<typeof createToolpathLines>) {
  const material = toolpath.lines.material;
  const uniforms: Record<string, { value: unknown }> = {};
  const shader = {
    uniforms,
    vertexShader: material.vertexShader,
    fragmentShader: material.fragmentShader,
  };
  // SAFETY: the line material hook reads only these shader strings and uniforms, never the renderer.
  const compile = material.onBeforeCompile as (source: typeof shader) => void;
  compile(shader);
  return shader;
}

describe("Toolpath color rendering", () => {
  it("binds assigned colors to the original extrusion geometry", () => {
    const data = preview(input);
    const lines = createToolpathLines(data);
    const shader = shaderFor(lines);
    const attribute = lines.lines.geometry.getAttribute("instanceFilament");
    expect(attribute.count).toBe(4);
    expect(attribute.array).toBe(data.filaments?.slots);
    const palette = ["#510BA4", "#321456", "#00FF98", "#DE2AC5"];
    lines.showFilaments(palette, 0b0100);
    lines.showSegments(1, 3);
    expect(shader.vertexShader).toContain("filamentColors[");
    expect(shader.vertexShader).toContain("hiddenFilaments >>");
    expect(shader.uniforms.useFilaments.value).toBe(true);
    expect(shader.uniforms.hiddenFilaments.value).toBe(0b0100);
    expect(shader.uniforms.filamentColors.value).toEqual(palette.map((hex) => new Color(hex)));
    expect(shader.uniforms.segmentRange.value).toMatchObject({ x: 1, y: 3 });
    lines.showFilaments(null, 0);
    expect(shader.uniforms.useFilaments.value).toBe(false);
    expect(lines.lines.geometry.getAttribute("instanceFilament")).toBe(attribute);
    lines.dispose();
  });
  it("retains the original shader without a palette", () => {
    const lines = createToolpathLines(parseGcode(input, TEST_HEIGHT_RAMP));
    const shader = shaderFor(lines);
    expect(lines.lines.geometry.hasAttribute("instanceFilament")).toBe(false);
    expect(shader.vertexShader).not.toContain("filamentColors");
    expect(shader.uniforms).not.toHaveProperty("hiddenFilaments");
    expect(shader.vertexShader).toContain("hiddenFeatures >> feature");
    lines.dispose();
  });
});
