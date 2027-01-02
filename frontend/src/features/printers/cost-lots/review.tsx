import { Fragment, type ReactElement, type ReactNode } from "react";
import { Figure } from "@/components/statistics/figure";
import { MeasureBar } from "@/components/statistics/measure-bar";
import { StatsPanel } from "@/components/statistics/stats-panel";
import { Chip } from "@/components/ui/chip";
import { currentLocale } from "@/lib/locale";
import { cn } from "@/lib/utils";
import { Button, buttonVariants } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import type {
  CostLotIntent,
  CostLotPreview,
  CostLotReceipt,
  LotAttemptCharge,
  LotAttemptEvidence,
} from "@/lib/api/cost-lots";
import { formatMinorMoney, formatMoney, sumAmounts } from "@/lib/currency";
import { date, missingText, quantity, stateText, stateTone, type PrintNames } from "./format";
import { CircleAlert } from "lucide-react";
import { Link } from "@/lib/link";
import { formatNumber } from "@/lib/format";
import { setupSteps, type SetupStep } from "../cost-reports/setup-steps";
import { reportText } from "../cost-reports/text";
import { Facts, MissingList, Money } from "./presentation";
import { lotText } from "./text";

const cell = "w-0 whitespace-nowrap px-3 py-2 text-right font-mono tabular-nums";
const head = "w-0 whitespace-nowrap px-3 pt-3 pb-1.5 text-right font-medium";
const wide = "hidden xl:table-cell";

/** The cost of one print as the receipt counts it: its total, or what is known so far. */
function chargeAmount(charge: LotAttemptCharge) {
  return charge.total ?? charge.breakdown.subtotal ?? null;
}

/**
 * Every print of the lot as one compact row, ordered by when it finished:
 * what was printed, where, how it ended and what it cost, with a totals row
 * so the column sums are checkable against the breakdown.
 */
function PrintsTable({
  attempts,
  evidence,
  names,
  currency,
}: {
  attempts: LotAttemptCharge[];
  evidence: ReadonlyMap<number, LotAttemptEvidence>;
  names: ReadonlyMap<number, PrintNames>;
  currency: string;
}) {
  const rows = [...attempts].sort((a, b) =>
    (evidence.get(a.attempt_id)?.finished_at ?? "").localeCompare(
      evidence.get(b.attempt_id)?.finished_at ?? "",
    ),
  );
  const sameCurrency = attempts.every((charge) => charge.currency === currency);
  const combined = attempts.some((charge) => charge.breakdown.combined_machine);
  const column = (pick: (charge: LotAttemptCharge) => string | null | undefined) =>
    sameCurrency ? sumAmounts(attempts.map(pick)) : null;
  // A money column that is zero on every print says nothing; it is left out
  // rather than shown as a stack of 0.00.
  const shows = (pick: (charge: LotAttemptCharge) => string | null | undefined) =>
    attempts.some((charge) => {
      const value = pick(charge);
      return value != null && Number(value) !== 0;
    });
  const material = shows((charge) => charge.breakdown.material);
  const machine = shows((charge) => charge.breakdown.machine);
  const electricity = combined || shows((charge) => charge.breakdown.electricity);
  const extras = attempts.some((charge) => Number(charge.breakdown.expenses ?? 0) !== 0);
  const columns = 5 + [material, machine, electricity, extras].filter(Boolean).length;
  const failed = attempts.filter((charge) => {
    const facts = evidence.get(charge.attempt_id);
    return facts?.state === "failed" && !facts.outcome_unknown;
  }).length;
  // Show a shared model once, keeping the file and plate on each print.
  const models = new Set(attempts.map((charge) => names.get(charge.attempt_id)?.model));
  const commonModel = models.size === 1 ? models.values().next().value : undefined;
  const status = [
    commonModel,
    lotText("printsLine", { count: attempts.length }),
    failed > 0 && lotText("failedCount", { count: failed }),
    sameCurrency && currency,
  ]
    .filter(Boolean)
    .join(" · ");
  return (
    <StatsPanel
      title={lotText("attempts")}
      status={<span className="text-sm wrap-anywhere">{status}</span>}
    >
      <div className="overflow-x-auto">
        <table className="w-full text-sm">
          <thead>
            <tr className="text-sm text-muted-foreground">
              <th scope="col" className={cn(head, "w-auto pl-4 text-left")}>
                {lotText("colPrint")}
              </th>
              <th scope="col" className={cn(head, "text-left")}>
                {lotText("colPrinter")}
              </th>
              <th scope="col" className={cn(head, "text-left")}>
                {lotText("colFinished")}
              </th>
              <th scope="col" className={cn(head, "text-left")}>
                {lotText("colStatus")}
              </th>
              {material && (
                <th scope="col" className={cn(head, wide)}>
                  {lotText("material")}
                </th>
              )}
              {machine && (
                <th scope="col" className={cn(head, wide)}>
                  {lotText("machine")}
                </th>
              )}
              {electricity && (
                <th scope="col" className={cn(head, wide)}>
                  {lotText("electricity")}
                </th>
              )}
              {extras && (
                <th scope="col" className={cn(head, wide)}>
                  {lotText("extras")}
                </th>
              )}
              <th scope="col" className={cn(head, "pr-4")}>
                {lotText("colCost")}
              </th>
            </tr>
          </thead>
          <tbody>
            {rows.map((charge) => {
              const facts = evidence.get(charge.attempt_id);
              const print = names.get(charge.attempt_id);
              const { breakdown } = charge;
              return (
                <Fragment key={charge.attempt_id}>
                  <tr className="border-t hover:bg-muted/50">
                    <th
                      scope="row"
                      className="max-w-0 min-w-56 py-2 pr-3 pl-4 text-left font-normal"
                    >
                      <div className="font-medium wrap-anywhere">
                        {print?.file ?? lotText("printUnavailable")}
                        {facts?.plate_index != null && (
                          <span className="font-normal text-muted-foreground">
                            {" "}
                            · {lotText("plate", { plate: facts.plate_index })}
                          </span>
                        )}
                      </div>
                      {!commonModel && (
                        <div
                          className="truncate text-sm text-muted-foreground"
                          title={print?.model}
                        >
                          {print?.model ?? lotText("modelUnavailable")}
                        </div>
                      )}
                    </th>
                    <td
                      className={cn(
                        "w-0 px-3 py-2 whitespace-nowrap",
                        !print?.printer && "text-muted-foreground",
                      )}
                    >
                      {print?.printer ?? lotText("noPrinter")}
                    </td>
                    <td className="w-0 px-3 py-2 whitespace-nowrap text-muted-foreground">
                      {facts?.finished_at ? date(facts.finished_at) : lotText("unavailable")}
                    </td>
                    <td className="w-0 px-3 py-2">
                      {facts && <Chip tone={stateTone(facts)}>{stateText(facts)}</Chip>}
                    </td>
                    {material && (
                      <td className={cn(cell, wide)}>
                        <Money
                          showUnit={!sameCurrency}
                          value={breakdown.material}
                          currency={charge.currency}
                        />
                      </td>
                    )}
                    {machine && (
                      <td className={cn(cell, wide)}>
                        <Money
                          showUnit={!sameCurrency}
                          value={breakdown.machine}
                          currency={charge.currency}
                        />
                      </td>
                    )}
                    {electricity && (
                      <td
                        className={cn(
                          cell,
                          wide,
                          breakdown.combined_machine && "text-muted-foreground",
                        )}
                      >
                        {breakdown.combined_machine ? (
                          lotText("inMachine")
                        ) : (
                          <Money
                            showUnit={!sameCurrency}
                            value={breakdown.electricity}
                            currency={charge.currency}
                          />
                        )}
                      </td>
                    )}
                    {extras && (
                      <td
                        className={cn(cell, wide)}
                        title={breakdown.lines
                          ?.map(
                            (line) => `${line.label}: ${formatMoney(line.total, charge.currency)}`,
                          )
                          .join("\n")}
                      >
                        <Money
                          showUnit={!sameCurrency}
                          value={breakdown.expenses}
                          currency={charge.currency}
                        />
                      </td>
                    )}
                    <td className={cn(cell, "pr-4 font-semibold")}>
                      <Money
                        showUnit={!sameCurrency}
                        value={chargeAmount(charge)}
                        currency={charge.currency}
                      />
                      {charge.estimated && (
                        <div className="font-sans text-sm font-normal text-muted-foreground">
                          {lotText("estimate")}
                        </div>
                      )}
                    </td>
                  </tr>
                  {charge.missing.length > 0 && (
                    <tr>
                      <td colSpan={columns} className="px-4 pb-2">
                        <MissingList codes={charge.missing} compact />
                      </td>
                    </tr>
                  )}
                </Fragment>
              );
            })}
          </tbody>
          <tfoot>
            <tr className="border-t bg-muted/30 font-semibold">
              <th scope="row" colSpan={4} className="py-2 pl-4 text-left">
                {lotText("colTotal")}
              </th>
              {material && (
                <td className={cn(cell, wide)}>
                  <Money
                    showUnit={!sameCurrency}
                    value={column((charge) => charge.breakdown.material)}
                    currency={currency}
                  />
                </td>
              )}
              {machine && (
                <td className={cn(cell, wide)}>
                  <Money
                    showUnit={!sameCurrency}
                    value={column((charge) => charge.breakdown.machine)}
                    currency={currency}
                  />
                </td>
              )}
              {electricity && (
                <td className={cn(cell, wide, combined && "text-muted-foreground")}>
                  {combined ? (
                    lotText("inMachine")
                  ) : (
                    <Money
                      showUnit={!sameCurrency}
                      value={column((charge) => charge.breakdown.electricity)}
                      currency={currency}
                    />
                  )}
                </td>
              )}
              {extras && (
                <td className={cn(cell, wide)}>
                  <Money
                    showUnit={!sameCurrency}
                    value={column((charge) => charge.breakdown.expenses ?? "0")}
                    currency={currency}
                  />
                </td>
              )}
              <td className={cn(cell, "pr-4")}>
                <Money showUnit={!sameCurrency} value={column(chargeAmount)} currency={currency} />
              </td>
            </tr>
          </tfoot>
        </table>
      </div>
    </StatsPanel>
  );
}

/**
 * How the lot total is built, as a receipt: the prints, then each expense the
 * lot carries, then the total and what one accepted piece costs.
 */
function Breakdown({ review }: { review: CostLotPreview | CostLotReceipt }) {
  const { currency } = review;
  const line = (key: string, label: string, note: string | null, amount: string | null) => (
    <tr key={key} className="border-t">
      <th scope="row" className="py-2 pl-4 text-left font-normal">
        <div className="wrap-anywhere">{label}</div>
        {note && <div className="text-sm text-muted-foreground">{note}</div>}
      </th>
      <td className={cn(cell, "pr-4 align-top")}>
        <Money showUnit={false} value={amount} currency={currency} />
      </td>
    </tr>
  );
  return (
    <StatsPanel title={lotText("breakdown")} status={<span className="text-sm">{currency}</span>}>
      <table className="w-full text-sm">
        <tbody>
          {line(
            "prints",
            lotText("printsLine", { count: review.attempts.length }),
            null,
            review.attempts.every((charge) => charge.currency === currency)
              ? sumAmounts(review.attempts.map(chargeAmount))
              : null,
          )}
          {review.lot_lines.map((expense, index) =>
            line(`lot-${index}`, expense.line.label, lotText("lotExpenseNote"), expense.amount),
          )}
          {review.piece_lines.map((expense, index) =>
            line(`piece-${index}`, expense.line.label, lotText("pieceExpenseNote"), expense.amount),
          )}
        </tbody>
        <tfoot>
          <tr className="border-t bg-muted/30 font-semibold">
            <th scope="row" className="py-2 pl-4 text-left">
              {lotText(review.total === null ? "subtotal" : "total")}
            </th>
            <td className={cn(cell, "pr-4")}>
              <Money
                showUnit={false}
                value={review.total ?? review.known_subtotal}
                currency={currency}
              />
            </td>
          </tr>
          {review.cost_per_unit !== null && (
            <tr>
              <th
                scope="row"
                className="pt-2 pb-3 pl-4 text-left font-normal text-muted-foreground"
              >
                {lotText("perPiece")}
              </th>
              <td className={cn(cell, "pr-4 pb-3")}>
                <Money showUnit={false} value={review.cost_per_unit} currency={currency} />
              </td>
            </tr>
          )}
        </tfoot>
      </table>
    </StatsPanel>
  );
}

function AssemblyEvidence({
  assembly,
  names,
}: {
  assembly: NonNullable<CostLotPreview["evidence"]["assembly"]>;
  names: ReadonlyMap<number, PrintNames>;
}) {
  return (
    <StatsPanel title={lotText("assembly")}>
      <div className="grid gap-2 p-4">
        <Facts
          fields={[
            [lotText("requested"), quantity(assembly.requested_units)],
            [lotText("maximum"), quantity(assembly.max_complete_units)],
          ]}
        />
        <ul className="divide-y divide-border">
          {assembly.components.map((component) => (
            <li key={component.id} className="py-2 text-sm">
              <div className="font-medium">{component.name}</div>
              <p className="text-muted-foreground">
                {lotText("componentUnits", {
                  valid: quantity(component.valid_units),
                  required: quantity(component.units_per_object),
                })}
              </p>
              <ul className="mt-1 list-disc ps-5 text-muted-foreground">
                {component.attempts.map((attempt) => (
                  <li key={attempt.id}>
                    {lotText("componentAttempt", {
                      print:
                        (attempt.physical_attempt_id !== null &&
                          names.get(attempt.physical_attempt_id)?.file) ||
                        lotText("componentNotPrinted"),
                      quantity:
                        attempt.valid_units === null
                          ? lotText("componentPending")
                          : lotText("componentConfirmed", { count: quantity(attempt.valid_units) }),
                    })}
                  </li>
                ))}
              </ul>
            </li>
          ))}
        </ul>
      </div>
    </StatsPanel>
  );
}

/**
 * How the lot total lands on shipped pieces: whole cents, so a few pieces
 * carry one more cent and the shares add up to the total exactly. The split
 * reads as a short list; why it is split stays in the title.
 */
function pieceSplit(review: CostLotPreview | CostLotReceipt) {
  const parts = review.positions.map((span) =>
    lotText("piecesAt", {
      count: span.end - span.start,
      amount: formatMinorMoney(
        span.minor_units_per_position,
        review.currency,
        review.currency_exponent,
      ),
    }),
  );
  const list = new Intl.ListFormat(currentLocale(), { type: "conjunction" }).format(parts);
  return <span title={lotText("pieceSplit", { parts: list })}>{list}</span>;
}

/** Print-level gaps the lot words for the prints below rather than the report's records. */
const LOT_STEP_TEXT = { review: "stepReview", other: "stepOther" } as const;

/**
 * What stands between a draft and its close, read like the report's setup
 * checklist: one step per missing price input, counted over the prints and
 * linked to where it is set, then the lot's own blockers.
 */
function closeSteps(review: CostLotPreview | CostLotReceipt, missing: readonly string[]) {
  const steps = setupSteps(
    { n: 0, eligible: 0 },
    review.attempts.map((charge) => charge.missing),
  );
  const printCodes = new Set(review.attempts.flatMap((charge) => charge.missing));
  // The print steps already say which costs are incomplete.
  const lotCodes = missing.filter(
    (code) =>
      !printCodes.has(code) && !(steps.length > 0 && code === "cost_lot_attempt_cost_missing"),
  );
  return { steps, lots: [...new Set(lotCodes.map(missingText))] };
}

function stepText(step: SetupStep) {
  const count = formatNumber(step.count);
  return step.key === "review" || step.key === "other"
    ? lotText(LOT_STEP_TEXT[step.key], { count })
    : reportText(step.text, { count });
}

function CloseList({ steps, lots }: ReturnType<typeof closeSteps>) {
  return (
    <ul className="grid gap-2 text-sm">
      {steps.map((step) => (
        <li key={step.key} className="flex flex-wrap items-center gap-x-3 gap-y-1">
          <CircleAlert aria-hidden className="size-4 shrink-0 text-warning" />
          <span className="min-w-0">{stepText(step)}</span>
          {step.href && step.action && (
            <Link href={step.href} className={buttonVariants({ variant: "outline", size: "xs" })}>
              {reportText(step.action)}
            </Link>
          )}
        </li>
      ))}
      {lots.map((text) => (
        <li key={text} className="flex items-center gap-3">
          <CircleAlert aria-hidden className="size-4 shrink-0 text-warning" />
          <span className="min-w-0 flex-1">{text}</span>
        </li>
      ))}
    </ul>
  );
}

/** One headline of the lot, framed like the report headlines. */
function Headline({
  label,
  shown,
  note,
}: {
  label: string;
  shown: string | null;
  note?: ReactNode;
}) {
  return (
    <div className="min-w-0 p-4 wrap-anywhere">
      <Figure
        size="md"
        label={label}
        shown={shown}
        note={note && <span className="text-sm">{note}</span>}
      />
    </div>
  );
}

/**
 * The lot as a maker reads it: what one piece cost, what the lot cost, how
 * many pieces passed and how many are still free to ship, then the prints and
 * the expenses those figures come from.
 */
export function LotReview({
  review,
  names,
  available,
  children,
}: {
  review: CostLotPreview | CostLotReceipt;
  names: ReadonlyMap<number, PrintNames>;
  /** Accepted pieces not yet claimed by a shipment; only a closed lot has them. */
  available?: number | null;
  /** The next step on a draft (confirm quantities, close), set right under the figures. */
  children?: ReactNode;
}) {
  const receipt = "closed_at" in review ? review : null;
  const evidence = new Map(
    review.evidence.attempts.map((attempt) => [attempt.attempt_id, attempt]),
  );
  const { currency } = review;
  const shown = (value: string | null) => (value === null ? null : formatMoney(value, currency));
  // The quantities form already asks for the output, so the missing list
  // only names what else stands between the draft and its close.
  const missing = children
    ? review.missing.filter((code) => code !== "cost_lot_output_unconfirmed")
    : review.missing;
  const blockers = closeSteps(review, missing);
  const blockerCount = blockers.steps.length + blockers.lots.length;
  const totalNote =
    review.estimated && lotText(receipt?.accepted_estimates ? "estimateAccepted" : "estimate");
  const figures: ReactElement[] = review.loss
    ? [
        <Headline
          key="loss"
          label={lotText("lossTag")}
          shown={shown(review.total ?? review.known_subtotal)}
          note={lotText("loss")}
        />,
      ]
    : review.cost_per_unit !== null
      ? [
          <Headline
            key="piece"
            label={lotText("perPiece")}
            shown={shown(review.cost_per_unit)}
            note={review.positions.length > 1 && pieceSplit(review)}
          />,
          <Headline
            key="total"
            label={lotText("total")}
            shown={shown(review.total)}
            note={totalNote}
          />,
        ]
      : [
          // Until the pieces are counted there is no cost per piece: the lot
          // shows what it has cost so far and asks for the count beside it.
          <Headline
            key="total"
            label={lotText(review.total === null ? "subtotal" : "total")}
            shown={shown(review.total ?? review.known_subtotal)}
            note={blockerCount > 0 ? lotText("missingBelow", { count: blockerCount }) : totalNote}
          />,
        ];
  if (review.accepted_units !== null) {
    figures.push(
      <Headline
        key="accepted"
        label={lotText("accepted")}
        shown={reportText("piecesCount", { count: review.accepted_units })}
        note={
          review.produced_units !== null &&
          review.rejected_units !== null &&
          lotText("producedNote", {
            produced: quantity(review.produced_units),
            rejected: quantity(review.rejected_units),
          })
        }
      />,
    );
  }
  // A loss lot has nothing to ship, so it does not count what is free to.
  if (available !== undefined && !review.loss) {
    figures.splice(
      1,
      0,
      <Headline
        key="ready"
        label={lotText("colReady")}
        shown={available === null ? null : reportText("piecesCount", { count: available })}
        note={
          available === null ? (
            reportText("lotAvailabilityMissing")
          ) : (
            <span className="grid gap-2">
              {lotText("readyNote")}
              {review.accepted_units !== null && review.accepted_units > 0 && (
                <MeasureBar className="w-32" fraction={available / review.accepted_units} />
              )}
            </span>
          )
        }
      />,
    );
  }
  return (
    <div className="grid gap-4">
      <div className="grid divide-y divide-border rounded-lg border bg-card xl:auto-cols-fr xl:grid-flow-col xl:divide-x xl:divide-y-0">
        {figures}
        {children && (
          <div className="grid content-start gap-3 bg-muted/30 p-4 xl:col-span-2">
            {children}
            {blockerCount > 0 && (
              <div className="grid gap-2">
                <h4 className="text-sm font-medium">{lotText("closeNeeds")}</h4>
                <CloseList {...blockers} />
              </div>
            )}
          </div>
        )}
      </div>
      {!children && blockerCount > 0 && (
        <StatsPanel title={lotText("missing")}>
          <div className="p-4">
            <CloseList {...blockers} />
          </div>
        </StatsPanel>
      )}
      <div className="grid items-start gap-4 xl:grid-cols-[minmax(0,1fr)_24rem]">
        <div className="grid min-w-0 gap-4">
          {review.attempts.length > 0 && (
            <PrintsTable
              attempts={review.attempts}
              evidence={evidence}
              names={names}
              currency={currency}
            />
          )}
          {review.evidence.assembly && (
            <AssemblyEvidence assembly={review.evidence.assembly} names={names} />
          )}
        </div>
        <Breakdown review={review} />
      </div>
    </div>
  );
}

export type OutputInputs = { produced: string; accepted: string };

export function OutputForm({
  review,
  values,
  onChange,
  onConfirm,
  disabled,
}: {
  review: CostLotPreview;
  values: OutputInputs;
  onChange: (inputs: OutputInputs) => void;
  onConfirm: (intent: CostLotIntent) => void;
  disabled: boolean;
}) {
  const produced = Number(values.produced);
  const accepted = Number(values.accepted);
  const producedValid = /^\d+$/.test(values.produced) && Number.isSafeInteger(produced);
  const quantityValid =
    producedValid &&
    /^\d+$/.test(values.accepted) &&
    Number.isSafeInteger(accepted) &&
    accepted <= produced;
  const maximum = review.evidence.assembly?.max_complete_units;
  const overMaximum = maximum !== undefined && produced > maximum;
  const blocked = review.evidence.blockers.length > 0;
  const unchanged =
    review.output_confirmed &&
    produced === review.produced_units &&
    accepted === review.accepted_units;

  return (
    <form
      className="grid gap-2"
      onSubmit={(event) => {
        event.preventDefault();
        if (disabled || blocked || overMaximum || unchanged || !quantityValid) return;
        onConfirm({
          kind: "confirm-output",
          id: review.id,
          body: {
            version: review.version,
            preview_hash: review.preview_hash,
            produced_units: produced,
            accepted_units: accepted,
          },
        });
      }}
    >
      <fieldset className="flex min-w-0 flex-wrap items-end gap-3" disabled={disabled || blocked}>
        <legend className="mb-2 grid gap-1">
          <span className="text-sm font-semibold">{lotText("outputTitle")}</span>
          {!review.output_confirmed && (
            <span className="text-sm text-muted-foreground">{lotText("outputHint")}</span>
          )}
        </legend>
        <label className="field-label min-w-24">
          {lotText("produced")}
          <Input
            className="w-28 font-mono tabular-nums"
            inputMode="numeric"
            value={values.produced}
            onChange={(event) => onChange({ ...values, produced: event.target.value })}
          />
        </label>
        <label className="field-label min-w-24">
          {lotText("accepted")}
          <Input
            className="w-28 font-mono tabular-nums"
            inputMode="numeric"
            value={values.accepted}
            onChange={(event) => onChange({ ...values, accepted: event.target.value })}
          />
        </label>
        <Button
          type="button"
          size="sm"
          variant="outline"
          disabled={!producedValid || overMaximum || values.accepted === values.produced}
          onClick={() => onChange({ ...values, accepted: values.produced })}
        >
          {lotText("allAccepted")}
        </Button>
        <Button
          type="submit"
          size="sm"
          variant={review.output_confirmed && unchanged ? "outline" : "default"}
          className="justify-self-start"
          disabled={!quantityValid || overMaximum || unchanged}
        >
          {lotText("confirmOutput")}
        </Button>
      </fieldset>
      <p role="status" className="text-sm text-muted-foreground empty:hidden">
        {!unchanged &&
          quantityValid &&
          !overMaximum &&
          !blocked &&
          lotText("producedNote", {
            produced: quantity(produced),
            rejected: quantity(produced - accepted),
          })}
      </p>
      {!blocked &&
        !quantityValid &&
        ((values.produced !== "" && !producedValid) || values.accepted !== "") && (
          <p className="text-sm text-destructive">{lotText("quantityInvalid")}</p>
        )}
      {!blocked && overMaximum && (
        <p className="text-sm text-destructive">{lotText("maxExceeded")}</p>
      )}
    </form>
  );
}
