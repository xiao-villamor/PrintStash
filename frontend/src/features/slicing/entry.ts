import type { FileRead, ModelRead } from "@/types";

export function canSlice(file: FileRead) {
  return (
    file.file_type === "stl" ||
    (file.file_type === "3mf" && file.sliced_geometry !== "gcode_only") ||
    file.file_type === "step"
  );
}

export function sliceSource(model: ModelRead, artifact: string | null): FileRead | null {
  if (model.effective_role !== "edit" && model.effective_role !== "admin") return null;
  const matches = model.files.filter(
    (file) =>
      file.model_id === model.id &&
      canSlice(file) &&
      (artifact === null
        ? file.design_version_id === model.active_design_version_id
        : String(file.id) === artifact),
  );
  return matches.length === 1 ? matches[0] : null;
}

export function sliceHref(file: FileRead, search: URLSearchParams, id?: string) {
  const params = new URLSearchParams(search);
  params.delete("sliceEngine");
  params.delete("sliceProfile");
  params.set("artifact", String(file.id));
  params.set("slice", "1");
  if (id) params.set("sliceId", id);
  else params.delete("sliceId");
  return `/models/${file.model_id}?${params}`;
}

export function modelHref(modelId: number, search: URLSearchParams, revision?: number | null) {
  const params = new URLSearchParams(search);
  params.delete("sliceEngine");
  params.delete("sliceProfile");
  params.delete("slice");
  params.delete("sliceId");
  if (revision !== undefined) {
    params.set("tab", "revisions");
    params.delete("artifact");
    params.delete("revision");
    if (revision !== null) {
      params.delete("version");
      params.set("revision", String(revision));
    }
  }
  return `/models/${modelId}?${params}`;
}
