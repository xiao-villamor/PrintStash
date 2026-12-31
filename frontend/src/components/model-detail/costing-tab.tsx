import type { ComponentProps } from "react";

import type { FileRead, ModelRead } from "@/types";
import type { DesignVersionView } from "./design-versions/use-design-version-view";
import { versionName } from "./design-versions/version-format";
import { ProductionCosting } from "./production-costing";

const estimable = (files: FileRead[]) =>
  files.filter((file) => file.file_type === "stl" || file.file_type === "gcode");

export function CostingTab({
  model,
  view,
  onOpenFile,
  ...costing
}: {
  model: ModelRead;
  view: DesignVersionView;
  onOpenFile: () => void;
} & Omit<
  ComponentProps<typeof ProductionCosting>,
  "modelId" | "files" | "modelFiles" | "versionOf" | "onOpenFile"
>) {
  function versionOf(file: FileRead) {
    const version = view.versions.find((item) => item.id === file.design_version_id);
    return version && version.id !== view.selected?.id ? versionName(version) : null;
  }
  return (
    <ProductionCosting
      {...costing}
      modelId={model.id}
      files={estimable(view.files)}
      modelFiles={estimable(model.files)}
      versionOf={versionOf}
      onOpenFile={(file) => {
        onOpenFile();
        view.showFile(file);
      }}
    />
  );
}
