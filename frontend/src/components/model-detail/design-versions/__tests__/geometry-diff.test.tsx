/*
 * The geometry view of Compare. It measures the paired parts in workers and
 * says what changed in millimetres at the chosen tolerance. A part on one
 * side only, or with identical geometry, is reported instead of measured.
 * Large parts wait to be asked for, a misplaced export is offered alignment,
 * and changing the tolerance never measures again.
 */
import "@testing-library/jest-dom/vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { BufferGeometry, Matrix4 } from "three";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/errors";
import type { GeometryDiffRequest } from "@/lib/geometry-diff-protocol";
import type { MeshSource } from "@/lib/use-mesh-source";
import { aRevision } from "@/test-support/factories";
import type { MeshReadings } from "@/lib/measured-mesh";
import { buffersReactWouldList, inProcessWorkers } from "@/test-support/geometry-diff";
import { boxSoup, bracketSoup, joinSoups, moveSoup } from "@/test-support/meshes";
import type { DesignVersionRead, FileRead } from "@/types";
import { GeometryDiffPanel, type MeshReaderProps } from "../geometry-diff";
import type { GeometryDiffViewerProps } from "../geometry-diff-viewer";

/** Each part's triangles, as the 3D preview's reads would deliver them. */
const meshes = new Map<number, MeshSource>();

function MeshReader({ file, children }: MeshReaderProps) {
  const source = meshes.get(file.id);
  if (!source) throw new Error(`No mesh for file ${file.id}`);
  return children(source);
}

/** Whether any corner reads beyond the tolerance outside (ochre) or inside (blue) the other mesh. */
function hues(readings: MeshReadings, tolerance: number, mirrored = false) {
  let outside = false;
  let inside = false;
  for (const value of readings.distances) {
    if (value > tolerance) outside = true;
    else if (value < -tolerance) inside = true;
  }
  // The reference reads the other way round: outside the new version is removed.
  const [blue, ochre] = mirrored ? [outside, inside] : [inside, outside];
  return `blue ${blue ? "some" : "none"}, ochre ${ochre ? "some" : "none"}`;
}

/** Every set of props the scene was drawn with, latest last. */
const drawn: GeometryDiffViewerProps[] = [];

// WebGL does not run in jsdom: the scene reports what it was asked to draw.
function Scene(props: GeometryDiffViewerProps) {
  drawn.push(props);
  const { deviations, tolerance, view } = props;
  const shell =
    view === "deviation" && props.showRemoved
      ? deviations.reference.at(tolerance).outsideCorners / 3
      : 0;
  return (
    <div
      role="img"
      aria-label="Deviation scene"
      data-view={view}
      data-placement={props.matrix ? "aligned" : "original"}
      data-removed={shell}
      data-colored={view === "overlay" ? "no" : "yes"}
      data-reference-hues={view === "split" ? hues(deviations.reference, tolerance, true) : "none"}
      data-compare-hues={hues(deviations.compare, tolerance)}
      data-names={`${props.names.reference} | ${props.names.compare}`}
    />
  );
}

function ready(id: number, positions: Float32Array<ArrayBuffer>): MeshSource {
  const url = `blob:part-${id}`;
  return {
    preview: { state: "ready", url },
    parsed: {
      state: "ready",
      url,
      format: "stl",
      geometry: new BufferGeometry(),
      triangles: { positions, normals: new Float32Array(positions.length) },
    },
    parseFailed: false,
  };
}

function version(number: number, over: Partial<DesignVersionRead> = {}): DesignVersionRead {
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
    is_active: number === 1,
    parents: [],
    file_count: 1,
    gcode_count: 0,
    primary_file_id: number * 100,
    recommended_file_id: null,
    prints: { completed: 0, failed: 0, last_printed_at: null },
    estimated_filament_g: null,
    estimated_time_s: null,
    dimensions: null,
    ...over,
  };
}

function part(id: number, name: string, versionNumber: number, over: Partial<FileRead> = {}) {
  return aRevision({
    id,
    original_filename: name,
    file_type: "stl",
    design_version_id: versionNumber * 10,
    size_bytes: 40_000,
    sha256: String(id).padStart(64, "0"),
    geometric_sha256: `geometry-${id}`,
    ...over,
  });
}

const v1 = version(1);
const v2 = version(2);
const bracket = bracketSoup();
const longer = joinSoups(bracket, boxSoup([0, 25, 0], [10, 29, 5]));

function show(files: FileRead[], log: GeometryDiffRequest["type"][] = []) {
  const workers = inProcessWorkers(log);
  render(
    <GeometryDiffPanel
      files={files}
      reference={v1}
      compare={v2}
      seams={{ createWorker: workers.factory, MeshReader, Scene }}
    />,
  );
  return workers;
}

async function figure(label: string) {
  const term = await screen.findByText(label, { selector: "dt" }, { timeout: 10_000 });
  return term.nextElementSibling;
}

const SCENE_TOKENS = {
  "--scene-deviation-same": "#d4d4d4",
  "--scene-deviation-added": "#a4742d",
  "--scene-deviation-removed": "#2d7eac",
  "--scene-overlay": "#2d7eac",
  "--scene-light-sky": "#ffffff",
  "--scene-light-ground": "#737373",
};

beforeEach(() => {
  for (const [name, value] of Object.entries(SCENE_TOKENS))
    document.documentElement.style.setProperty(name, value);
});

afterEach(() => {
  document.documentElement.removeAttribute("style");
  meshes.clear();
  drawn.length = 0;
});

// The real engine measures in process, a few seconds a pair on a busy runner.
describe("GeometryDiffPanel", { timeout: 20_000 }, () => {
  it("measures the paired parts in millimetres", async () => {
    meshes.set(100, ready(100, bracket));
    meshes.set(200, ready(200, longer));
    show([part(100, "bracket_v1.stl", 1), part(200, "bracket_v2.stl", 2)]);

    expect(await figure("Most added")).toHaveTextContent("+4 mm");
    expect(await figure("Most removed")).toHaveTextContent("—");
    expect(await figure("Volume")).toHaveTextContent("2.6 cm³ → 2.8 cm³");
    const scene = await screen.findByRole("img", { name: "Deviation scene" });
    expect(scene).toHaveAttribute("data-view", "deviation");
    expect(scene).toHaveAttribute("data-colored", "yes");
    expect(screen.getByRole("figure", { name: "Deviation scale" })).toHaveTextContent(
      /Removed.*Unchanged.*Added/,
    );
  });

  it("reads removed material from the reference side", async () => {
    meshes.set(100, ready(100, longer));
    meshes.set(200, ready(200, bracket));
    show([part(100, "bracket_v1.stl", 1), part(200, "bracket_v2.stl", 2)]);

    expect(await figure("Most removed")).toHaveTextContent("−4 mm");
    expect(await figure("Most added")).toHaveTextContent("—");
    const scene = await screen.findByRole("img", { name: "Deviation scene" });
    expect(Number(scene.dataset.removed)).toBeGreaterThan(0);
    await userEvent.setup().click(screen.getByRole("switch", { name: "Removed material" }));
    expect(scene).toHaveAttribute("data-removed", "0");
  });

  it("redraws at another tolerance without measuring again", async () => {
    const user = userEvent.setup();
    const log: GeometryDiffRequest["type"][] = [];
    const thicker = joinSoups(bracket, boxSoup([0, 25, 0], [10, 25.3, 5]));
    meshes.set(100, ready(100, bracket));
    meshes.set(200, ready(200, thicker));
    show([part(100, "bracket_v1.stl", 1), part(200, "bracket_v2.stl", 2)], log);
    expect(await figure("Most added")).toHaveTextContent("+0.3 mm");
    const measured = log.filter((type) => type === "measure").length;

    const before = drawn.at(-1)!;

    await user.selectOptions(screen.getByRole("combobox", { name: /^Tolerance/ }), "0.5");
    expect(await screen.findByText("No differences beyond ±0.5 mm.")).toBeVisible();
    expect(await figure("Most added")).toHaveTextContent("—");
    expect(log.filter((type) => type === "measure")).toHaveLength(measured);
    // Only the scale changes: the scene keeps the same meshes and readings.
    const after = drawn.at(-1)!;
    expect(after.tolerance).toBe(0.5);
    expect(after.pair).toBe(before.pair);
    expect(after.deviations).toBe(before.deviations);
  });

  it("keeps every mesh buffer out of what React lists of the scene's props", async () => {
    const user = userEvent.setup();
    meshes.set(100, ready(100, longer));
    meshes.set(200, ready(200, bracket));
    show([part(100, "bracket_v1.stl", 1), part(200, "bracket_v2.stl", 2)]);
    await figure("Most removed");
    await user.selectOptions(screen.getByRole("combobox", { name: /^Tolerance/ }), "0.02");
    await user.click(screen.getByRole("radio", { name: "Side by side" }));

    // React's development build lists changed props element by element; a
    // comparison's buffers there held each control for seconds.
    expect(drawn.length).toBeGreaterThan(2);
    for (const props of drawn) expect(buffersReactWouldList(props)).toEqual([]);
  });

  it("aligns a part exported elsewhere for the reader, saying how far it moved", async () => {
    const moved = moveSoup(longer, new Matrix4().makeTranslation(60, -20, 10));
    meshes.set(100, ready(100, bracket));
    meshes.set(200, ready(200, moved));
    show([part(100, "bracket_v1.stl", 1), part(200, "bracket_v2.stl", 2)]);

    expect(
      await screen.findByText(
        /v2 was exported in another position, so it is aligned for you\. Moved 64(\.\d)? mm and turned 0° to fit\./,
        {},
        { timeout: 20_000 },
      ),
    ).toBeVisible();
    expect(screen.getByRole("switch", { name: "Align parts" })).toHaveAttribute(
      "aria-checked",
      "true",
    );
    expect(await figure("Most added")).toHaveTextContent("+4 mm");
    expect(screen.getByRole("img", { name: "Deviation scene" })).toHaveAttribute(
      "data-placement",
      "aligned",
    );
  }, 30_000);

  it("returns to a placement already measured without measuring again", async () => {
    const user = userEvent.setup();
    const log: GeometryDiffRequest["type"][] = [];
    const moved = moveSoup(longer, new Matrix4().makeTranslation(60, -20, 10));
    meshes.set(100, ready(100, bracket));
    meshes.set(200, ready(200, moved));
    show([part(100, "bracket_v1.stl", 1), part(200, "bracket_v2.stl", 2)], log);
    await screen.findByText(/aligned for you/, {}, { timeout: 20_000 });
    const measured = log.filter((type) => type === "measure").length;
    const aligned = log.filter((type) => type === "align").length;

    await user.click(screen.getByRole("switch", { name: "Align parts" }));
    expect(
      await screen.findByText(
        "Almost all of the surface differs. If v2 was exported in another position, turn on Align parts.",
      ),
    ).toBeVisible();
    await user.click(screen.getByRole("switch", { name: "Align parts" }));
    expect(await screen.findByText(/Moved 64(\.\d)? mm/)).toBeVisible();
    // A person's choice stands: the suggestion does not turn alignment back on.
    expect(screen.queryByText(/aligned for you/)).toBeNull();

    expect(log.filter((type) => type === "measure")).toHaveLength(measured);
    expect(log.filter((type) => type === "align")).toHaveLength(aligned);
  }, 30_000);

  it("switches the scene to the overlay", async () => {
    const user = userEvent.setup();
    meshes.set(100, ready(100, bracket));
    meshes.set(200, ready(200, longer));
    show([part(100, "bracket_v1.stl", 1), part(200, "bracket_v2.stl", 2)]);
    await figure("Most added");

    await user.click(screen.getByRole("radio", { name: "Overlay" }));
    expect(screen.getByRole("img", { name: "Deviation scene" })).toHaveAttribute(
      "data-view",
      "overlay",
    );
    expect(screen.getByText("v1 is the translucent shape, v2 the solid one.")).toBeVisible();
    expect(screen.queryByRole("figure", { name: "Deviation scale" })).not.toBeInTheDocument();
  });

  it("shows each version on its own, the old one marked where material was removed", async () => {
    const user = userEvent.setup();
    const log: GeometryDiffRequest["type"][] = [];
    meshes.set(100, ready(100, longer));
    meshes.set(200, ready(200, bracket));
    show([part(100, "bracket_v1.stl", 1), part(200, "bracket_v2.stl", 2)], log);
    expect(await figure("Most removed")).toHaveTextContent("−4 mm");
    const scene = screen.getByRole("img", { name: "Deviation scene" });
    expect(scene).toHaveAttribute("data-reference-hues", "none");
    const measured = log.filter((type) => type === "measure").length;

    await user.click(screen.getByRole("radio", { name: "Side by side" }));
    expect(scene).toHaveAttribute("data-view", "split");
    expect(scene).toHaveAttribute("data-names", "v1 | v2");
    expect(scene).toHaveAttribute("data-reference-hues", "blue some, ochre none");
    expect(scene).toHaveAttribute("data-compare-hues", "blue none, ochre none");
    expect(scene).toHaveAttribute("data-removed", "0");
    expect(screen.getByRole("figure", { name: "Deviation scale" })).toBeVisible();
    expect(
      screen.getByText(
        "v1 marks the material that was removed, v2 the material that was added. Both viewers turn together.",
      ),
    ).toBeVisible();
    expect(log.filter((type) => type === "measure")).toHaveLength(measured);
  });

  it("marks added material on the new version side by side", async () => {
    const user = userEvent.setup();
    meshes.set(100, ready(100, bracket));
    meshes.set(200, ready(200, longer));
    show([part(100, "bracket_v1.stl", 1), part(200, "bracket_v2.stl", 2)]);
    await figure("Most added");

    await user.click(screen.getByRole("radio", { name: "Side by side" }));
    const scene = screen.getByRole("img", { name: "Deviation scene" });
    expect(scene).toHaveAttribute("data-compare-hues", "blue none, ochre some");
  });

  it.each([
    ["the same geometric fingerprint", { geometric_sha256: "same" }],
    ["the same bytes", { sha256: "c".repeat(64), geometric_sha256: null }],
  ])("reports identical geometry for %s without measuring", (_, same) => {
    const log: GeometryDiffRequest["type"][] = [];
    show([part(100, "bracket_v1.stl", 1, same), part(200, "bracket_v2.stl", 2, same)], log);
    expect(screen.getByText("v1 and v2 have identical geometry.")).toBeVisible();
    expect(log).toEqual([]);
  });

  it("says a part exists in one version only", async () => {
    const user = userEvent.setup();
    meshes.set(100, ready(100, bracket));
    meshes.set(200, ready(200, longer));
    show([
      part(100, "clip_body_v1.stl", 1),
      part(200, "clip_body_v2.stl", 2),
      part(201, "spacer.stl", 2),
    ]);
    const picker = screen.getByRole("combobox", { name: /^Part/ });
    expect(picker).toHaveDisplayValue("clip_body_v1.stl → clip_body_v2.stl");

    await user.selectOptions(picker, "spacer.stl (only in v2)");
    expect(
      screen.getByText("spacer.stl is only in v2, so there is nothing to compare it with."),
    ).toBeVisible();
  });

  it("waits to be asked before measuring large parts", async () => {
    const user = userEvent.setup();
    const log: GeometryDiffRequest["type"][] = [];
    meshes.set(100, ready(100, bracket));
    meshes.set(200, ready(200, longer));
    show(
      [
        part(100, "bracket_v1.stl", 1, { size_bytes: 40_000_000 }),
        part(200, "bracket_v2.stl", 2, { size_bytes: 40_000_000 }),
      ],
      log,
    );
    expect(log).toEqual([]);

    await user.click(screen.getByRole("button", { name: /^Compare geometry \(/ }));
    expect(await figure("Most added")).toHaveTextContent("+4 mm");
  });

  it("explains a part that cannot be read, with a retry", async () => {
    const user = userEvent.setup();
    const retry = vi.fn<() => void>();
    meshes.set(100, ready(100, bracket));
    meshes.set(200, {
      preview: {
        state: "failed",
        reason: "timeout",
        error: new ApiError(504, "timeout", "timeout"),
        retry,
      },
      parsed: { state: "loading" },
      parseFailed: false,
    });
    show([part(100, "bracket_v1.stl", 1), part(200, "bracket_v2.stl", 2)]);

    expect(screen.getByText("The geometry could not be compared")).toBeVisible();
    expect(screen.getByText("3D preview preparation timed out")).toBeVisible();
    await user.click(screen.getByRole("button", { name: /Retry|Try again/ }));
    expect(retry).toHaveBeenCalled();
  });
});
