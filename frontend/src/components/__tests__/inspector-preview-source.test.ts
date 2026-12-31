/** The inspector panel and its body agree on what the preview opens on. */
// @vitest-environment node
import { describe, expect, it } from "vitest";
import {
  inspectorMeshFiles,
  openingMesh,
  opensOnImages,
} from "@/components/inspector-preview-source";
import { aModel, aRevision } from "@/test-support/factories";
import { NO_PREVIEWS } from "@/types/previews";

const stl = (id: number, version: number) =>
  aRevision({ id, version, file_type: "stl", original_filename: `part-${id}.stl` });
const photographed = { ...NO_PREVIEWS, cover_image_kind: "photo" as const };

describe("inspector preview source", () => {
  it("shows only meshes with geometry of their own, oldest version first", () => {
    const gcodeOnly = { ...stl(4, 1), sliced_geometry: "gcode_only" as const };
    const files = [stl(3, 3), aRevision({ id: 2, version: 2 }), gcodeOnly, stl(1, 2)];

    expect(inspectorMeshFiles(files).map((file) => file.id)).toEqual([1, 3]);
  });

  it("opens on the oldest mesh when the cover is a render", () => {
    const model = aModel({ thumbnail_url: "/cover.png", files: [stl(3, 3), stl(1, 2)] });

    expect(opensOnImages(model)).toBe(false);
    expect(openingMesh(model)?.id).toBe(1);
  });

  it("opens on images when the cover is a photograph", () => {
    const model = aModel({
      thumbnail_url: "/cover.jpg",
      previews: photographed,
      files: [stl(1, 1)],
    });

    expect(opensOnImages(model)).toBe(true);
    expect(openingMesh(model)).toBeNull();
  });

  it("opens on the mesh when a photographed cover has no image to show", () => {
    const model = aModel({ thumbnail_url: null, previews: photographed, files: [stl(1, 1)] });

    expect(opensOnImages(model)).toBe(false);
    expect(openingMesh(model)?.id).toBe(1);
  });

  it("opens on no mesh when the Model has none", () => {
    expect(openingMesh(aModel({ files: [aRevision()] }))).toBeNull();
  });
});
