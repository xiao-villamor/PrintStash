import { uiText } from "@/lib/locale";

export function derivativeKindLabel(kind: string): string {
  switch (kind) {
    case "thumbnail":
      return uiText("Preview");
    case "metadata":
      return uiText("Metadata");
    case "viewer_stl":
      return uiText("3D preview");
    case "viewer_mesh":
      return uiText("Compact 3D mesh");
    case "canonical_3mf":
      return uiText("Compact 3MF");
    case "project_conversion":
      return uiText("Slicer conversion");
    case "project_profile":
      return uiText("3MF project settings");
    case "plates":
      return uiText("Plates");
    case "toolpath":
      return uiText("Toolpath");
    default:
      return kind;
  }
}
