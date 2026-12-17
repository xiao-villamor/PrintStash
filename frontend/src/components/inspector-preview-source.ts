import { versionFiles } from "@/features/library/design-versions";
/**
 * What the library inspector's preview shows when it opens.
 *
 * The inspector panel reads its Model while it slides in, before its body is
 * mounted. Both use these rules, so the panel can start the 3D preview the
 * body is about to show, and never one it will not.
 */
import { coverImageKind, NO_PREVIEWS, publishedViews } from "@/types/previews";
import type { FileRead, ModelRead } from "@/types";

const MESH_TYPES = new Set(["stl", "3mf", "obj", "step", "glb", "gltf", "ply", "3dm", "fbx"]);

/** The Artifacts the preview can show in 3D, oldest version first. */
export function inspectorMeshFiles(files: readonly FileRead[]): FileRead[] {
  return [...files]
    .sort((a, b) => a.version - b.version)
    .filter((file) => MESH_TYPES.has(file.file_type) && file.sliced_geometry !== "gcode_only");
}

/** Whether the Model has images for the preview to show. */
export function hasPreviewImages(model: ModelRead): boolean {
  const previews = model.previews ?? NO_PREVIEWS;
  return Boolean(
    previews.large_cover_url || model.thumbnail_url || publishedViews(previews).length,
  );
}

/** A photographed cover opens the preview on images rather than the mesh. */
export function opensOnImages(model: ModelRead): boolean {
  return (
    hasPreviewImages(model) && coverImageKind(model.previews ?? NO_PREVIEWS, "full") === "photo"
  );
}

/** The mesh the preview opens on, or null when it opens on images or has none. */
export function openingMesh(model: ModelRead): FileRead | null {
  if (opensOnImages(model)) return null;
  return inspectorMeshFiles(versionFiles(model.files, model.active_design_version_id))[0] ?? null;
}
