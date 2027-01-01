import { lazy, Suspense, useCallback, useState } from "react";
import type { Group } from "three";
import { buildPlate, plateView } from "./build-plate";
import { FileBox } from "lucide-react";
import { ReadFailure } from "@/components/read-failure";
import { TabBar } from "@/components/ui/tabs";
import { sliceGcodePath } from "@/lib/api/slicing";
import { formatNumber } from "@/lib/format";
import { uiText } from "@/lib/locale";
import type { SliceCatalog, SliceStatus } from "@/types/slicing";
import { CostDetails, Estimates, RevisionForm, Notices, type Commands } from "./results";
import { printRecipe } from "./recipe";
import { SpoolCheck } from "./spool-check";
import type { SliceText } from "./text";

const toolpathView = [plateView.x, plateView.z, -plateView.y] as const;
const GcodeViewer = lazy(() =>
  import("@/components/gcode-viewer").then((module) => ({ default: module.GcodeViewer })),
);

type ReviewTab = "layers" | "view" | "cost";

interface Props {
  text: SliceText;
  catalog: SliceCatalog | null;
  status: SliceStatus;
  modelName: string;
  sourceName: string;
  commands: Commands;
  openRevisions: () => void;
  notice: string | null;
  error: Error | null;
  retry: () => void;
}

export function Review({
  text,
  catalog,
  status,
  modelName,
  sourceName,
  commands,
  openRevisions,
  notice,
  error,
  retry,
}: Props) {
  const [active, setActive] = useState<ReviewTab>("layers");
  const [layers, setLayers] = useState<HTMLDivElement | null>(null);
  const [view, setView] = useState<HTMLDivElement | null>(null);
  const { plan, result } = status;
  const { profile, engine } = plan;
  const count = plan.configuration.objects.length;
  const mountBed = useCallback(
    (group: Group, grid: boolean) => buildPlate(group, profile.bed, grid),
    [profile.bed],
  );
  const tabs = [
    { key: "layers", label: uiText("Layers") },
    { key: "view", label: uiText("toolpath.viewTab") },
    { key: "cost", label: text("costDetails") },
  ] satisfies { key: ReviewTab; label: string }[];
  if (!result) return null;
  return (
    <div className="model-detail-layout h-full text-sm">
      <div className="model-detail-visual">
        <div className="relative flex min-h-96 flex-1 flex-col overflow-hidden rounded-lg border border-outline-variant bg-card">
          <div className="toolpath-viewport flex-1">
            <Suspense
              fallback={
                <p role="status" className="p-4">
                  {uiText("Loading…")}
                </p>
              }
            >
              <GcodeViewer
                url={sliceGcodePath(status)}
                controlsContainers={{ layers, view }}
                mountBed={mountBed}
                isometric={toolpathView}
                maxPixelRatio={1}
                printerBedMm={{
                  x: profile.bed.width,
                  y: profile.bed.depth,
                  frontLeft: { x: profile.bed.origin_x ?? 0, y: profile.bed.origin_y ?? 0 },
                }}
                screenshotName={modelName}
              />
            </Suspense>
          </div>
          <div className="flex min-h-12 flex-wrap items-center gap-x-3 gap-y-1 border-t bg-card px-4 py-2">
            <FileBox className="size-4 shrink-0 text-muted-foreground" aria-hidden />
            <span className="min-w-0 truncate font-medium" title={sourceName}>
              {sourceName}
            </span>
            <span className="text-muted-foreground">
              {count === 1 ? text("plateSingle") : text("plateCount", { count })}
            </span>
            <span className="ms-auto text-muted-foreground">
              {engine.name} {engine.version}
            </span>
          </div>
        </div>
      </div>
      <aside
        aria-label={text("preview")}
        className="model-detail-inspector flex min-h-0 w-[430px] shrink-0 flex-col overflow-hidden rounded-lg border border-outline-variant bg-card"
      >
        <div className="min-h-0 flex-1 overflow-y-auto overscroll-contain">
          <section className="space-y-4 px-4 pt-4 pb-3">
            <Estimates text={text} status={status} result={result} />
            <div className="space-y-1 text-sm">
              <p className="font-medium tabular-nums" title={profile.process}>
                {printRecipe(plan.configuration.settings, text)}
              </p>
              <p className="truncate text-muted-foreground" title={profile.machine}>
                {plan.target?.printer_name ?? profile.machine_model} ·{" "}
                {text("millimeters", { value: formatNumber(profile.nozzle_mm) })}
              </p>
              <p className="truncate text-muted-foreground" title={profile.filament}>
                {plan.target?.feed?.spool_name ?? profile.filament}
              </p>
              <SpoolCheck text={text} plan={plan} catalog={catalog} grams={result.grams} />
            </div>
            {notice && <p role="status">{notice}</p>}
            {error && <ReadFailure title={text("readFailed")} error={error} onRetry={retry} />}
          </section>
          <TabBar
            variant="section"
            label={uiText("Toolpath controls")}
            className="mx-0 gap-2 border-y px-2"
            tabs={tabs}
            active={active}
            onChange={setActive}
          />
          <div
            role="tabpanel"
            aria-label={tabs[0].label}
            hidden={active !== "layers"}
            ref={setLayers}
          />
          <div
            role="tabpanel"
            aria-label={tabs[1].label}
            hidden={active !== "view"}
            ref={setView}
          />
          {active === "cost" && (
            <div role="tabpanel" aria-label={tabs[2].label}>
              <CostDetails text={text} result={result} target={plan.target} />
            </div>
          )}
        </div>
        <div className="shrink-0 space-y-3 border-t px-4 py-4">
          <Notices commands={commands} status={status} />
          <RevisionForm
            text={text}
            status={status}
            commands={commands}
            openRevisions={openRevisions}
          />
        </div>
      </aside>
    </div>
  );
}
