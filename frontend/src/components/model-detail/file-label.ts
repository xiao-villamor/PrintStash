import { uiText } from "@/lib/locale";
import type { FileRead } from "@/types";

export function revisionLabel(file: FileRead) {
  return file.file_type === "gcode"
    ? uiText("Rev {value1}", { value1: String(file.gcode_revision_number ?? file.version) })
    : file.file_type.toUpperCase();
}

export function fileLabel(file: FileRead) {
  return `${revisionLabel(file)} · ${file.original_filename}`;
}
