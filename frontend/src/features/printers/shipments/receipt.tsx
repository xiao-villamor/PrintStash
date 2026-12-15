import type {
  LotAvailability,
  PostedAllocation,
  ShipmentAllocation,
  ShipmentPreview,
  ShipmentRange,
  ShipmentRead,
} from "@/lib/api/shipments";
import { creditLineName, lotName, ordinalLabel, shipmentText as text } from "./presentation";
import { formatMinorMoney, formatMoney } from "@/lib/currency";

/** Posted minor units at the exponent the receipt was issued with. */
function postedMoney(minor: string, allocation: ShipmentAllocation) {
  return formatMinorMoney(minor, allocation.currency, allocation.currency_exponent);
}

export function Stock({ lot }: { lot: LotAvailability }) {
  return (
    <span className="text-sm text-muted-foreground">
      {text("stock", {
        accepted: lot.accepted,
        committed: lot.committed,
        reserved: lot.reserved,
        shipped: lot.shipped,
        unusable: lot.returned_unusable,
        free: lot.free,
      })}
    </span>
  );
}

function RangeList({
  positions,
  allocation,
}: {
  positions: ShipmentRange[];
  allocation: ShipmentAllocation;
}) {
  return (
    <ul className="grid gap-1">
      {positions.map((position) => (
        <li key={`${position.lot_id}:${position.start}`}>
          {lotName(allocation, position.lot_id)} · {ordinalLabel(position)}
        </li>
      ))}
    </ul>
  );
}

function PostedShares({
  allocation,
  posted,
}: {
  allocation: ShipmentAllocation;
  posted: PostedAllocation;
}) {
  return (
    <ul className="mt-1 grid gap-1 text-sm text-muted-foreground">
      {posted.positions.map((range) => (
        <li key={`${range.lot_id}:${range.start}`}>
          {lotName(allocation, range.lot_id)} · {ordinalLabel(range)} ·{" "}
          {text("perPiece", { amount: postedMoney(range.minor_units_per_position, allocation) })}
        </li>
      ))}
    </ul>
  );
}

function Allocation({ value }: { value: ShipmentAllocation }) {
  return (
    <div className="grid gap-3 text-sm">
      <p className="flex flex-wrap justify-between gap-2 font-semibold">
        <span>{text("total")}</span>
        <span className="tabular-nums">{postedMoney(value.total_minor_units, value)}</span>
      </p>
      <dl className="divide-y divide-border">
        <div className="py-2">
          <dt className="font-medium">{text("manufacturing")}</dt>
          <dd className="tabular-nums">
            {postedMoney(value.manufacturing.minor_units, value)}
            <PostedShares allocation={value} posted={value.manufacturing} />
          </dd>
        </div>
        {value.lines.map(({ line_id, line, amount, rounding_adjustment, allocation }) => (
          <div className="py-2" key={line_id}>
            <dt className="font-medium wrap-anywhere">{line.label}</dt>
            <dd className="tabular-nums">
              {postedMoney(allocation.minor_units, value)}
              {!/^0(?:\.0+)?$/.test(rounding_adjustment) && (
                <p className="text-muted-foreground">
                  {text("technical", { amount: formatMoney(amount, value.currency) })} ·{" "}
                  {text("rounding", {
                    amount: formatMoney(rounding_adjustment, value.currency),
                  })}
                </p>
              )}
              <PostedShares allocation={value} posted={allocation} />
            </dd>
          </div>
        ))}
      </dl>
    </div>
  );
}

function Adjustment({
  effect,
  allocation,
}: {
  effect: NonNullable<ShipmentRead["change"]["adjustment"]>;
  allocation: ShipmentAllocation;
}) {
  if (effect.kind === "return")
    return (
      <div className="grid gap-1 text-sm">
        <h4 className="font-medium">{text("returnedPieces")}</h4>
        <RangeList positions={effect.returned} allocation={allocation} />
        <h4 className="mt-2 font-medium">{text("restockedPieces")}</h4>
        {effect.restocked.length ? (
          <RangeList positions={effect.restocked} allocation={allocation} />
        ) : (
          <p>{text("noneRestocked")}</p>
        )}
      </div>
    );
  return (
    <div className="grid gap-2 text-sm">
      <h4 className="font-medium">{text("creditEffect")}</h4>
      <ul className="grid gap-2">
        {effect.credits.map(({ line_id, allocation: posted }, index) => (
          <li key={index}>
            {creditLineName(allocation, line_id)} · {postedMoney(posted.minor_units, allocation)}
            <PostedShares allocation={allocation} posted={posted} />
          </li>
        ))}
      </ul>
    </div>
  );
}

export function Review({
  value,
  original,
  items,
}: {
  value: ShipmentPreview;
  original?: ShipmentAllocation;
  items: ShipmentRead["items"];
}) {
  return (
    <div className="grid gap-3" aria-live="polite">
      {value.effect.kind === "allocation" ? (
        <Allocation value={value.effect} />
      ) : (
        original && <Adjustment effect={value.effect} allocation={original} />
      )}
      {value.effect.kind === "allocation" && value.availability.length > 0 && (
        <ul className="grid gap-2 text-sm">
          {value.availability.map((lot) => {
            if (value.effect.kind !== "allocation") return null;
            const quantity = items.find((item) => item.lot_id === lot.lot_id)?.quantity ?? 0;
            return (
              <li key={lot.lot_id} className="grid gap-1">
                <span className="font-medium">
                  {lotName(value.effect, lot.lot_id)} ·{" "}
                  {text("freeAfter", { count: lot.free - quantity })}
                </span>
                <Stock lot={lot} />
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}

export function Receipt({ shipment }: { shipment: ShipmentRead }) {
  const issue = shipment.receipt;
  if (!issue) return null;
  return (
    <div className="grid gap-3 rounded-lg border border-border p-3">
      <h4 className="font-semibold">
        {text(shipment.state === "dispatched" ? "issued" : "allocation")}
      </h4>
      <p className="text-sm text-muted-foreground">
        {text("issuedRevision", { version: issue.issued_version })}
      </p>
      <Allocation value={issue.allocation} />
      {shipment.change.adjustment && (
        <Adjustment effect={shipment.change.adjustment} allocation={issue.allocation} />
      )}
      {shipment.credited_minor_units !== "0" && (
        <p className="text-sm font-medium">
          {text("creditedTotal", {
            amount: postedMoney(shipment.credited_minor_units, issue.allocation),
          })}
        </p>
      )}
    </div>
  );
}
