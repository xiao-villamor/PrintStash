import type { SliceText } from "./text";

export function noticeText(text: SliceText, warning: string) {
  switch (warning) {
    case "browser_generated":
    case "travel_only_last_layer":
    case "import_step":
    case "import_settings":
    case "import_metadata":
    case "import_materials":
    case "import_modifiers":
    case "import_placement":
      return text(warning);
    default:
      return warning;
  }
}
