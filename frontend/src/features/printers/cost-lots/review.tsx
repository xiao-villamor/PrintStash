import type { ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import type {
  CostLotIntent,
  CostLotPreview,
  CostLotReceipt,
  LotAttemptCharge,
  LotAttemptEvidence,
  LotExpenseRead,
} from "@/lib/api/cost-lots";
import { exactMoneyTitle, formatMinorMoney, formatMoney } from "@/lib/currency";
import { attemptFacts, date, quantity } from "./format";
import { Facts, MissingList } from "./presentation";
import { lotText } from "./text";

/** A lot amount at its currency's precision; the stored decimal stays in the title. */
function money(value: string | null | undefined, currency: string | null) {
  return <span title={exactMoneyTitle(value, currency)}>{formatMoney(value, currency)}</span>;
}

function Expenses({
  title,
  lines,
  currency,
}: {
  title: string;
  lines: LotExpenseRead[];
  currency: string | null;
}) {
  if (lines.length === 0) return null;
  return (
    <div className="grid gap-1">
      <h4 className="text-sm font-medium">{title}</h4>
      <dl className="divide-y divide-border text-sm">
        {lines.map(({ line, amount }, index) => (
          <div className="flex items-start justify-between gap-3 py-1" key={index}>
            <dt className="min-w-0 break-words">{line.label}</dt>
            <dd className="shrink-0">{money(amount, currency)}</dd>
          </div>
        ))}
      </dl>
    </div>
  );
}

function AttemptCost({
  charge,
  evidence,
}: {
  charge: LotAttemptCharge;
  evidence: LotAttemptEvidence | undefined;
}) {
  const { breakdown, currency } = charge;
  const electricity: [string, ReactNode][] = breakdown.combined_machine
    ? []
    : [[lotText("electricity"), money(breakdown.electricity, currency)]];
  return (
    <section className="rounded-md border p-3 text-sm">
      <h4 className="font-medium">
        {lotText("attempt", { id: charge.attempt_id })} ·{" "}
        {money(charge.total ?? breakdown.subtotal, currency)}
        {charge.total === null && breakdown.subtotal != null && <> · {lotText("subtotal")}</>}
        {charge.estimated && <> · {lotText("estimate")}</>}
      </h4>
      <div className="grid gap-3 pt-2">
        {evidence && <p className="text-muted-foreground">{attemptFacts(evidence)}</p>}
        <Facts
          fields={[
            [lotText("material"), money(breakdown.material, currency)],
            [
              lotText(breakdown.combined_machine ? "combinedMachine" : "machine"),
              money(breakdown.machine, currency),
            ],
            ...electricity,
            [lotText("extras"), money(breakdown.expenses, currency)],
            [lotText("subtotal"), money(breakdown.subtotal, currency)],
          ]}
        />
        <MissingList codes={charge.missing} />
        <Expenses
          title={lotText("extras")}
          currency={currency}
          lines={breakdown.lines?.map(({ total, ...line }) => ({ line, amount: total })) ?? []}
        />
      </div>
    </section>
  );
}

function AssemblyEvidence({
  assembly,
}: {
  assembly: NonNullable<CostLotPreview["evidence"]["assembly"]>;
}) {
  return (
    <div className="grid gap-2 rounded-md border border-border p-3">
      <h4 className="text-sm font-medium">{lotText("assemblyId", { id: assembly.build_id })}</h4>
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
                    job: attempt.historical_job_id,
                    quantity:
                      attempt.valid_units === null
                        ? lotText("componentPending")
                        : lotText("componentConfirmed", { count: quantity(attempt.valid_units) }),
                  })}
                  {attempt.physical_attempt_id !== null && (
                    <> · {lotText("attempt", { id: attempt.physical_attempt_id })}</>
                  )}
                </li>
              ))}
            </ul>
          </li>
        ))}
      </ul>
    </div>
  );
}

export function LotReview({ review }: { review: CostLotPreview | CostLotReceipt }) {
  const receipt = "closed_at" in review ? review : null;
  const evidence = new Map(
    review.evidence.attempts.map((attempt) => [attempt.attempt_id, attempt]),
  );
  const { currency } = review;
  return (
    <section className="grid gap-4 rounded-lg border border-border p-4">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h3 className="text-base font-semibold">{lotText(receipt ? "receipt" : "review")}</h3>
        {receipt && (
          <p className="text-sm text-muted-foreground">
            {lotText("receiptDate", { date: date(receipt.closed_at) })}
          </p>
        )}
      </div>
      <Facts
        fields={[
          [lotText("produced"), quantity(review.produced_units)],
          [lotText("accepted"), quantity(review.accepted_units)],
          [lotText("rejected"), quantity(review.rejected_units)],
          [lotText("subtotal"), money(review.known_subtotal, currency)],
          [lotText("total"), money(review.total, currency)],
          [lotText("perPiece"), money(review.cost_per_unit, currency)],
        ]}
      />
      {review.loss && <p className="text-sm font-medium">{lotText("loss")}</p>}
      {review.estimated && (
        <p className="text-sm text-warning">
          {lotText(receipt?.accepted_estimates ? "estimateAccepted" : "estimate")}
        </p>
      )}
      {review.missing.length > 0 && (
        <div className="grid gap-1">
          <h4 className="text-sm font-medium">{lotText("missing")}</h4>
          <MissingList codes={review.missing} />
        </div>
      )}
      {review.evidence.assembly && <AssemblyEvidence assembly={review.evidence.assembly} />}
      {review.attempts.length > 0 && (
        <div className="grid gap-2">
          <h4 className="text-sm font-medium">{lotText("attempts")}</h4>
          {review.attempts.map((charge) => (
            <AttemptCost
              key={charge.attempt_id}
              charge={charge}
              evidence={evidence.get(charge.attempt_id)}
            />
          ))}
        </div>
      )}
      <Expenses title={lotText("lotExpenses")} lines={review.lot_lines} currency={currency} />
      <Expenses title={lotText("pieceExpenses")} lines={review.piece_lines} currency={currency} />
      {review.positions.length > 0 && (
        <section className="text-sm">
          <h4 className="font-medium">{lotText("positions")}</h4>
          <div className="grid gap-2 pt-2">
            <ul className="list-disc ps-5">
              {review.positions.map((span) => (
                <li key={span.start}>
                  {lotText("positionShare", {
                    start: span.start,
                    end: span.end,
                    amount: formatMinorMoney(
                      span.minor_units_per_position,
                      currency,
                      review.currency_exponent,
                    ),
                  })}
                </li>
              ))}
            </ul>
            <Facts
              fields={[
                [
                  lotText("posted"),
                  review.posted_minor_units === null
                    ? lotText("unavailable")
                    : formatMinorMoney(
                        review.posted_minor_units,
                        currency,
                        review.currency_exponent,
                      ),
                ],
                [lotText("rounding"), money(review.rounding_adjustment, currency)],
              ]}
            />
          </div>
        </section>
      )}
    </section>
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
