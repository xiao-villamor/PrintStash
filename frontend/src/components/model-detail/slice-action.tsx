import { Layers } from "lucide-react";
import { Button } from "@/components/ui/button";
import { uiText } from "@/lib/locale";
import type { FileRead } from "@/types";

export function createSliceAction(enabled: boolean, open: (file: FileRead) => void) {
  return function sliceAction(file: FileRead, inFiles = false) {
    if (!enabled || file.file_type !== "stl") return null;
    return (
      <Button
        size="sm"
        variant="outline"
        aria-label={inFiles ? uiText("slicing.action") + " · " + file.original_filename : undefined}
        onClick={() => open(file)}
      >
        <Layers className="size-4" />
        {uiText("slicing.action")}
      </Button>
    );
  };
}
