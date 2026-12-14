import { Disclosure } from "../disclosure";
import type { ReactNode } from "react";
import type { AttemptEnergy, AttemptReceipt, EnergySource } from "@/lib/api/attempt-receipts";
import { formatEnergy, kwhFromMilliwattHours } from "@/lib/electricity";
import { formatNumber } from "@/lib/format";
import { currentLocale, uiText } from "@/lib/locale";
import { expenseText as text } from "../expense-lines/text";
import { materialReviewNotice } from "./material-review";
import { receiptState } from "./presentation";

const sources = {
  measured_counter: "Measured counter",
  provider: "Printer provider",
  estimated_counter: "Estimated counter",
  power: "Estimated from power",
  nominal: "Nominal power",
  manual: "Manual",
} as const satisfies Record<EnergySource, string>;

const missingParts = new Map(
  Object.entries({
    currency: "Currency",
    material: "Material",
    machine: "Machine",
    electricity: "Electricity",
    energy_review: "Energy review",
    outcome: "Print outcome",
  }),
);

const diagnosticLabels = new Map(
  Object.entries({
    conflict: "Conflicting readings",
    unverified_time: "Unverified reading time",
    future_time: "Reading time is in the future",
    incompatible_unit: "Incompatible measurement unit",
    epoch_changed: "Meter reading sequence changed",
    counter_decreased: "Counter decreased",
    power_limit: "Reading exceeds the power limit",
    power_gap: "Gap in power readings",
    bindings_truncated: "Meter binding history is incomplete",
    readings_truncated: "Reading history is incomplete",
    attempts_truncated: "Overlapping attempt history is incomplete",
    invalid_meter_evidence: "Invalid meter evidence",
  }),
);

function energyValue(value: number | null) {
  return value === null ? uiText("Not recorded") : formatEnergy(kwhFromMilliwattHours(value));
}

function coverage(value: number | null) {
  return value === null
    ? uiText("Not recorded")
    : formatNumber(value, { style: "percent", maximumFractionDigits: 1 });
}

export function Facts({ fields }: { fields: [string, ReactNode][] }) {
  return (
    <dl className="grid grid-cols-2 gap-x-4 gap-y-3 text-sm">
      {fields.map(([label, value]) => (
        <div key={label} className="min-w-0">
          <dt className="text-muted-foreground">{label}</dt>
          <dd className="wrap-anywhere tabular-nums">{value}</dd>
        </div>
      ))}
    </dl>
  );
}

export function EnergyDetails({
  energy,
  previous,
}: {
  energy: AttemptEnergy;
  previous?: AttemptEnergy;
}) {
  const alternatives: [string, string][] = [];
  if (energy.counter_mwh !== null)
    alternatives.push([text("Counter reading"), energyValue(energy.counter_mwh)]);
  if (energy.power_mwh !== null)
    alternatives.push([text("Integrated power"), energyValue(energy.power_mwh)]);
  for (const [source, amount] of Object.entries(energy.alternatives)) {
    const label = Object.entries(sources).find(([key]) => key === source)?.[1];
    alternatives.push([label ? text(label) : source, energyValue(amount)]);
  }
  return (
    <section className="grid gap-3">
      <h3 className="text-sm font-semibold">{text("Energy evidence")}</h3>
      <Facts
        fields={[
          [text("Energy used"), energyValue(energy.energy_mwh)],
          [uiText("Source"), energy.source ? text(sources[energy.source]) : uiText("Not recorded")],
          [text("Counter coverage"), coverage(energy.counter_coverage)],
          [text("Power coverage"), coverage(energy.power_coverage)],
        ]}
      />
      {energy.estimated && (
        <p className="text-sm text-muted-foreground">{text("Estimated energy")}</p>
      )}
      {energy.requires_review && (
        <p className="text-sm font-medium">{text("Review the energy evidence before closing.")}</p>
      )}
      {previous && (
        <Facts
          fields={[
            [text("Previous energy reading"), energyValue(previous.energy_mwh)],
            [
              text("Previous energy source"),
              previous.source ? text(sources[previous.source]) : uiText("Not recorded"),
            ],
          ]}
        />
      )}
      {(alternatives.length > 0 || energy.diagnostics.length > 0) && (
        <Disclosure
          className="rounded-md border border-border p-3 text-sm"
          triggerClassName="cursor-pointer font-medium"
          label={<> {text("Alternative readings and diagnostics")} </>}
        >
          <div className="mt-3 space-y-3">
            <Facts fields={alternatives} />
            {energy.diagnostics.length > 0 && (
              <ul className="list-disc space-y-1 pl-4 text-muted-foreground">
                {energy.diagnostics.map((code) => (
                  <li key={code}>{text(diagnosticLabels.get(code) ?? code)}</li>
                ))}
              </ul>
            )}
          </div>
        </Disclosure>
      )}
    </section>
  );
}

function money(value: string | null | undefined, currency: string | null) {
  if (!value || !/^[0-9]+(?:\.[0-9]{1,6})?$/.test(value) || !currency) {
    return uiText("Not recorded");
  }
  const [whole, fraction = ""] = value.split(".");
  // Formatting the whole and fractional parts separately preserves micro-unit
  // precision even for amounts beyond the exact decimal range of a JS number.
  const formatter = new Intl.NumberFormat(currentLocale(), {
    style: "currency",
    currency,
    currencyDisplay: "code",
    minimumFractionDigits: Math.max(2, fraction.length),
  });
  const digits = fraction
    ? formatNumber(Number(fraction), { minimumIntegerDigits: fraction.length, useGrouping: false })
    : "";
  return formatter
    .formatToParts(BigInt(whole))
    .map((part) =>
      part.type === "fraction" ? digits.padEnd(part.value.length, formatNumber(0)) : part.value,
    )
    .join("");
}

export function ReceiptDetails({ receipt }: { receipt: AttemptReceipt }) {
  const { breakdown, currency, energy } = receipt;
  const materialReview = materialReviewNotice(receipt.missing);
  const otherMissing = receipt.missing.filter((code) => code !== materialReview?.code);
  const amount = (value: string | null | undefined, override?: string | null) =>
    override == null ? money(value, currency) : `${money(value, currency)} · ${text("Manual")}`;
  const fields: [string, ReactNode][] = [
    [text("Receipt status"), receiptState(receipt.state)],
    [
      text("Receipt revision"),
      receipt.version ? formatNumber(receipt.version) : uiText("Not recorded"),
    ],
    [uiText("Material"), amount(breakdown.material, receipt.manual.material)],
    [
      breakdown.combined_machine === true
        ? text("Machine including electricity")
        : uiText("Machine"),
      amount(breakdown.machine, receipt.manual.machine),
    ],
  ];
  if (breakdown.combined_machine !== true)
    fields.push([uiText("Electricity"), amount(breakdown.electricity, receipt.manual.electricity)]);
  fields.push(
    [text("Extra expenses"), amount(breakdown.expenses)],
    receipt.total === null
      ? [text("Known subtotal"), amount(breakdown.subtotal)]
      : [uiText("Total"), amount(receipt.total)],
  );
  if (energy.tariff_version !== null) {
    fields.push(
      [text("Tariff revision"), formatNumber(energy.tariff_version)],
      [text("Scheduled electricity cost"), money(energy.tariff_amount, energy.tariff_currency)],
    );
  }
  if (receipt.reason) fields.push([text("Reason"), receipt.reason]);
  return (
    <section className="grid gap-3">
      <h3 className="text-sm font-semibold">{text("Cost breakdown")}</h3>
      <Facts fields={fields} />
      {receipt.estimated && (
        <p className="text-sm text-muted-foreground">{text("Includes estimated costs")}</p>
      )}
      {otherMissing.length > 0 && (
        <p className="text-sm">
          <span className="font-medium">{text("Missing or unresolved")}</span>
          {" · "}
          {otherMissing.map((code) => text(missingParts.get(code) ?? code)).join(" · ")}
        </p>
      )}
      {materialReview && <p className="text-sm">{materialReview.message}</p>}
      {receipt.lines.length > 0 && (
        <div className="grid gap-1">
          <h4 className="text-sm font-medium">{text("Extra expenses")}</h4>
          <ul className="divide-y divide-border rounded-md border border-border px-3 text-sm">
            {receipt.lines.map((line, index) => {
              return (
                <li
                  key={`${index}-${line.label}`}
                  className="flex items-start justify-between gap-3 py-2"
                >
                  <span className="min-w-0 wrap-anywhere">{line.label}</span>
                  <span className="shrink-0 tabular-nums text-muted-foreground">
                    {amount(breakdown.lines?.[index]?.total)}
                  </span>
                </li>
              );
            })}
          </ul>
        </div>
      )}
      <EnergyDetails energy={energy} previous={energy.evidence?.original} />
    </section>
  );
}
