import type { MessageKey } from "@/lib/i18n";

const CATEGORY_LABELS = new Map<string, MessageKey>([
  ["stl", "STL files"],
  ["3mf", "3MF files"],
  ["gcode", "G-code files"],
  ["resin", "storage.category.resin"],
  ["obj", "storage.category.obj"],
  ["step", "STEP files"],
  ["dxf", "storage.category.dxf"],
  ["glb", "storage.category.glb"],
  ["ply", "storage.category.ply"],
  ["gltf", "storage.category.gltf"],
  ["3dm", "storage.category.3dm"],
  ["fbx", "storage.category.fbx"],
  ["revision_project", "storage.category.projects"],
  ["thumbnail", "Preview images"],
  ["legacy_thumbnail", "storage.category.olderPreviews"],
  ["legacy_webp_thumbnail", "storage.category.olderPreviews"],
  ["artifact_derivative", "Generated views and details"],
  ["stl_cache", "Generated STL files"],
  ["document", "storage.category.documents"],
  ["document_image", "storage.category.documentImages"],
  ["collection_image", "storage.category.collectionImages"],
  ["model_cover", "storage.category.modelCovers"],
  ["model_source_cover", "storage.category.sourceCovers"],
  ["multipart_model_cover", "storage.category.setCovers"],
  ["print_photo", "Print photos"],
  ["print_timelapse", "storage.category.timelapses"],
  ["staging", "Temporary uploads"],
  ["backups", "Backup copies"],
]);

/** A category this version does not know is still a stored file, never its internal name. */
export function storageCategoryLabel(category: string): MessageKey {
  return CATEGORY_LABELS.get(category) ?? "Other stored files";
}
