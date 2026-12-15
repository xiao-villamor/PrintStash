import { Fragment, type ReactNode } from "react";
import { Figure } from "@/components/statistics/figure";
import { StatsPanel } from "@/components/statistics/stats-panel";
import { Chip } from "@/components/ui/chip";
import { currentLocale } from "@/lib/locale";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import type {
  CostLotIntent,
  CostLotPreview,
  CostLotReceipt,
  LotAttemptCharge,
  LotAttemptEvidence,
} from "@/lib/api/cost-lots";
import { formatMinorMoney, formatMoney, sumAmounts } from "@/lib/currency";
import { date, quantity, stateText, type PrintNames } from "./format";
import { Facts, MissingList, Money } from "./presentation";
import { lotText } from "./text";

const STATE_TONE = { completed: "success", failed: "destructive", cancelled: "warning" } as const;

function stateTone(state: string) {
  switch (state) {
    case "completed":
    case "failed":
    case "cancelled":
      return STATE_TONE[state];
    default:
      return "neutral";
  }
}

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
  const combined = attempts.some((charge) => charge.breakdown.combined_machine);
  const column = (pick: (charge: LotAttemptCharge) => string | null | undefined) =>
    sumAmounts(attempts.map(pick));
  return (
    <StatsPanel
      title={lotText("attempts")}
      status={lotText("printsLine", { count: attempts.length })}
    >
      <div className="overflow-x-auto">
        <table className="w-full text-sm">
          <thead>
            <tr className="text-xs text-muted-foreground">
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
              <th scope="col" className={cn(head, wide)}>
                {lotText("material")}
              </th>
              <th scope="col" className={cn(head, wide)}>
                {lotText("machine")}
              </th>
              <th scope="col" className={cn(head, wide)}>
                {lotText("electricity")}
              </th>
              <th scope="col" className={cn(head, wide)}>
                {lotText("extras")}
              </th>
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
                      <div className="truncate font-medium" title={print?.file}>
                        {print?.file ?? lotText("printUnavailable")}
                      </div>
                      <div className="truncate text-xs text-muted-foreground" title={print?.model}>
                        {print?.model ?? lotText("modelUnavailable")}
                        {facts?.plate_index != null &&
                          ` · ${lotText("plate", { plate: facts.plate_index })}`}
                      </div>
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
                      {facts && <Chip tone={stateTone(facts.state)}>{stateText(facts.state)}</Chip>}
                    </td>
                    <td className={cn(cell, wide)}>
                      <Money value={breakdown.material} currency={charge.currency} />
                    </td>
                    <td className={cn(cell, wide)}>
                      <Money value={breakdown.machine} currency={charge.currency} />
                    </td>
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
                        <Money value={breakdown.electricity} currency={charge.currency} />
                      )}
                    </td>
                    <td
                      className={cn(cell, wide)}
                      title={breakdown.lines
                        ?.map(
                          (line) => `${line.label}: ${formatMoney(line.total, charge.currency)}`,
                        )
                        .join("\n")}
                    >
                      <Money value={breakdown.expenses} currency={charge.currency} />
                    </td>
                    <td className={cn(cell, "pr-4 font-semibold")}>
                      <Money value={chargeAmount(charge)} currency={charge.currency} />
                      {charge.estimated && (
                        <div className="font-sans text-xs font-normal text-warning">
                          {lotText("estimate")}
                        </div>
                      )}
                    </td>
                  </tr>
                  {charge.missing.length > 0 && (
                    <tr>
                      <td colSpan={9} className="px-4 pb-2">
                        <MissingList codes={charge.missing} />
                      </td>
                    </tr>
                  )}
                </Fragment>
              );
            })}
          </tbody>
          <tfoot>
            <tr className="border-t-2 font-semibold">
              <th scope="row" colSpan={4} className="py-2 pl-4 text-left">
                {lotText("colTotal")}
              </th>
              <td className={cn(cell, wide)}>
                <Money value={column((charge) => charge.breakdown.material)} currency={currency} />
              </td>
              <td className={cn(cell, wide)}>
                <Money value={column((charge) => charge.breakdown.machine)} currency={currency} />
              </td>
              <td className={cn(cell, wide, combined && "text-muted-foreground")}>
                {combined ? (
                  lotText("inMachine")
                ) : (
                  <Money
                    value={column((charge) => charge.breakdown.electricity)}
                    currency={currency}
                  />
                )}
              </td>
              <td className={cn(cell, wide)}>
                <Money
                  value={column((charge) => charge.breakdown.expenses ?? "0")}
                  currency={currency}
                />
              </td>
              <td className={cn(cell, "pr-4")}>
                <Money value={column(chargeAmount)} currency={currency} />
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
        {note && <div className="text-xs text-muted-foreground">{note}</div>}
      </th>
      <td className={cn(cell, "pr-4 align-top")}>
        <Money value={amount} currency={currency} />
      </td>
    </tr>
  );
  return (
    <StatsPanel title={lotText("breakdown")} status={currency}>
      <table className="w-full text-sm">
        <tbody>
          {line(
            "prints",
            lotText("printsLine", { count: review.attempts.length }),
            null,
            sumAmounts(review.attempts.map(chargeAmount)),
          )}
          {review.lot_lines.map((expense, index) =>
            line(`lot-${index}`, expense.line.label, lotText("lotExpenseNote"), expense.amount),
          )}
          {review.piece_lines.map((expense, index) =>
            line(`piece-${index}`, expense.line.label, lotText("pieceExpenseNote"), expense.amount),
          )}
        </tbody>
        <tfoot>
          <tr className="border-t-2 font-semibold">
            <th scope="row" className="py-2 pl-4 text-left">
              {lotText(review.total === null ? "subtotal" : "total")}
            </th>
            <td className={cn(cell, "pr-4")}>
              <Money value={review.total ?? review.known_subtotal} currency={currency} />
            </td>
          </tr>
          {review.cost_per_unit !== null && (
            <tr>
              <th scope="row" className="pb-3 pl-4 text-left font-normal text-muted-foreground">
                {lotText("perPiece")}
              </th>
              <td className={cn(cell, "pr-4 pb-3")}>
                <Money value={review.cost_per_unit} currency={currency} />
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
 * carry one more cent and the shares add up to the total exactly.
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
  return lotText("pieceSplit", {
    parts: new Intl.ListFormat(currentLocale(), { type: "conjunction" }).format(parts),
  });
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
      <Figure label={label} shown={shown} note={note} />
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
  return (
    <div className="grid gap-4">
      <div className="grid divide-border rounded-lg border bg-card sm:grid-cols-2 xl:auto-cols-fr xl:grid-flow-col xl:grid-cols-none xl:divide-x">
        <Headline
          label={lotText("perPiece")}
          shown={shown(review.cost_per_unit)}
          note={
            review.cost_per_unit !== null
              ? review.positions.length > 1 && pieceSplit(review)
              : review.loss
                ? lotText("lossRow")
                : review.accepted_units === null
                  ? lotText("perPieceMissing")
                  : null
          }
        />
        <Headline
          label={lotText("total")}
          shown={shown(review.total)}
          note={
            review.total === null && review.known_subtotal !== null
              ? lotText("knownSoFar", { amount: formatMoney(review.known_subtotal, currency) })
              : review.estimated &&
                lotText(receipt?.accepted_estimates ? "estimateAccepted" : "estimate")
          }
        />
        <Headline
          label={lotText("accepted")}
          shown={review.accepted_units === null ? null : quantity(review.accepted_units)}
          note={
            review.produced_units === null || review.rejected_units === null
              ? lotText("outputMissing")
              : lotText("producedNote", {
                  produced: quantity(review.produced_units),
                  rejected: quantity(review.rejected_units),
                })
          }
        />
        {available !== undefined && (
          <Headline
            label={lotText("colReady")}
            shown={available === null ? null : quantity(available)}
            note={lotText("readyNote")}
          />
        )}
      </div>
      {children && <div className="grid gap-3 rounded-lg border bg-card p-4">{children}</div>}
      {review.loss && <p className="text-sm font-medium">{lotText("loss")}</p>}
      {review.missing.length > 0 && (
        <div className="grid gap-1 rounded-lg border border-warning/40 bg-warning/5 p-3">
          <h4 className="text-sm font-medium">{lotText("missing")}</h4>
          <MissingList codes={review.missing} />
        </div>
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
  const quantityValid =
    /^\d+$/.test(values.produced) &&
    /^\d+$/.test(values.accepted) &&
    Number.isSafeInteger(produced) &&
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
      <fieldset
        className="grid min-w-0 items-end gap-3 sm:grid-cols-[10rem_10rem_auto]"
        disabled={disabled || blocked}
      >
        <label className="grid gap-1 text-sm">
          {lotText("produced")}
          <Input
            inputMode="numeric"
            value={values.produced}
            onChange={(event) => onChange({ ...values, produced: event.target.value })}
          />
        </label>
        <label className="grid gap-1 text-sm">
          {lotText("accepted")}
          <Input
            inputMode="numeric"
            value={values.accepted}
            onChange={(event) => onChange({ ...values, accepted: event.target.value })}
          />
        </label>
        <Button
          type="submit"
          size="sm"
          variant="outline"
          className="justify-self-start"
          disabled={!quantityValid || overMaximum || unchanged}
        >
          {lotText("confirmOutput")}
        </Button>
      </fieldset>
      {!blocked && !quantityValid && (values.produced !== "" || values.accepted !== "") && (
        <p className="text-sm text-destructive">{lotText("quantityInvalid")}</p>
      )}
      {!blocked && overMaximum && (
        <p className="text-sm text-destructive">{lotText("maxExceeded")}</p>
      )}
    </form>
  );
}
