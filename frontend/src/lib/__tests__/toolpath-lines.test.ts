/** Extrusions draw as print-width tubes, and the legend and layer controls cull them on the GPU. */
// @vitest-environment node
import { describe, expect, it } from "vitest";
import { parseGcode } from "@/lib/gcode";
import { TEST_HEIGHT_RAMP } from "@/test-support/toolpath";
import { createToolpathLines, hiddenFeatureMask, toolpathLineWidth } from "@/lib/toolpath-lines";

const layers = (...heights: number[]) =>
  heights.map((z) => ({ z, vertexStart: 0, vertexCount: 0 }));

describe("toolpathLineWidth", () => {
  it("draws lines twice as wide as the usual layer height", () => {
    expect(toolpathLineWidth(layers(0.2, 0.4, 0.6, 0.8, 1.4))).toBeCloseTo(0.4);
  });

  it("stays within printable widths", () => {
    expect(toolpathLineWidth(layers(0, 0.05, 0.1))).toBe(0.25);
    expect(toolpathLineWidth(layers(0, 1, 2))).toBe(1);
  });

  it("falls back to a common nozzle width for a single layer", () => {
    expect(toolpathLineWidth(layers(0.2))).toBe(0.4);
  });
});

describe("hiddenFeatureMask", () => {
  it("sets one bit per hidden feature in legend order", () => {
    expect(hiddenFeatureMask([])).toBe(0);
    expect(hiddenFeatureMask(["outer_wall", "sparse_infill"])).toBe(0b100001);
  });
});

describe("createToolpathLines", () => {
  const gcode = [
    ";TYPE:External perimeter",
    "G1 X0 Y0 Z0.2 F600",
    "G1 X10 Y0 E1",
    ";TYPE:Internal infill",
    "G1 X10 Y10 E2",
    "G1 Z0.4",
    "G1 X0 Y10 E3",
  ].join("\n");

  function tallPrint() {
    const base = parseGcode(gcode, TEST_HEIGHT_RAMP);
    const count = 4099;
    const positions = new Float32Array(count * 6);
    positions.set([1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12], (count - 2) * 6);
    const colors = new Uint8Array(count * 8);
    colors.set([170, 86, 255, 255, 33, 117, 129, 255], (count - 2) * 8);
    const features = new Uint8Array(count * 2);
    features.set([2, 2, 4, 4], (count - 2) * 2);
    const slots = new Uint8Array(count);
    slots.set([3, 1], count - 2);
    return {
      ...base,
      extrudePositions: positions,
      extrudeColors: colors,
      extrudeFeatures: features,
      filaments: { slots, mask: 11 },
    };
  }

  it("binds only the requested layer on a large toolpath", () => {
    const data = tallPrint();
    const toolpath = createToolpathLines(data);
    const geometry = toolpath.lines.geometry;
    toolpath.showSegments(4097, 4099);
    expect(geometry.instanceCount).toBe(2);
    expect(geometry.getAttribute("instanceStart").getX(0)).toBe(1);
    expect(geometry.getAttribute("instanceEnd").getZ(1)).toBe(12);
    expect(geometry.getAttribute("instanceColorStart").getY(0)).toBeCloseTo(86 / 255);
    expect(geometry.getAttribute("instanceColorEnd").getX(0)).toBeCloseTo(33 / 255);
    expect(geometry.getAttribute("instanceFeature").getX(0)).toBe(2);
    expect(geometry.getAttribute("instanceFilament").getX(1)).toBe(1);
    expect(geometry.getAttribute("instanceStart").array).toBe(data.extrudePositions);
    expect(geometry.getAttribute("instanceFilament").array).toBe(data.filaments.slots);
    toolpath.dispose();
  });

  it("restores the original GPU bindings after inspecting one high layer", () => {
    const data = tallPrint();
    const toolpath = createToolpathLines(data);
    const geometry = toolpath.lines.geometry;
    const original = geometry.getAttribute("instanceStart");
    toolpath.showSegments(4098, 4100);
    expect(geometry.instanceCount).toBe(1);
    expect(geometry.getAttribute("instanceStart").getX(0)).toBe(7);
    toolpath.showSegments(4097, 4099);
    expect(geometry.getAttribute("instanceStart").getX(0)).toBe(1);
    toolpath.showSegments(4100, 4101);
    expect(geometry.instanceCount).toBe(0);
    toolpath.showSegments(0, 4099);
    expect(geometry.getAttribute("instanceStart")).toBe(original);
    expect(geometry.instanceCount).toBe(4099);
    toolpath.dispose();
  });

  it("gives each extrusion segment its own feature, with its colour", () => {
    const data = parseGcode(gcode, TEST_HEIGHT_RAMP);
    const { lines, dispose } = createToolpathLines(data);
    const geometry = lines.geometry;
    expect(geometry.getAttribute("instanceStart").count).toBe(3);
    expect(geometry.getAttribute("instanceFeature").count).toBe(3);
    const colour = geometry.getAttribute("instanceColorStart");
    expect(colour.count).toBe(3);
    expect(colour.normalized).toBe(true);
    expect([colour.getX(1), colour.getY(1), colour.getZ(1)]).toEqual(
      Array.from(data.extrudeColors.slice(8, 11), (channel) => channel / 255),
    );
    dispose();
  });

  it("restores the full draw after stepping through layers", () => {
    const data = parseGcode(gcode, TEST_HEIGHT_RAMP);
    const toolpath = createToolpathLines(data);
    const geometry = toolpath.lines.geometry;
    const firstLayerEnd = data.cumulativeVertices[1] / 2;
    const lastLayerEnd = data.cumulativeVertices[2] / 2;

    expect(geometry.instanceCount).toBe(3);
    toolpath.showSegments(0, firstLayerEnd);
    expect(geometry.instanceCount).toBe(2);
    toolpath.showSegments(firstLayerEnd, lastLayerEnd);
    expect(geometry.instanceCount).toBe(3);
    toolpath.showSegments(0, 0);
    expect(geometry.instanceCount).toBe(0);
    toolpath.showSegments(0, lastLayerEnd);
    expect(geometry.instanceCount).toBe(3);
    toolpath.dispose();
  });

  it("culls hidden features, with out-of-range layers, in the line shader", () => {
    const toolpath = createToolpathLines(parseGcode(gcode, TEST_HEIGHT_RAMP));
    const uniforms: Record<string, { value: unknown }> = {};
    const shader = {
      uniforms,
      vertexShader: "void main() {\n}",
      fragmentShader: "gl_FragColor = vec4( diffuseColor.rgb, alpha );",
    };
    // SAFETY: onBeforeCompile reads only the uniforms and shader sources set
    // above, and never the renderer.
    const compile = toolpath.lines.material.onBeforeCompile as (source: typeof shader) => void;
    compile(shader);
    toolpath.showSegments(1, 2);
    toolpath.hideFeatures(["sparse_infill"]);
    expect(shader.vertexShader).toContain("hiddenFeatures >> feature");
    expect(shader.fragmentShader).toContain("tubeNormal");
    expect(shader.uniforms.hiddenFeatures!.value).toBe(0b100000);
    expect(shader.uniforms.segmentRange!.value).toMatchObject({ x: 1, y: 2 });
    expect(toolpath.lines.geometry.instanceCount).toBe(2);
    toolpath.dispose();
  });

  it.each([
    [0, 1, 1],
    [1, 1, 0],
    [2, 1, 0],
    [-2, -1, 0],
    [-1, 2, 2],
    [1, 4, 3],
    [3, 4, 0],
    [0, 1.5, 2],
  ])("bounds the draw for [%s, %s)", (start, end, expected) => {
    const toolpath = createToolpathLines(parseGcode(gcode, TEST_HEIGHT_RAMP));

    toolpath.showSegments(start, end);

    expect(toolpath.lines.geometry.instanceCount).toBe(expected);
    toolpath.dispose();
  });

  it("keeps an empty toolpath empty", () => {
    const toolpath = createToolpathLines(parseGcode("", TEST_HEIGHT_RAMP));

    toolpath.showSegments(0, 1);

    expect(toolpath.lines.geometry.instanceCount).toBe(0);
    toolpath.dispose();
  });
});
