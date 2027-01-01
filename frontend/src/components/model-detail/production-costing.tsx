import type { GcodePlateMetadata } from "@/lib/api/plates";
import { useGcodePlates } from "@/lib/queries/file-plates";
import {
  useEffect,
  useRef,
  useState,
  type ComponentProps,
  type FormEvent,
  type ReactNode,
  type Ref,
} from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { ConfirmModal } from "@/components/ui/confirm-modal";
import { FormField } from "@/components/ui/form-field";
import { Input, inputClasses } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/error-state";
import {
  productionCostOptions,
  productionCostsKey,
  useProductionCostCommands,
} from "@/features/library/model-detail";
import { parseApiError, userMessage } from "@/lib/errors";
import { spoolmanErrorMessage } from "@/lib/spoolman-failures";
import { formatMoney } from "@/lib/currency";
import { formatDuration, formatGrams, formatNumber } from "@/lib/format";
import { uiText } from "@/lib/locale";
import { usePrinters, useSpoolmanStatus, useSpools } from "@/lib/queries";
import { filamentProfilesOptions, printerProfilesOptions } from "@/lib/queries/profiles";
import { getSessionVersion, requireSessionVersion } from "@/lib/session-transport";
import { queryKeys } from "@/lib/query-client";
import { previewArtifactBudget, writeArtifactBudget } from "@/lib/api/expense-catalog";
import {
  BudgetBreakdown,
  CommandFeedback,
  ExpenseSelectionEditor,
  budgetScopes,
  expenseDraft,
  selectionsFor,
  validExpenseDraft,
  catalogText,
  DecimalField,
} from "@/features/printers/budget";
import { useUiLocale } from "@/lib/i18n";
import { expenseFields } from "@/lib/printer-expenses";
import { toast } from "@/lib/toast";
import type { FileRead, ModelPrintJobRead } from "@/types";
import type { EditingBase } from "@/types/editing";
import type {
  ArtifactBudgetDraft,
  ArtifactBudgetQuote,
  ArtifactBudgetWrite,
  ArtifactCostingRead,
  CostedMaterial,
  PieceCosts,
  PricingRates,
  ProductionInputs,
} from "@/types/production-costing";
import { InspectorSection, SoftCard } from "./inspector-section";
import { summarizePrintEstimate } from "./print-estimate";
import {
  embeddedRatePerKg,
  matchFilamentPreset,
  matchingPrinterPresets,
  previewPieceCosts,
} from "./costing-defaults";
import { fileLabel, revisionLabel } from "./file-label";
import { EstimatesElsewhere, OtherEstimates, type EstimateLinks } from "./other-estimates";
import { Link } from "@/lib/link";

type PlateCostInput = {
  fileId: number;
  number: number;
  metadata: GcodePlateMetadata;
};

type MaterialDraft = {
  key: number;
  name: string;
  grams: string;
  rate: string | null;
  spoolId: number | null;
};
type Draft = {
  pieces: string;
  minutes: string;
  materials: MaterialDraft[];
  printer: ProductionInputs["printer"] | undefined;
};

function blankMaterial(key: number): MaterialDraft {
  return { key, name: "", grams: "", rate: "", spoolId: null };
}

/** The estimate a new draft starts from when the file itself carries one. */
type DefaultEstimate = {
  time: number | null;
  grams: number | null;
  plateMetadata: GcodePlateMetadata[];
};

function makeDraft(
  file: FileRead,
  row: ArtifactCostingRead,
  plate: PlateCostInput | undefined,
  fileEstimate: DefaultEstimate | null,
): Draft {
  const saved = row.estimate;
  if (saved) {
    return {
      pieces: String(saved.pieces),
      minutes: String(saved.print_minutes),
      materials: saved.materials.map((line, key) => ({
        key,
        name: line.name,
        grams: String(line.grams),
        rate: String(line.cost_per_kg),
        spoolId: line.spool_id,
      })),
      printer: saved.printer,
    };
  }
  const metadata = plate?.metadata ?? fileEstimate?.plateMetadata[0] ?? file.metadata;
  const grams = plate
    ? plate.metadata.filament_weight_g
    : fileEstimate
      ? fileEstimate.grams
      : metadata?.filament_weight_g;
  const time = plate
    ? plate.metadata.estimated_time_s
    : fileEstimate
      ? fileEstimate.time
      : metadata?.estimated_time_s;
  return {
    pieces: "1",
    minutes: time == null ? "" : String(Math.round((time / 60) * 100) / 100),
    materials: [
      {
        ...blankMaterial(0),
        name:
          row.multiple_filaments || ((fileEstimate?.plateMetadata.length ?? 0) > 1 && !plate)
            ? uiText("Filament")
            : [metadata?.material_brand, metadata?.material_type].filter(Boolean).join(" ") ||
              (grams == null ? "" : uiText("Filament")),
        rate: null,
        grams: grams == null ? "" : String(grams),
      },
    ],
    printer: undefined,
  };
}

function numberInRange(value: string, minimum: number, maximum: number) {
  if (!value.trim()) return null;
  const number = Number(value);
  return Number.isFinite(number) && number >= minimum && number <= maximum ? number : null;
}

function toEstimate(draft: Draft, rates: PricingRates): ProductionInputs | null {
  const pieces = numberInRange(draft.pieces, 1, 100000);
  const minutes = numberInRange(draft.minutes, 0, 1000000);
  if (pieces === null || !Number.isInteger(pieces) || minutes === null) return null;
  const materials: CostedMaterial[] = [];
  for (const line of draft.materials) {
    const grams = numberInRange(line.grams, 0, 1000000);
    const rate = numberInRange(line.rate ?? "", 0, 1000000);
    if (!line.name.trim() || grams === null || rate === null) return null;
    materials.push({ name: line.name.trim(), grams, cost_per_kg: rate, spool_id: line.spoolId });
  }
  return {
    pieces,
    print_minutes: minutes,
    materials,
    printer: draft.printer ?? null,
    pricing: rates,
  };
}

type LegacyComponent =
  | "material"
  | "electricity"
  | "amortization"
  | "maintenance"
  | "extra"
  | "reprints";

const costComponents = [
  ["material", "Filament", "bg-chart-1"],
  ["electricity", "Electricity", "bg-chart-2"],
  ["amortization", "Amortization", "bg-chart-3"],
  ["maintenance", "Maintenance", "bg-chart-4"],
  ["extra", "Additional hourly costs", "bg-chart-5"],
  ["reprints", "Expected reprints", "bg-muted-foreground"],
] as const satisfies readonly [LegacyComponent, string, string][];

function CostBreakdown({
  estimate,
  costs,
  preview = false,
}: {
  estimate: ArtifactCostingRead["estimate"];
  costs: PieceCosts | null;
  preview?: boolean;
}) {
  if (estimate && "budget_version" in estimate && costs?.budget) {
    return <BudgetBreakdown estimate={estimate} amounts={costs.budget} preview={preview} />;
  }
  const title = uiText(preview ? "Production cost preview" : "Production cost breakdown");
  if (!estimate || !costs) {
    return (
      <InspectorSection title={title}>
        <p className="px-1 text-sm text-muted-foreground">
          {uiText("No production estimate saved for this artifact.")}
        </p>
      </InspectorSection>
    );
  }

  const money = (value: number) => formatMoney(value, estimate.currency);
  const percent = (value: number) =>
    formatNumber(value, { style: "percent", maximumFractionDigits: 0 });
  const hasMachine = estimate.printer !== null;
  const components = costComponents.filter(([key]) =>
    key === "reprints" ? costs.reprints > 0 : hasMachine || key === "material",
  );
  const total = components.reduce((sum, [key]) => sum + costs[key], 0);
  const pricingPercent = (rate: number) =>
    formatNumber(rate / 100, { style: "percent", maximumFractionDigits: 2 });
  const charge = [
    [uiText("Profit margin (%)"), pricingPercent(estimate.pricing.margin_percent)],
    [uiText("Price before tax"), money(costs.price_before_tax)],
    [
      uiText("Tax ({value1})", { value1: pricingPercent(estimate.pricing.tax_percent) }),
      money(costs.tax),
    ],
    [uiText("Print time"), formatDuration(estimate.print_minutes * 60)],
  ];

  const wholePrint = [
    [uiText("Filament"), costs.material],
    [uiText("Production cost"), costs.production],
  ] as const;

  return (
    <InspectorSection title={title}>
      <SoftCard className="divide-y-0 p-3">
        <dl aria-label={uiText("Cost per piece")} className="space-y-3 text-sm">
          <div className="rounded-md border border-outline-variant bg-surface-container-low p-3">
            <dt className="text-sm text-muted-foreground">{uiText("Final price")}</dt>
            <dd className="text-3xl font-semibold tracking-tight tabular-nums">
              {money(costs.final_price)}
            </dd>
            <dd className="mt-1 text-xs text-muted-foreground">
              {uiText("{value1} to make · {value2} profit per piece", {
                value1: money(costs.production),
                value2: money(costs.profit),
              })}
            </dd>
          </div>

          <div className="space-y-1.5">
            <div className="flex flex-wrap justify-between gap-x-2 font-semibold">
              <dt>
                {uiText("Production cost")}
                {estimate.pieces > 1 && (
                  <span className="font-normal text-muted-foreground">
                    {" · "}
                    {catalogText("piece")}
                  </span>
                )}
              </dt>
              <dd className="tabular-nums">{money(costs.production)}</dd>
            </div>
            <div aria-hidden="true" className="flex h-3 overflow-hidden rounded-full bg-muted">
              {total > 0 &&
                components
                  .filter(([key]) => costs[key] > 0)
                  .map(([key, , color]) => (
                    <span
                      key={key}
                      className={`h-full ${color} [&+&]:border-s [&+&]:border-card`}
                      style={{ width: `${(costs[key] / total) * 100}%` }}
                    />
                  ))}
            </div>
            {components.map(([key, label, color]) => (
              <div
                key={key}
                className="grid grid-cols-[minmax(0,1fr)_auto_2.75rem] items-baseline gap-2"
              >
                <dt className="flex min-w-0 items-center gap-2">
                  <span aria-hidden="true" className={`size-2 shrink-0 rounded-sm ${color}`} />
                  <span>{uiText(label)}</span>
                </dt>
                <dd className="text-end font-medium tabular-nums">{money(costs[key])}</dd>
                <dd className="text-end text-xs tabular-nums text-muted-foreground">
                  {total > 0 ? percent(costs[key] / total) : "—"}
                </dd>
              </div>
            ))}
          </div>

          <div className="space-y-1.5 border-t border-border pt-3">
            {charge.map(([label, value]) => (
              <div key={label} className="flex flex-wrap justify-between gap-x-2">
                <dt className="text-muted-foreground">{label}</dt>
                <dd className="font-medium tabular-nums">{value}</dd>
              </div>
            ))}
          </div>
        </dl>
        {estimate.pieces > 1 && (
          <div className="mt-3 space-y-1.5 border-t border-border pt-3 text-sm">
            <h3 className="font-semibold">
              {uiText("costReports.perPrint")}
              <span className="font-normal text-muted-foreground">
                {" · "}
                {uiText("Pieces per print")}: {formatNumber(estimate.pieces)}
              </span>
            </h3>
            <dl aria-label={uiText("costReports.perPrint")} className="space-y-1.5">
              {wholePrint.map(([label, piece]) => (
                <div key={label} className="flex flex-wrap justify-between gap-x-2">
                  <dt className="text-muted-foreground">{label}</dt>
                  <dd className="font-medium tabular-nums">{money(piece * estimate.pieces)}</dd>
                </div>
              ))}
            </dl>
          </div>
        )}
        {!hasMachine && (
          <p className="mt-3 border-t border-border pt-3 text-xs text-muted-foreground">
            {uiText("Machine expenses are excluded.")}{" "}
            {uiText("Set operating costs in Profiles → Printers to include machine expenses.")}
          </p>
        )}
      </SoftCard>
    </InspectorSection>
  );
}

function FocusableBreakdown({
  ref,
  ...breakdown
}: ComponentProps<typeof CostBreakdown> & { ref: Ref<HTMLDivElement> }) {
  return (
    <div
      ref={ref}
      role="group"
      tabIndex={-1}
      aria-label={uiText(
        breakdown.preview ? "Production cost preview" : "Production cost breakdown",
      )}
      className="scroll-mt-20 rounded-lg outline-none focus-visible:ring-2 focus-visible:ring-ring"
    >
      <CostBreakdown {...breakdown} />
    </div>
  );
}

export function ProductionCosting({
  modelId,
  files,
  modelFiles = files,
  versionOf = () => null,
  onOpenFile,
  initialFileId,
  plateEstimate,
  jobs,
  canEdit,
  admin,
  onAddRevision,
  onFiles,
}: {
  modelId: number;
  files: FileRead[];
  modelFiles?: FileRead[];
  versionOf?: (file: FileRead) => string | null;
  onOpenFile?: (file: FileRead) => void;
  initialFileId: number | null;
  plateEstimate?: PlateCostInput;
  jobs: ModelPrintJobRead[];
  canEdit: boolean;
  admin: boolean;
  onAddRevision?: () => void;
  onFiles?: () => void;
}) {
  const [picked, setPicked] = useState({ over: initialFileId, id: initialFileId });
  const selected = picked.over === initialFileId ? picked.id : initialFileId;
  const pick = (id: number) => setPicked({ over: initialFileId, id });
  const file = files.find((item) => item.id === selected) ?? files[0];
  const links: EstimateLinks = {
    modelFiles,
    versionOf,
    onOpen: (item) => (files.includes(item) ? pick(item.id) : onOpenFile?.(item)),
  };

  if (!file)
    return (
      <section className="space-y-3">
        <h2 className="text-base font-semibold">{uiText("Cost estimate")}</h2>
        <p className="text-sm text-muted-foreground">
          {uiText("Add an STL or G-code file to estimate production costs.")}
        </p>
        {modelFiles[0] && (
          <EstimatesElsewhere modelId={modelId} through={modelFiles[0]} {...links} />
        )}
        <div className="flex flex-wrap gap-2">
          {onAddRevision && (
            <Button size="sm" onClick={onAddRevision}>
              {uiText("Add revision")}
            </Button>
          )}
          {onFiles && (
            <Button size="sm" variant="outline" onClick={onFiles}>
              {uiText("View source files")}
            </Button>
          )}
        </div>
      </section>
    );
  return (
    <div className="space-y-5">
      {files.length > 1 && (
        <div className="flex min-w-0 items-center gap-2.5">
          <label htmlFor="costing-file" className="text-sm text-muted-foreground">
            {uiText("File")}
          </label>
          <select
            id="costing-file"
            className={`${inputClasses} h-8 min-w-0 max-w-full flex-1`}
            value={file.id}
            onChange={(event) => pick(Number(event.target.value))}
          >
            {files.map((item) => (
              <option key={item.id} value={item.id}>
                {fileLabel(item)}
              </option>
            ))}
          </select>
        </div>
      )}
      <ArtifactEstimate
        key={`${modelId}:${file.id}:${getSessionVersion()}`}
        modelId={modelId}
        file={file}
        elsewhere={links}
        plate={plateEstimate?.fileId === file.id ? plateEstimate : undefined}
        jobs={jobs}
        canEdit={canEdit}
        admin={admin}
      />
    </div>
  );
}

function ArtifactEstimate({
  modelId,
  file,
  elsewhere,
  plate,
  jobs,
  canEdit,
  admin,
}: {
  modelId: number;
  file: FileRead;
  elsewhere: EstimateLinks;
  plate?: PlateCostInput;
  jobs: ModelPrintJobRead[];
  canEdit: boolean;
  admin: boolean;
}) {
  useUiLocale();
  const options = productionCostOptions(modelId, file.id);
  const query = useQuery(options);
  const client = useQueryClient();
  const budgetSave = useMutation({
    retry: false,
    mutationFn: async ({
      draft,
      base,
      session,
    }: {
      draft: ArtifactBudgetWrite;
      base: EditingBase;
      session: number;
    }) => {
      await client.cancelQueries({ queryKey: options.queryKey, exact: true });
      requireSessionVersion(session);
      return writeArtifactBudget(modelId, file.id, draft, base);
    },
    onSuccess: async (receipt, { session }) => {
      await client.cancelQueries({ queryKey: options.queryKey, exact: true });
      requireSessionVersion(session);
      client.setQueryData(options.queryKey, receipt);
      void client.invalidateQueries({ queryKey: productionCostsKey(modelId) });
      void client.invalidateQueries({ queryKey: queryKeys.model(modelId), exact: true });
    },
  });
  const commands = useProductionCostCommands(modelId, file.id);
  // A sliced archive's whole-file metadata is not an estimate; its plates are.
  const plates = useGcodePlates(
    modelId,
    file.original_filename.toLowerCase().endsWith(".3mf") ? file.id : null,
  );
  const summary = summarizePrintEstimate(file, plates);
  const fileEstimate: DefaultEstimate | null =
    summary.kind === "single" || summary.kind === "plates"
      ? {
          time: summary.time,
          grams: summary.weight,
          plateMetadata: plates?.plate_metadata.map((entry) => entry.metadata) ?? [],
        }
      : null;
  // The form restarts from the server's row after every confirmed write.
  const [formVersion, setFormVersion] = useState(0);
  const [clearBase, setClearBase] = useState<ArtifactCostingRead | null>(null);
  const [reviewRequired, setReviewRequired] = useState(false);
  const [message, setMessage] = useState<string | null>(null);

  const [reviewCandidate, setReviewCandidate] = useState<ArtifactCostingRead | null>(null);
  const [quoteGeneration, setQuoteGeneration] = useState(0);
  const [reviewedBase, setReviewedBase] = useState<ArtifactCostingRead | null>(null);
  const saving = commands.save.isPending || budgetSave.isPending;

  function requestReview() {
    setQuoteGeneration((generation) => generation + 1);
    setReviewCandidate(null);
    setReviewRequired(true);
  }

  function acceptReview(current: ArtifactCostingRead) {
    setReviewedBase(current);
    setReviewCandidate(null);
    setMessage(null);
    setReviewRequired(false);
  }

  function restartFromSaved() {
    setReviewedBase(null);
    setReviewCandidate(null);
    setReviewRequired(false);
    setMessage(null);
    setFormVersion((version) => version + 1);
  }

  async function persist(
    estimate: ProductionInputs | ArtifactBudgetWrite | null,
    base: EditingBase,
  ) {
    setMessage(null);
    const session = getSessionVersion();
    try {
      if (estimate && "budget_version" in estimate) {
        await budgetSave.mutateAsync({ draft: estimate, base, session });
      } else {
        await commands.save.mutateAsync({ estimate, base, session });
      }
      requireSessionVersion(session);
      setClearBase(null);
      restartFromSaved();
      toast.success(
        uiText(
          estimate && (!("budget_version" in estimate) || estimate.estimate)
            ? "Production estimate saved."
            : "Production estimate cleared.",
        ),
      );
    } catch (error) {
      if (session !== getSessionVersion()) return;
      const parsed = parseApiError(error);
      setClearBase(null);
      if (
        parsed.status === 412 ||
        parsed.status === 428 ||
        parsed.status === 0 ||
        parsed.status >= 500
      ) {
        requestReview();
      }
      setMessage(
        parsed.code === "expense_item_unavailable"
          ? catalogText("unavailable")
          : userMessage(error),
      );
    }
  }

  if (query.isError && !query.data)
    return <ErrorState message={userMessage(query.error)} onRetry={() => void query.refetch()} />;
  const row = query.data;
  if (!row) return <Skeleton className="h-40" />;

  return (
    <div className="space-y-5">
      <OtherEstimates
        ids={row.other_estimate_file_ids ?? []}
        help={uiText(
          row.estimate ? "costing.otherEstimatesHelp" : "costing.onlyOtherEstimatesHelp",
        )}
        {...elsewhere}
      />
      {canEdit ? (
        <EstimateForm
          key={`${file.id}-${formVersion}`}
          file={file}
          plate={plate}
          fileEstimate={fileEstimate}
          row={row}
          jobs={jobs}
          admin={admin}
          blocked={reviewRequired}
          saving={saving}
          reviewedBase={reviewedBase}
          quoteGeneration={quoteGeneration}
          onQuoteConflict={requestReview}
          onRestart={restartFromSaved}
          messages={
            <>
              {message && (
                <p role="alert" className="text-sm text-destructive">
                  {message}
                </p>
              )}
              {reviewRequired && (
                <div role="status" className="space-y-2 rounded-lg border p-3 text-sm">
                  <p>
                    {uiText(
                      "Review the current estimate before saving again. Your draft is preserved.",
                    )}
                  </p>
                  {query.isRefetchError && (
                    <p role="alert" className="text-destructive">
                      {userMessage(query.error)}
                    </p>
                  )}
                  {reviewCandidate ? (
                    <div className="flex flex-wrap gap-2">
                      <Button type="button" variant="outline" size="sm" onClick={restartFromSaved}>
                        {catalogText("discardDraft")}
                      </Button>
                      <Button type="button" size="sm" onClick={() => acceptReview(reviewCandidate)}>
                        {catalogText("keepDraft")}
                      </Button>
                    </div>
                  ) : (
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      disabled={query.isFetching}
                      onClick={async () => {
                        const current = await query.refetch();
                        if (current.isSuccess) {
                          if (current.data.estimate && "budget_version" in current.data.estimate) {
                            setReviewCandidate(current.data);
                          } else {
                            acceptReview(current.data);
                          }
                        }
                      }}
                    >
                      {uiText("Review current estimate")}
                    </Button>
                  )}
                </div>
              )}
            </>
          }
          onClear={row.estimate ? () => setClearBase(row) : undefined}
          onSave={(estimate, base) => void persist(estimate, base)}
        />
      ) : (
        <CostBreakdown estimate={row.estimate} costs={row.costs} />
      )}
      <ConfirmModal
        open={canEdit && clearBase !== null}
        onClose={() => setClearBase(null)}
        onConfirm={() => {
          if (clearBase) {
            const estimate = clearBase.estimate;
            void persist(
              estimate && "budget_version" in estimate
                ? { budget_version: 2, estimate: null }
                : null,
              clearBase,
            );
          }
        }}
        busy={saving}
        title={uiText("Clear production estimate?")}
        description={uiText("This removes the saved costing inputs for this artifact.")}
        confirmLabel={uiText("Clear estimate")}
      />
    </div>
  );
}

function fillUntouched(draft: Draft, before: Draft, analysed: Draft): Draft {
  return {
    ...draft,
    minutes: draft.minutes === before.minutes ? analysed.minutes : draft.minutes,
    materials: draft.materials.map((line) => {
      const blank = before.materials.find(({ key }) => key === line.key);
      const read = analysed.materials.find(({ key }) => key === line.key);
      if (!blank || !read) return line;
      return {
        ...line,
        name: line.name === blank.name ? read.name : line.name,
        grams: line.grams === blank.grams ? read.grams : line.grams,
      };
    }),
  };
}

function useEstimateDraft(
  file: FileRead,
  row: ArtifactCostingRead,
  plate: PlateCostInput | undefined,
  fileEstimate: DefaultEstimate | null,
) {
  const [initialDraft, setInitialDraft] = useState(() => makeDraft(file, row, plate, fileEstimate));
  const [draft, setDraft] = useState(initialDraft);
  const [nextKey, setNextKey] = useState(draft.materials.length);
  const [estimateRead, setEstimateRead] = useState(fileEstimate !== null);
  if (!estimateRead && fileEstimate !== null) {
    setEstimateRead(true);
    const analysed = makeDraft(file, row, plate, fileEstimate);
    setInitialDraft(analysed);
    setDraft(draft === initialDraft ? analysed : fillUntouched(draft, initialDraft, analysed));
  }
  return { initialDraft, draft, setDraft, nextKey, setNextKey };
}

function EstimateForm({
  file,
  plate,
  fileEstimate,
  row,
  jobs,
  admin,
  blocked,
  saving,
  reviewedBase,
  onQuoteConflict,
  quoteGeneration,
  onRestart,
  messages,
  onClear,
  onSave,
}: {
  file: FileRead;
  plate?: PlateCostInput;
  fileEstimate: DefaultEstimate | null;
  row: ArtifactCostingRead;
  jobs: ModelPrintJobRead[];
  admin: boolean;
  blocked: boolean;
  saving: boolean;
  reviewedBase: ArtifactCostingRead | null;
  onQuoteConflict: () => void;
  quoteGeneration: number;
  onRestart: () => void;
  messages: ReactNode;
  onClear?: () => void;
  onSave: (estimate: ProductionInputs | ArtifactBudgetWrite, base: EditingBase) => void;
}) {
  const [initialRow] = useState(row);
  const initialBudget =
    initialRow.estimate && "budget_version" in initialRow.estimate
      ? initialRow.estimate.budget
      : undefined;
  const currentBudget = row.estimate !== null && "budget_version" in row.estimate;
  const [expanded, setExpanded] = useState(!!initialBudget);
  const useBudget = expanded || currentBudget;
  const [extras, setExtras] = useState(() => expenseDraft(initialBudget?.lines));
  const [commission, setCommission] = useState(initialBudget?.commission_rate ?? "0");
  const [pricingEdits, setPricingEdits] = useState<{ margin?: string; tax?: string }>({});
  const [quote, setQuote] = useState<{ identity: string; receipt: ArtifactBudgetQuote } | null>(
    null,
  );
  const [quoteError, setQuoteError] = useState<Error | null>(null);
  const [quoteMessage, setQuoteMessage] = useState<string | null>(null);
  const [quoting, setQuoting] = useState(false);
  const previewRequest = useRef<AbortController | null>(null);
  const breakdown = useRef<HTMLDivElement>(null);
  useEffect(() => () => previewRequest.current?.abort(), []);
  const [estimatePlate] = useState(() => (row.estimate ? undefined : plate));
  const { initialDraft, draft, setDraft, nextKey, setNextKey } = useEstimateDraft(
    file,
    initialRow,
    estimatePlate,
    fileEstimate,
  );
  const [editingInputs, setEditingInputs] = useState(false);
  const [manualPrinterChoice, setManualPrinterChoice] = useState<string | null>(null);
  // Where each material's rate came from, until the reader types over it.
  const [rateOrigins, setRateOrigins] = useState<Record<number, { value: string; label: string }>>(
    {},
  );
  const currency = initialRow.estimate?.currency ?? initialRow.currency;
  const currencyChanged = currency !== (row.estimate?.currency ?? row.currency);
  const editBase = reviewedBase ?? initialRow;
  const sameCurrency = currency === row.currency;
  const filamentProfilesQuery = useQuery(filamentProfilesOptions());
  const filamentProfiles = filamentProfilesQuery.data ?? [];
  const printerProfilesQuery = useQuery(printerProfilesOptions());
  const printerProfiles = printerProfilesQuery.data ?? [];
  const printers = usePrinters({ enabled: admin && sameCurrency });
  const spoolman = useSpoolmanStatus({ enabled: admin });
  const spoolsQuery = useSpools({ enabled: admin && spoolman.data?.enabled === true });
  const spools = spoolsQuery.data ?? [];
  // A source that failed to load is not an empty one: say so and offer Retry.
  const failedSources = [filamentProfilesQuery, printerProfilesQuery, printers, spoolsQuery].filter(
    (query) => query.isError,
  );
  const measured = jobs.find(
    (job) => job.file_id === file.id && job.state === "completed" && job.actual_duration_s != null,
  );
  const duration = measured?.actual_duration_s;
  const defaults = initialRow.estimate?.pricing ??
    initialRow.pricing_defaults ?? { margin_percent: 0, tax_percent: 0 };
  const margin = pricingEdits.margin ?? String(defaults.margin_percent);
  const tax = pricingEdits.tax ?? String(defaults.tax_percent);
  const rates = useBudget ? { margin_percent: Number(margin), tax_percent: Number(tax) } : defaults;
  const plateMetadata = estimatePlate
    ? [estimatePlate.metadata]
    : (fileEstimate?.plateMetadata ?? []);
  const metadata = plateMetadata[0] ?? file.metadata;
  const pickedFilament =
    sameCurrency && !row.multiple_filaments && plateMetadata.length <= 1
      ? matchFilamentPreset(filamentProfiles, metadata ?? undefined)
      : undefined;
  const embeddedRate = file.original_filename.toLowerCase().endsWith(".3mf")
    ? embeddedRatePerKg(plateMetadata)
    : embeddedRatePerKg([
        {
          filament_cost: row.slicer_filament_cost,
          filament_weight_g: file.metadata?.filament_weight_g,
        },
      ]);
  const suggestedRate = pickedFilament?.cost_per_kg ?? embeddedRate;
  const lastPrinterId = jobs.find(
    (job) => job.file_id === file.id && job.state === "completed",
  )?.printer_id;
  const profileChoices = printerProfiles.flatMap((profile) =>
    profile.expenses
      ? [{ ...profile, value: String(profile.id), profile, expenses: profile.expenses }]
      : [],
  );
  const linkedPrinters = (admin ? (printers.data ?? []) : []).flatMap((device) => {
    const choice = profileChoices.find(({ id }) => id === device.cost_profile_id);
    if (!choice) return [];
    return [
      {
        ...choice,
        id: device.id,
        value: `printer-${device.id}`,
        name: device.name,
        printer_model: device.model_name ?? device.detected_model ?? choice.printer_model,
      },
    ];
  });
  const model = metadata?.printer_model ?? file.metadata?.printer_model;
  const nozzle = metadata?.nozzle_diameter_mm ?? file.metadata?.nozzle_diameter_mm;
  const linkedMatches =
    lastPrinterId == null ? matchingPrinterPresets(linkedPrinters, model, nozzle) : [];
  const matches = linkedMatches.length
    ? linkedMatches
    : matchingPrinterPresets(profileChoices, model, nozzle);
  const pickedPrinter =
    linkedPrinters.find(({ id }) => id === lastPrinterId) ??
    (matches.length === 1 ? matches[0] : undefined);
  const printer =
    draft.printer === undefined
      ? sameCurrency && pickedPrinter
        ? { name: pickedPrinter.name, expenses: pickedPrinter.expenses }
        : null
      : draft.printer;
  const materials = draft.materials.map((line) => ({
    ...line,
    autoRate: line.rate === null,
    rate: line.rate ?? (suggestedRate == null ? "" : String(Number(suggestedRate.toFixed(4)))),
  }));
  const estimate = toEstimate({ ...draft, printer, materials }, rates);
  const preview =
    !useBudget && estimate !== null && (row.estimate === null || draft !== initialDraft);
  const budgetDraft: ArtifactBudgetDraft | null =
    useBudget && estimate
      ? {
          budget_version: 2,
          estimate,
          budget: { commission_rate: commission, lines: selectionsFor(extras, budgetScopes) },
        }
      : null;
  const quoteIdentity = budgetDraft
    ? JSON.stringify({
        draft: budgetDraft,
        currency,
        quoteGeneration,
        edit_epoch: editBase.edit_epoch,
        edit_version: editBase.edit_version,
      })
    : null;
  const currentQuote = quote?.identity === quoteIdentity ? quote?.receipt : undefined;
  const fromFile = !row.estimate;
  const fileOrigin = estimatePlate
    ? uiText("modelDetail.plateCostSource", {
        value1: String(estimatePlate.number).padStart(2, "0"),
      })
    : fromFile && file.file_type === "gcode"
      ? uiText("From the G-code")
      : row.estimate
        ? uiText("Saved estimate")
        : null;
  const printerChoices = [...linkedPrinters, ...profileChoices];
  const savedChoices = printerChoices.filter((choice) => choice.name === printer?.name);
  const selectedPrinter =
    draft.printer === undefined
      ? pickedPrinter
      : manualPrinterChoice === null
        ? savedChoices.length === 1
          ? savedChoices[0]
          : undefined
        : printerChoices.find(({ value }) => value === manualPrinterChoice);
  const updatedPrinter =
    sameCurrency &&
    printer &&
    selectedPrinter &&
    expenseFields.some(({ key }) => printer.expenses[key] !== selectedPrinter.expenses[key])
      ? selectedPrinter
      : undefined;

  function applyPrinter(choice: (typeof printerChoices)[number]) {
    setManualPrinterChoice(choice.value);
    setDraft({ ...draft, printer: { name: choice.name, expenses: choice.expenses } });
  }

  function updateMaterial(key: number, patch: Partial<MaterialDraft>) {
    setDraft((old) => ({
      ...old,
      materials: old.materials.map((line) => (line.key === key ? { ...line, ...patch } : line)),
    }));
  }

  function clearRateOrigin(key: number) {
    setRateOrigins((old) => {
      const next = { ...old };
      delete next[key];
      return next;
    });
  }

  async function requestQuote(form: HTMLFormElement | null) {
    if (
      !budgetDraft ||
      !quoteIdentity ||
      previewRequest.current ||
      blocked ||
      currencyChanged ||
      saving
    )
      return;
    setQuote(null);
    setQuoteError(null);
    setQuoteMessage(null);
    if (
      !/^[0-9]{1,19}(\.[0-9]{1,6})?$/.test(commission) ||
      numberInRange(margin, 0, 99.99) === null ||
      numberInRange(tax, 0, 100) === null ||
      !form?.checkValidity() ||
      !validExpenseDraft(extras) ||
      Object.values(extras.manual).some((lines) =>
        lines.some((line) => line.kind === "percentage" || line.category === "shipping"),
      )
    ) {
      setQuoteMessage(catalogText("validate"));
      return;
    }
    const controller = new AbortController();
    const session = getSessionVersion();
    previewRequest.current = controller;
    setQuoting(true);
    try {
      const receipt = await previewArtifactBudget(file.id, budgetDraft, controller.signal);
      requireSessionVersion(session);
      if (controller.signal.aborted) return;
      if (
        receipt.edit_epoch !== editBase.edit_epoch ||
        receipt.edit_version !== editBase.edit_version ||
        receipt.estimate.currency !== currency
      ) {
        setQuoteMessage(catalogText("staleQuote"));
        onQuoteConflict();
        return;
      }
      setQuote({ identity: quoteIdentity, receipt });
      breakdown.current?.focus({ preventScroll: true });
      breakdown.current?.scrollIntoView({ block: "start" });
    } catch (error) {
      if (!controller.signal.aborted && getSessionVersion() === session && error instanceof Error) {
        setQuoteError(error);
        const { status, code } = parseApiError(error);
        if (status === 412 && code !== "expense_item_unavailable") onQuoteConflict();
      }
    } finally {
      if (!controller.signal.aborted) {
        previewRequest.current = null;
        setQuoting(false);
      }
    }
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!estimate || blocked || saving || quoting || currencyChanged) return;
    if (useBudget) {
      if (budgetDraft && currentQuote)
        onSave({ ...budgetDraft, preview_hash: currentQuote.preview_hash }, currentQuote);
    } else {
      onSave(estimate, editBase);
    }
  }

  return (
    <form
      aria-label={uiText("Production estimate")}
      className="production-estimate-form space-y-5"
      onSubmit={submit}
    >
      <fieldset disabled={saving || quoting} className="space-y-5">
        <FocusableBreakdown
          ref={breakdown}
          estimate={currentQuote?.estimate ?? (preview ? { ...estimate, currency } : row.estimate)}
          costs={currentQuote?.costs ?? (preview ? previewPieceCosts(estimate) : row.costs)}
          preview={preview || !!currentQuote}
        />
        <InspectorSection
          title={`${uiText("Production estimate")} · ${revisionLabel(file)}`}
          actions={
            <Button
              type="button"
              variant="ghost"
              size="xs"
              onClick={() => setEditingInputs(!editingInputs)}
            >
              {uiText(editingInputs ? "Cost sources" : "Edit inputs")}
            </Button>
          }
        >
          <SoftCard className="divide-y-0">
            <div hidden={editingInputs}>
              <div className="grid grid-cols-2 items-start gap-3 p-4">
                {failedSources.length > 0 && (
                  <ErrorState
                    className="col-span-2"
                    title={uiText("Couldn't load some cost sources.")}
                    message={
                      spoolsQuery.isError && failedSources.length === 1
                        ? spoolmanErrorMessage(spoolsQuery.error)
                        : userMessage(failedSources[0].error)
                    }
                    retryLabel={uiText("Retry")}
                    onRetry={() => {
                      for (const query of failedSources) void query.refetch();
                    }}
                    retrying={failedSources.some((query) => query.isFetching)}
                  />
                )}
                <FormField
                  className="col-span-2"
                  label={uiText("Printer or cost profile")}
                  hint={
                    printer && selectedPrinter && (!row.estimate || manualPrinterChoice)
                      ? uiText("Machine costs from {value1}.", {
                          value1: selectedPrinter.profile.name,
                        })
                      : printer
                        ? uiText("Saved estimate")
                        : undefined
                  }
                >
                  <select
                    className={inputClasses}
                    value={printer ? (selectedPrinter?.value ?? "current") : ""}
                    disabled={!sameCurrency || (printerChoices.length === 0 && !printer)}
                    onChange={(event) => {
                      if (event.target.value === "") {
                        setManualPrinterChoice(null);
                        setDraft({ ...draft, printer: null });
                        return;
                      }
                      const choice = printerChoices.find(
                        ({ value }) => value === event.target.value,
                      );
                      if (!choice) return;
                      applyPrinter(choice);
                    }}
                  >
                    <option value="">{uiText("No machine costs")}</option>
                    {printer && !selectedPrinter && <option value="current">{printer.name}</option>}
                    {linkedPrinters.length > 0 && (
                      <optgroup label={uiText("Printers with cost profiles")}>
                        {linkedPrinters.map(({ value, name }) => (
                          <option key={value} value={value}>
                            {name}
                          </option>
                        ))}
                      </optgroup>
                    )}
                    {profileChoices.length > 0 && (
                      <optgroup label={uiText("Saved printer profiles")}>
                        {profileChoices.map(({ value, name }) => (
                          <option key={value} value={value}>
                            {name}
                          </option>
                        ))}
                      </optgroup>
                    )}
                  </select>
                </FormField>
                {updatedPrinter && (
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    className="col-span-2 justify-self-start"
                    onClick={() => applyPrinter(updatedPrinter)}
                  >
                    {uiText("Apply current printer costs")}
                  </Button>
                )}
                {materials.map((line) => (
                  <div key={line.key} className="col-span-2 space-y-1.5">
                    <p className="text-sm text-foreground">
                      {line.name || uiText("Filament")}
                      {line.grams && ` · ${formatGrams(Number(line.grams))}`}
                      {line.rate &&
                        ` · ${uiText("{value1} {value2}/kg", {
                          value1: formatNumber(Number(line.rate), { maximumFractionDigits: 4 }),
                          value2: currency,
                        })}`}
                    </p>
                    {sameCurrency && (filamentProfiles.length > 0 || spools.length > 0) && (
                      <FormField className="col-span-2" label={uiText("Filament preset or spool")}>
                        <select
                          className={inputClasses}
                          value={
                            rateOrigins[line.key]?.value ??
                            (line.autoRate && pickedFilament ? `preset-${pickedFilament.id}` : "")
                          }
                          onChange={(event) => {
                            const option = event.target.value;
                            const spool = spools.find((item) => option === `spool-${item.id}`);
                            const profile = filamentProfiles.find(
                              (item) => option === `preset-${item.id}`,
                            );
                            if (spool) {
                              updateMaterial(line.key, {
                                name:
                                  [
                                    spool.vendor_name,
                                    spool.filament_name ?? spool.name,
                                    spool.material,
                                  ]
                                    .filter(Boolean)
                                    .join(" ") || uiText("Filament"),
                                rate: spool.cost_per_kg == null ? "" : String(spool.cost_per_kg),
                                spoolId: spool.id,
                              });
                              setRateOrigins((old) => ({
                                ...old,
                                [line.key]: {
                                  value: option,
                                  label: uiText("From Spoolman spool #{id}", { id: spool.id }),
                                },
                              }));
                            } else if (profile) {
                              updateMaterial(line.key, {
                                name: [profile.name, profile.material_type]
                                  .filter(Boolean)
                                  .join(" · "),
                                rate:
                                  profile.cost_per_kg == null ? "" : String(profile.cost_per_kg),
                                spoolId: null,
                              });
                              setRateOrigins((old) => ({
                                ...old,
                                [line.key]: {
                                  value: option,
                                  label: uiText("From the {value1} preset", {
                                    value1: profile.name,
                                  }),
                                },
                              }));
                            }
                          }}
                        >
                          <option value="" disabled>
                            {uiText("Select a preset or spool")}
                          </option>
                          {filamentProfiles.map((item) => (
                            <option key={`preset-${item.id}`} value={`preset-${item.id}`}>
                              {item.name}
                            </option>
                          ))}
                          {spools.map((item) => (
                            <option key={`spool-${item.id}`} value={`spool-${item.id}`}>
                              #{item.id} ·{" "}
                              {[item.filament_name ?? item.name, item.material, item.location]
                                .filter(Boolean)
                                .join(" · ")}
                            </option>
                          ))}
                        </select>
                      </FormField>
                    )}
                  </div>
                ))}
                <p className="col-span-2 text-sm text-muted-foreground">
                  <Link
                    href={`/profiles?tab=printers${selectedPrinter ? `&profile=${selectedPrinter.profile.id}` : ""}`}
                    className="underline underline-offset-4 hover:text-foreground"
                  >
                    {uiText("Manage profiles")}
                  </Link>
                </p>
                {!estimate && (
                  <p className="col-span-2 text-sm text-muted-foreground">
                    {uiText("Choose saved rates or edit the missing inputs.")}
                  </p>
                )}
              </div>
            </div>
            <div hidden={!editingInputs}>
              {measured && duration != null && (
                <div className="px-4 pt-3">
                  <Button
                    type="button"
                    size="xs"
                    variant="ghost"
                    onClick={() => {
                      setDraft((old) => ({
                        ...old,
                        minutes: String(duration / 60),
                        materials:
                          old.materials.length === 1 && measured.filament_used_g != null
                            ? old.materials.map((line) => ({
                                ...line,
                                grams: String(measured.filament_used_g),
                              }))
                            : old.materials,
                      }));
                    }}
                  >
                    {uiText("Use latest print measurements")}
                  </Button>
                </div>
              )}
              <div className="grid grid-cols-2 items-start gap-3 p-4">
                <FormField
                  label={uiText("costing.timePerPrint")}
                  hint={[uiText("Minutes"), fileOrigin].filter(Boolean).join(" · ")}
                >
                  <Input
                    type="number"
                    min={0}
                    max={1000000}
                    step="any"
                    value={draft.minutes}
                    required
                    onChange={(event) => setDraft({ ...draft, minutes: event.target.value })}
                  />
                </FormField>
                <FormField label={uiText("Pieces per print")}>
                  <Input
                    type="number"
                    min={1}
                    max={100000}
                    value={draft.pieces}
                    required
                    onChange={(event) => setDraft({ ...draft, pieces: event.target.value })}
                  />
                </FormField>
                {!sameCurrency && (
                  <p className="col-span-2 text-xs text-muted-foreground">
                    {uiText(
                      "This estimate uses a different currency from the current vault presets.",
                    )}
                  </p>
                )}
                {materials.map((line) => (
                  <fieldset
                    key={line.key}
                    className={
                      draft.materials.length > 1
                        ? "col-span-2 grid grid-cols-2 gap-3 rounded-lg border p-3"
                        : "col-span-2 grid grid-cols-2 gap-3"
                    }
                  >
                    {line.spoolId !== null && (
                      <div className="col-span-2 flex flex-wrap items-center justify-between gap-2 text-xs text-muted-foreground">
                        <span>{uiText("Spoolman #{id}", { id: line.spoolId })}</span>
                        <Button
                          type="button"
                          size="xs"
                          variant="ghost"
                          onClick={() => {
                            updateMaterial(line.key, { spoolId: null });
                            clearRateOrigin(line.key);
                          }}
                        >
                          {uiText("Clear spool association")}
                        </Button>
                      </div>
                    )}
                    <FormField className="col-span-2" label={uiText("Material name")}>
                      <Input
                        maxLength={200}
                        value={line.name}
                        required
                        onChange={(event) => updateMaterial(line.key, { name: event.target.value })}
                      />
                    </FormField>
                    <FormField
                      label={uiText("Filament per print")}
                      hint={[uiText("Grams"), fileOrigin].filter(Boolean).join(" · ")}
                    >
                      <Input
                        type="number"
                        min={0}
                        max={1000000}
                        step="any"
                        value={line.grams}
                        required
                        onChange={(event) =>
                          updateMaterial(line.key, { grams: event.target.value })
                        }
                      />
                    </FormField>
                    <FormField
                      label={`${uiText("Cost per kg")} (${currency})`}
                      hint={
                        rateOrigins[line.key]?.label ??
                        (line.autoRate
                          ? pickedFilament
                            ? uiText("From the {value1} preset", { value1: pickedFilament.name })
                            : embeddedRate !== null
                              ? uiText("From the G-code")
                              : undefined
                          : undefined)
                      }
                    >
                      <Input
                        type="number"
                        min={0}
                        max={1000000}
                        step="any"
                        value={line.rate ?? ""}
                        required
                        onChange={(event) => {
                          updateMaterial(line.key, { rate: event.target.value });
                          clearRateOrigin(line.key);
                        }}
                      />
                    </FormField>
                    {draft.materials.length > 1 && (
                      <Button
                        type="button"
                        size="xs"
                        variant="ghost"
                        className="col-span-2 justify-self-start"
                        onClick={() =>
                          setDraft({
                            ...draft,
                            materials: draft.materials.filter((item) => item.key !== line.key),
                          })
                        }
                      >
                        {uiText("Remove material")}
                      </Button>
                    )}
                  </fieldset>
                ))}
                <div className="col-span-2">
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    disabled={draft.materials.length >= 32}
                    onClick={() => {
                      setDraft({
                        ...draft,
                        materials: [...draft.materials, blankMaterial(nextKey)],
                      });
                      setNextKey(nextKey + 1);
                    }}
                  >
                    {uiText("Add material")}
                  </Button>
                </div>
              </div>
            </div>
          </SoftCard>
        </InspectorSection>
        {useBudget ? (
          <InspectorSection title={catalogText("budget")}>
            <SoftCard className="grid gap-3 divide-y-0 p-3">
              <p className="text-sm text-muted-foreground">
                {catalogText("budgetHelp")} · {currency}
              </p>
              <div className="grid grid-cols-2 gap-3">
                <DecimalField
                  label={uiText("Profit margin (%)")}
                  value={margin}
                  onChange={(value) => setPricingEdits({ ...pricingEdits, margin: value })}
                />
                <DecimalField
                  label={catalogText("taxPercent")}
                  value={tax}
                  onChange={(value) => setPricingEdits({ ...pricingEdits, tax: value })}
                />
                <DecimalField
                  label={catalogText("commissionRate")}
                  value={commission}
                  onChange={setCommission}
                />
              </div>
              <ExpenseSelectionEditor
                value={extras}
                onChange={setExtras}
                currency={currency}
                scopes={budgetScopes}
                allowCatalog={admin}
                budget
              />
              {quoteMessage && (
                <p role="alert" className="text-sm text-destructive">
                  {quoteMessage}
                </p>
              )}
              <CommandFeedback error={quoteError} uncertain={false} retry={() => undefined} />
              {!currentQuote && (
                <p className="text-sm text-muted-foreground">{catalogText("staleQuote")}</p>
              )}
            </SoftCard>
          </InspectorSection>
        ) : (
          <Button type="button" size="sm" variant="outline" onClick={() => setExpanded(true)}>
            {catalogText("budget")}
          </Button>
        )}
        {currencyChanged && !blocked && (
          <div className="space-y-2">
            <p role="alert" className="text-sm text-destructive">
              {catalogText("reviewCurrency")}
            </p>
            <Button type="button" variant="outline" size="sm" onClick={onRestart}>
              {catalogText("discardDraft")}
            </Button>
          </div>
        )}
        {messages}
      </fieldset>
      <div className="flex flex-wrap justify-end gap-2">
        {onClear && (
          <Button
            type="button"
            variant="ghost"
            disabled={blocked || saving || quoting}
            onClick={onClear}
          >
            {uiText("Clear estimate")}
          </Button>
        )}
        {useBudget && (
          <Button
            type="button"
            variant="outline"
            loading={quoting}
            disabled={!budgetDraft || blocked || saving || currencyChanged}
            onClick={(event) => void requestQuote(event.currentTarget.form)}
          >
            {catalogText("quote")}
          </Button>
        )}
        <Button
          type="submit"
          loading={saving}
          disabled={
            !estimate || blocked || quoting || currencyChanged || (useBudget && !currentQuote)
          }
        >
          {uiText("Save estimate")}
        </Button>
      </div>
    </form>
  );
}
