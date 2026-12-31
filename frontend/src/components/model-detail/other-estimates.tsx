import { useQuery } from "@tanstack/react-query";

import { Button } from "@/components/ui/button";
import { productionCostOptions } from "@/features/library/model-detail";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import type { FileRead } from "@/types";
import { fileLabel } from "./file-label";

export interface EstimateLinks {
  modelFiles: FileRead[];
  versionOf: (file: FileRead) => string | null;
  onOpen: (file: FileRead) => void;
}

export function OtherEstimates({
  ids,
  help,
  modelFiles,
  versionOf,
  onOpen,
}: EstimateLinks & { ids: number[]; help: string }) {
  useUiLocale();
  const others = modelFiles.filter((item) => ids.includes(item.id));
  if (others.length === 0) return null;
  return (
    <div
      role="group"
      aria-label={uiText("costing.otherEstimates")}
      className="space-y-2 rounded-lg border p-3 text-sm"
    >
      <p>{help}</p>
      <div className="flex flex-wrap gap-2">
        {others.map((item) => (
          <Button
            key={item.id}
            type="button"
            variant="outline"
            size="sm"
            className="h-auto min-h-8 max-w-full wrap-anywhere whitespace-normal text-start"
            onClick={() => onOpen(item)}
          >
            {[versionOf(item), fileLabel(item)].filter(Boolean).join(" · ")}
          </Button>
        ))}
      </div>
    </div>
  );
}

export function EstimatesElsewhere({
  modelId,
  through,
  ...links
}: EstimateLinks & { modelId: number; through: FileRead }) {
  useUiLocale();
  const { data } = useQuery(productionCostOptions(modelId, through.id));
  if (!data) return null;
  const ids = [...(data.estimate ? [through.id] : []), ...(data.other_estimate_file_ids ?? [])];
  return <OtherEstimates ids={ids} help={uiText("costing.noFileOtherEstimatesHelp")} {...links} />;
}
