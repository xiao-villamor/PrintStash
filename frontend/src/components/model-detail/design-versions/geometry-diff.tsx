import { Loader2, Scan } from "lucide-react";
import { lazy, Suspense, useMemo, useState, type ComponentType, type ReactNode } from "react";
import { Matrix4, Vector3 } from "three";
import { Button } from "@/components/ui/button";
import { RangeSegments } from "@/components/ui/range-segments";
import { Switch } from "@/components/ui/switch";
import { ReadFailure } from "@/components/read-failure";
import { Reading } from "@/components/statistics/figure";
import { getAssetUrl } from "@/lib/api/request";
import { formatBytes, formatNumber } from "@/lib/format";
import {
  DEVIATION_TOLERANCES,
  isDeviationTolerance,
  type DeviationTolerance,
} from "@/lib/deviation-levels";
import { summarizeDeviation, type DeviationSummary } from "@/lib/geometry-diff-summary";
import type { GeometryDiffWorkerFactory } from "@/lib/geometry-diff-client";
import { uiText } from "@/lib/locale";
import type { MeshBounds } from "@/lib/measured-mesh";
import { meshLoadPolicy } from "@/lib/mesh-load-policy";
import {
  useGeometryDiff,
  type GeometryDiff,
  type GeometryPlacement,
  type MeasuredDiff,
} from "@/lib/use-geometry-diff";
import { useMeshSource, type MeshSource } from "@/lib/use-mesh-source";
import { stlPreviewMessage } from "@/lib/use-stl-preview";
import type { DesignVersionRead, FileRead } from "@/types";
import {
  linkParts,
  pairKey,
  pairVersionParts,
  versionMeshes,
  type PartLink,
  type PartPair,
} from "./geometry-pairing";
import type { GeometryDiffView, GeometryDiffViewerProps, SceneFit } from "./geometry-diff-viewer";
import { versionTag } from "./version-format";

const GeometryDiffViewer = lazy(() =>
  import("./geometry-diff-viewer").then((module) => ({ default: module.GeometryDiffViewer })),
);

/**
 * What the panel reads and draws with. The page uses the 3D preview's mesh
 * reads, measuring workers and WebGL scene; a test supplies its own.
 */
export interface GeometryDiffSeams {
  createWorker?: GeometryDiffWorkerFactory;
  MeshReader?: ComponentType<MeshReaderProps>;
  Scene?: ComponentType<GeometryDiffViewerProps>;
}

export interface MeshReaderProps {
  file: FileRead;
  children: (source: MeshSource) => ReactNode;
}

function PartMeshReader({ file, children }: MeshReaderProps) {
  const source = useMeshSource(
    getAssetUrl(`/api/v1/files/${file.id}/stl`),
    file.viewer_mesh_url ?? null,
    file.model_id,
  );
  return children(source);
}

const DEFAULT_TOLERANCE: DeviationTolerance = 0.1;
const MISPLACED_FRACTION = 0.5;

function millimetres(value: number): string {
  return uiText("{value1} mm", {
    value1: formatNumber(value, { maximumFractionDigits: value < 1 ? 2 : 1 }),
  });
}

function volume(value: number): string {
  return value >= 1000
    ? `${formatNumber(value / 1000, { maximumFractionDigits: 1 })} cm³`
    : `${formatNumber(value, { maximumFractionDigits: 0 })} mm³`;
}

/** How each side is named in the panel's sentences: a version, or a Model and its version. */
export interface DiffNames {
  reference: string;
  compare: string;
}

function partLabel(pair: PartPair, names: DiffNames) {
  if (pair.reference && pair.compare) {
    return pair.reference.original_filename === pair.compare.original_filename
      ? pair.reference.original_filename
      : `${pair.reference.original_filename} → ${pair.compare.original_filename}`;
  }
  const file = pair.reference ?? pair.compare!;
  return uiText("designVersions.partOnlyInShort", {
    part: file.original_filename,
    version: pair.reference ? names.reference : names.compare,
  });
}

interface DiffSettings {
  view: GeometryDiffView;
  tolerance: DeviationTolerance;
  showRemoved: boolean;
}

const DEFAULT_SETTINGS: DiffSettings = {
  view: "deviation",
  tolerance: DEFAULT_TOLERANCE,
  showRemoved: true,
};

const selectClasses =
  "h-9 max-w-80 rounded-md border border-field-edge bg-field-surface px-3 text-sm";

function PartPicker({
  files,
  reference,
  compare,
  pairs,
  pair,
  names,
  linked,
  onChoose,
  onLink,
  onUnlink,
}: {
  files: readonly FileRead[];
  reference: DesignVersionRead;
  compare: DesignVersionRead;
  pairs: PartPair[];
  pair: PartPair;
  names: DiffNames;
  linked: boolean;
  onChoose: (key: string) => void;
  onLink: (link: PartLink) => void;
  onUnlink: () => void;
}) {
  const kept = pair.reference ?? pair.compare!;
  const others = versionMeshes(files, pair.reference ? compare.id : reference.id);
  const matched = pair.reference && pair.compare ? pair.compare : null;
  return (
    <header className="flex flex-wrap items-center gap-3 px-4 py-3">
      <label className="flex items-center gap-2 text-sm">
        <span className="text-muted-foreground">{uiText("designVersions.part")}</span>
        <select
          value={pair.key}
          onChange={(event) => onChoose(event.target.value)}
          className={selectClasses}
        >
          {pairs.map((entry) => (
            <option key={entry.key} value={entry.key}>
              {partLabel(entry, names)}
            </option>
          ))}
        </select>
      </label>
      {others.length > 0 && (
        <label className="flex items-center gap-2 text-sm">
          <span className="text-muted-foreground">{uiText("designVersions.comparedWith")}</span>
          <select
            value={matched?.id ?? ""}
            onChange={(event) => onLink([kept.id, Number(event.target.value)])}
            className={selectClasses}
          >
            {!matched && (
              <option value="" disabled>
                {uiText("designVersions.chooseMatch")}
              </option>
            )}
            {others.map((file) => (
              <option key={file.id} value={file.id}>
                {file.original_filename}
              </option>
            ))}
          </select>
        </label>
      )}
      {linked && (
        <Button type="button" variant="ghost" size="sm" onClick={onUnlink}>
          {uiText("designVersions.pairByName")}
        </Button>
      )}
    </header>
  );
}

/** Compares paired parts. A swap of the versions keeps the pair and every setting. */
export function GeometryDiffPanel({
  files,
  reference,
  compare,
  names: named,
  seams = {},
}: {
  files: readonly FileRead[];
  reference: DesignVersionRead;
  compare: DesignVersionRead;
  names?: DiffNames;
  seams?: GeometryDiffSeams;
}) {
  const names = named ?? { reference: versionTag(reference), compare: versionTag(compare) };
  const [links, setLinks] = useState<readonly PartLink[]>([]);
  const pairs = useMemo(
    () => pairVersionParts(files, reference, compare, links),
    [files, reference, compare, links],
  );
  const [settings, setSettings] = useState(DEFAULT_SETTINGS);
  const [placements, setPlacements] = useState<Readonly<Record<string, GeometryPlacement>>>({});
  const [chosen, setChosen] = useState<string | null>(null);
  const pair = pairs.find((entry) => entry.key === chosen) ?? pairs[0];
  return (
    <section
      aria-label={uiText("designVersions.viewGeometry")}
      className="flex min-w-0 shrink-0 flex-col overflow-hidden rounded-lg border border-outline-variant bg-surface-container-lowest"
    >
      {pair && pairs.length > 1 && (
        <PartPicker
          files={files}
          reference={reference}
          compare={compare}
          pairs={pairs}
          pair={pair}
          names={names}
          linked={links.some((link) => pairKey(...link) === pair.key)}
          onChoose={setChosen}
          onLink={(link) => {
            setLinks(linkParts(links, link));
            setChosen(pairKey(...link));
          }}
          onUnlink={() => setLinks(links.filter((link) => pairKey(...link) !== pair.key))}
        />
      )}
      {!pair ? (
        <Note>{uiText("designVersions.noParts")}</Note>
      ) : !pair.reference || !pair.compare ? (
        <Note>
          {uiText("designVersions.partOnlyIn", {
            part: (pair.reference ?? pair.compare)!.original_filename,
            version: pair.reference ? names.reference : names.compare,
          })}
        </Note>
      ) : sameGeometry(pair.reference, pair.compare) ? (
        <Note>
          {uiText("designVersions.sameGeometry", {
            reference: names.reference,
            compare: names.compare,
          })}
        </Note>
      ) : (
        <PartGate
          key={pair.key}
          reference={pair.reference}
          compare={pair.compare}
          names={names}
          seams={seams}
          settings={settings}
          onSettings={(change) => setSettings((current) => ({ ...current, ...change }))}
          chosenPlacement={placements[pair.key] ?? null}
          onPlacement={(placement) =>
            setPlacements((current) => ({ ...current, [pair.key]: placement }))
          }
        />
      )}
    </section>
  );
}

function sameGeometry(reference: FileRead, compare: FileRead): boolean {
  return (
    reference.sha256 === compare.sha256 ||
    (reference.geometric_sha256 !== null && reference.geometric_sha256 === compare.geometric_sha256)
  );
}

function Note({ children }: { children: React.ReactNode }) {
  return (
    <p className="border-border not-first:border-t px-4 py-10 text-center text-sm text-muted-foreground">
      {children}
    </p>
  );
}

interface PartProps {
  reference: FileRead;
  compare: FileRead;
  names: DiffNames;
  seams: GeometryDiffSeams;
  settings: DiffSettings;
  onSettings: (change: Partial<DiffSettings>) => void;
  chosenPlacement: GeometryPlacement | null;
  onPlacement: (placement: GeometryPlacement) => void;
}

function PartGate(props: PartProps) {
  const size = props.reference.size_bytes + props.compare.size_bytes;
  const automatic =
    meshLoadPolicy(props.reference.size_bytes) === "automatic" &&
    meshLoadPolicy(props.compare.size_bytes) === "automatic";
  const [asked, setAsked] = useState(false);
  if (automatic || asked) return <PartMeshes {...props} />;
  return (
    <div className="flex flex-col items-center gap-3 border-border not-first:border-t px-4 py-10 text-center">
      <p className="max-w-md text-sm text-muted-foreground">
        {uiText("designVersions.compareLargeHint")}
      </p>
      <Button type="button" variant="outline" onClick={() => setAsked(true)}>
        {uiText("designVersions.compareLarge", { size: formatBytes(size) })}
      </Button>
    </div>
  );
}

function PartMeshes(props: PartProps) {
  const Reader = props.seams.MeshReader ?? PartMeshReader;
  return (
    <Reader key={props.reference.id} file={props.reference}>
      {(a) => <Reader file={props.compare}>{(b) => <PartSources {...props} a={a} b={b} />}</Reader>}
    </Reader>
  );
}

function PartSources({ a, b, ...props }: PartProps & { a: MeshSource; b: MeshSource }) {
  const failed = [a, b].find((source) => source.preview.state === "failed" || source.parseFailed);
  if (failed) {
    const { preview } = failed;
    return (
      <div className="border-border not-first:border-t p-4">
        <ReadFailure
          title={uiText("designVersions.diffFailed")}
          description={
            preview.state === "failed"
              ? stlPreviewMessage(preview.reason)
              : stlPreviewMessage("invalid_source")
          }
          onRetry={preview.state === "failed" ? preview.retry : undefined}
        />
      </div>
    );
  }
  if (a.parsed.state !== "ready" || b.parsed.state !== "ready")
    return <Working label={uiText("designVersions.loadingParts")} />;
  return (
    <Measured
      {...props}
      referenceSoup={a.parsed.triangles.positions}
      compareSoup={b.parsed.triangles.positions}
    />
  );
}

function Working({ label }: { label: string }) {
  return (
    <div
      role="status"
      className="flex h-[38rem] items-center justify-center gap-2 border-border not-first:border-t text-sm text-muted-foreground"
    >
      <Loader2 className="size-5 animate-spin" aria-hidden />
      {label}
    </div>
  );
}

function workingLabel(diff: GeometryDiff, props: PartProps): string {
  if (diff.state !== "working") return "";
  if (diff.step === "preparing") return uiText("designVersions.preparingDiff");
  if (diff.step === "aligning")
    return uiText("designVersions.aligningDiff", {
      compare: props.names.compare,
      reference: props.names.reference,
    });
  return uiText("designVersions.measuringDiff", {
    percent: formatNumber(diff.progress ?? 0, { style: "percent", maximumFractionDigits: 0 }),
  });
}

function describePlacement(matrix: number[], { min, max }: MeshBounds) {
  const [m00, , , , , m11, , , , , m22] = matrix;
  const middle = new Vector3(...min).add(new Vector3(...max)).multiplyScalar(0.5);
  const cosine = Math.min(1, Math.max(-1, (m00 + m11 + m22 - 1) / 2));
  return {
    angle: (Math.acos(cosine) * 180) / Math.PI,
    distance: middle.distanceTo(middle.clone().applyMatrix4(new Matrix4().fromArray(matrix))),
  };
}

function Measured({
  referenceSoup,
  compareSoup,
  ...props
}: PartProps & {
  referenceSoup: Float32Array<ArrayBuffer>;
  compareSoup: Float32Array<ArrayBuffer>;
}) {
  const { chosenPlacement, onSettings } = props;
  const { view, tolerance, showRemoved } = props.settings;
  const [autoAligned, setAutoAligned] = useState(false);
  const placement = chosenPlacement ?? (autoAligned ? "aligned" : "original");
  const [fit, setFit] = useState<SceneFit | null>(null);
  const diff = useGeometryDiff(referenceSoup, compareSoup, placement, props.seams.createWorker);
  const Scene = props.seams.Scene ?? GeometryDiffViewer;
  const [shown, setShown] = useState<Extract<GeometryDiff, { state: "ready" }> | null>(null);
  if (diff.state === "ready" && shown !== diff) setShown(diff);

  const summary = shown && summarizeDeviation(shown.pair, shown.deviations, tolerance);
  const misplaced =
    shown !== null &&
    shown.matrix === null &&
    summary !== null &&
    summary.changedFraction > MISPLACED_FRACTION;
  if (misplaced && placement === "original" && chosenPlacement === null) setAutoAligned(true);
  if (diff.state === "failed")
    return (
      <div className="border-border not-first:border-t p-4">
        <ReadFailure
          title={uiText("designVersions.diffFailed")}
          description={uiText("designVersions.diffFailedDetail")}
        />
      </div>
    );
  const working = diff.state === "working" ? workingLabel(diff, props) : null;
  const alignmentNote = alignmentSentence(
    shown,
    placement,
    chosenPlacement === null,
    misplaced,
    props.names,
  );

  return (
    <div className="grid border-border not-first:border-t @5xl:grid-cols-[minmax(0,1fr)_20rem]">
      <div className="relative h-[38rem] bg-surface-container-low">
        {shown && summary ? (
          <Suspense fallback={<Working label={uiText("designVersions.loadingPreview")} />}>
            <Scene
              pair={shown.pair}
              deviations={shown.deviations}
              matrix={shown.matrix}
              view={view}
              tolerance={tolerance}
              range={summary.range}
              showRemoved={showRemoved}
              names={props.names}
              fitControl={setFit}
            />
          </Suspense>
        ) : (
          <Working label={working ?? ""} />
        )}
        {shown && (
          <SceneControls view={view} onView={(next) => onSettings({ view: next })} fit={fit} />
        )}
        {shown && working && (
          <p
            role="status"
            className="absolute inset-x-0 bottom-3 mx-auto flex w-fit items-center gap-2 rounded-md border border-border bg-card px-3 py-1.5 text-xs text-card-foreground"
          >
            <Loader2 className="size-4 animate-spin" aria-hidden />
            {working}
          </p>
        )}
      </div>
      <div className="flex flex-col gap-5 border-t border-border p-4 @5xl:border-l @5xl:border-t-0">
        {summary && <DiffFigures summary={summary} tolerance={tolerance} />}
        <ViewLegend view={view} summary={summary} tolerance={tolerance} names={props.names} />
        <div className="flex flex-col gap-4 border-t border-border pt-4">
          <ToleranceSelect
            tolerance={tolerance}
            onChange={(next) => onSettings({ tolerance: next })}
          />
          <div className="flex flex-col gap-1.5">
            <div className="flex items-center justify-between gap-3 text-sm">
              <span aria-hidden>{uiText("designVersions.alignParts")}</span>
              <Switch
                checked={placement === "aligned"}
                onChange={(aligned) => props.onPlacement(aligned ? "aligned" : "original")}
                label={uiText("designVersions.alignParts")}
                descriptionId={alignmentNote ? "geometry-alignment-note" : undefined}
                stateLabels={null}
              />
            </div>
            {alignmentNote && (
              <p id="geometry-alignment-note" className="text-xs text-muted-foreground">
                {alignmentNote}
              </p>
            )}
          </div>
          {view === "deviation" && (
            <div className="flex items-center justify-between gap-3 text-sm">
              <span className="flex items-center gap-2" aria-hidden>
                <span className="size-2.5 rounded-full bg-deviation-removed" />
                {uiText("designVersions.showRemoved")}
              </span>
              <Switch
                checked={showRemoved}
                onChange={(next) => onSettings({ showRemoved: next })}
                label={uiText("designVersions.showRemoved")}
                stateLabels={null}
              />
            </div>
          )}
        </div>
      </div>
    </div>
  );
}

function SceneControls({
  view,
  onView,
  fit,
}: {
  view: GeometryDiffView;
  onView: (view: GeometryDiffView) => void;
  fit: SceneFit | null;
}) {
  return (
    <div className="pointer-events-none absolute inset-x-3 top-3 flex items-start justify-between gap-3">
      <div className="pointer-events-auto rounded-lg bg-card">
        <RangeSegments
          label={uiText("designVersions.diffShow")}
          value={view}
          options={[
            { value: "deviation", label: uiText("designVersions.deviationMap") },
            { value: "split", label: uiText("designVersions.viewSideBySide") },
            { value: "overlay", label: uiText("designVersions.overlay") },
          ]}
          onChange={onView}
        />
      </div>
      {fit && (
        <Button
          type="button"
          variant="outline"
          size="icon-sm"
          className="pointer-events-auto bg-card"
          aria-label={uiText("designVersions.fitView")}
          title={uiText("designVersions.fitView")}
          onClick={() => fit.run()}
        >
          <Scan className="size-4" aria-hidden />
        </Button>
      )}
    </div>
  );
}

function DiffFigures({ summary, tolerance }: { summary: DeviationSummary; tolerance: number }) {
  const toleranceText = formatNumber(tolerance, { maximumFractionDigits: 2 });
  const unchanged = summary.maxAdded <= tolerance && summary.maxRemoved <= tolerance;
  return (
    <dl className="grid grid-cols-2 gap-x-4 gap-y-4" aria-live="polite">
      <div className="col-span-2">
        <dt className="text-sm text-muted-foreground">{uiText("designVersions.changedSurface")}</dt>
        <dd className="mt-1">
          <Reading
            size="lg"
            shown={formatNumber(summary.changedFraction, {
              style: "percent",
              maximumFractionDigits: summary.changedFraction < 0.1 ? 1 : 0,
            })}
          />
          <span className="mt-1 block text-xs text-muted-foreground">
            {unchanged
              ? uiText("designVersions.noDifferences", { value: toleranceText })
              : uiText("designVersions.beyondTolerance", { value: toleranceText })}
          </span>
        </dd>
      </div>
      <Figure label={uiText("designVersions.maxAdded")}>
        {summary.maxAdded <= tolerance
          ? "—"
          : summary.addedBeyond
            ? uiText("designVersions.atLeast", { value: `+${millimetres(summary.maxAdded)}` })
            : `+${millimetres(summary.maxAdded)}`}
      </Figure>
      <Figure label={uiText("designVersions.maxRemoved")}>
        {summary.maxRemoved <= tolerance
          ? "—"
          : summary.removedBeyond
            ? uiText("designVersions.atLeast", {
                value: `−${millimetres(summary.maxRemoved)}`,
              })
            : `−${millimetres(summary.maxRemoved)}`}
      </Figure>
      <Figure label={uiText("designVersions.volume")} wide>
        {volume(summary.referenceVolume)} → {volume(summary.compareVolume)}
      </Figure>
    </dl>
  );
}

function ViewLegend({
  view,
  summary,
  tolerance,
  names,
}: {
  view: GeometryDiffView;
  summary: DeviationSummary | null;
  tolerance: number;
  names: DiffNames;
}) {
  return view === "overlay" ? (
    <p className="text-xs text-muted-foreground">
      {uiText("designVersions.overlayLegend", {
        reference: names.reference,
        compare: names.compare,
      })}
    </p>
  ) : (
    <div className="flex flex-col gap-2">
      {summary && <Legend tolerance={tolerance} range={summary.range} />}
      {view === "split" && (
        <p className="text-xs text-muted-foreground">
          {uiText("designVersions.splitLegend", {
            reference: names.reference,
            compare: names.compare,
          })}
        </p>
      )}
    </div>
  );
}

function ToleranceSelect({
  tolerance,
  onChange,
}: {
  tolerance: DeviationTolerance;
  onChange: (tolerance: DeviationTolerance) => void;
}) {
  return (
    <label className="flex items-center justify-between gap-3 text-sm">
      {uiText("designVersions.tolerance")}
      <select
        value={tolerance}
        onChange={(event) => {
          const chosen = Number(event.target.value);
          if (isDeviationTolerance(chosen)) onChange(chosen);
        }}
        className="h-9 rounded-md border border-field-edge bg-field-surface px-3 text-sm text-foreground"
      >
        {DEVIATION_TOLERANCES.map((value) => (
          <option key={value} value={value}>
            {uiText("designVersions.toleranceValue", {
              value: formatNumber(value, { maximumFractionDigits: 2 }),
            })}
          </option>
        ))}
      </select>
    </label>
  );
}

function alignmentSentence(
  shown: MeasuredDiff | null,
  placement: GeometryPlacement,
  autoAligned: boolean,
  misplaced: boolean,
  names: DiffNames,
): string | null {
  if (placement === "original")
    return misplaced ? uiText("designVersions.alignAdvice", { compare: names.compare }) : null;
  if (!shown?.matrix || shown.residual === null) return null;
  const { angle, distance } = describePlacement(shown.matrix, shown.pair.compare.bounds);
  const moved =
    distance < 0.05 && angle < 0.5
      ? uiText("designVersions.alignedKept")
      : [
          uiText("designVersions.alignedBy", {
            distance: formatNumber(distance, { maximumFractionDigits: 1 }),
            angle: formatNumber(angle, { maximumFractionDigits: 0 }),
          }),
          shown.residual >= 0.01
            ? uiText("designVersions.alignedResidual", {
                residual: formatNumber(shown.residual, { maximumFractionDigits: 2 }),
              })
            : null,
        ]
          .filter(Boolean)
          .join(" ");
  return autoAligned
    ? `${uiText("designVersions.alignedAutomatically", { compare: names.compare })} ${moved}`
    : moved;
}

function Figure({
  label,
  wide = false,
  children,
}: {
  label: string;
  wide?: boolean;
  children: React.ReactNode;
}) {
  return (
    <div className={wide ? "col-span-2" : undefined}>
      <dt className="text-xs text-muted-foreground">{label}</dt>
      <dd className="mt-1 text-base font-semibold tabular-nums">{children}</dd>
    </div>
  );
}

function Legend({ tolerance, range }: { tolerance: number; range: number }) {
  const value = (amount: number) => formatNumber(amount, { maximumFractionDigits: 2 });
  return (
    <figure
      dir="ltr"
      className="flex flex-col gap-1.5"
      aria-label={uiText("designVersions.legend")}
    >
      <div className="h-2.5 rounded-full bg-deviation-scale" aria-hidden />
      <div className="grid grid-cols-3 text-xs tabular-nums text-muted-foreground">
        <span>−{value(range)}</span>
        <span className="text-center">±{value(tolerance)}</span>
        <span className="text-end">+{uiText("{value1} mm", { value1: value(range) })}</span>
      </div>
      <figcaption className="grid grid-cols-3 text-xs">
        <span>{uiText("designVersions.legendRemoved")}</span>
        <span className="text-center">{uiText("designVersions.legendSame")}</span>
        <span className="text-end">{uiText("designVersions.legendAdded")}</span>
      </figcaption>
    </figure>
  );
}
