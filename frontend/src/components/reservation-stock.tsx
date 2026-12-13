/* eslint-disable react-refresh/only-export-components */
import { numberFormat } from "@printstash/domain/format";
import { spoolIdentityLabel, spoolLocationLabel } from "@/features/printers/spool-display";
import type { ApiError } from "@/lib/errors";
import { formatNumber } from "@/lib/format";
import { useUiLocale } from "@/lib/i18n";
import { parseLocale, translate, uiText, type MessageKey } from "@/lib/locale";
import type {
  ReservationLoading,
  ReservationReason,
  ReservationReleaseBlocker,
  ReservationReleaseBlockerCode,
  ReservationRoll,
  ReservationStock,
} from "@/types/spool-reservations";

function isDecimal(value: string): value is `${number}` {
  return /^-?\d+(?:\.\d+)?(?:e[+-]?\d+)?$/i.test(value);
}

export function formatReservationGrams(grams: string | null, locale: string): string {
  const language = parseLocale(locale) ?? "en";
  if (grams === null || !isDecimal(grams)) return translate(language, "Unknown");
  // Decimal strings passed to the formatter retain the API's precision.
  const text = numberFormat(language, { maximumFractionDigits: 20 }).format(grams);
  const weight =
    Number(grams) !== 0 && text === "0"
      ? numberFormat(language, {
          notation: "scientific",
          maximumFractionDigits: 20,
        }).format(grams)
      : text;
  return translate(language, "materials.grams", { weight });
}

const reasonMessages = {
  insufficient_stock: "reservations.reason.insufficient",
  inventory_unavailable: "reservations.reason.inventoryUnavailable",
  integration_disabled: "reservations.reason.disabled",
  selection_changed: "reservations.reason.selectionChanged",
  plan_unverified: "reservations.reason.planUnverified",
  demand_unverified: "reservations.reason.demandUnverified",
  spool_unavailable: "reservations.reason.spoolUnavailable",
  material_changed: "reservations.reason.materialChanged",
  feed_changed: "reservations.reason.feedChanged",
  destination_unresolved: "reservations.reason.destinationUnresolved",
  operator_review: "reservations.reason.operatorReview",
  requester_access_revoked: "requester_access_revoked",
  accounting_pending: "reservations.reason.accountingPending",
} satisfies Record<ReservationReason, MessageKey>;

export function reservationReasonLabel(reason: ReservationReason): string {
  return uiText(reasonMessages[reason]);
}

const refusalReasons: ReadonlyMap<string, ReservationReason> = new Map([
  ["stock_shortage", "insufficient_stock"],
  ["stock_unavailable", "inventory_unavailable"],
  ["stock_observation_stale", "inventory_unavailable"],
  ["stock_selection_changed", "selection_changed"],
  ["stock_demand_unknown", "demand_unverified"],
  ["stock_accounting_pending", "accounting_pending"],
  ["stock_review_required", "operator_review"],
  ["requester_access_revoked", "requester_access_revoked"],
]);

export function reservationRefusalReason(error: ApiError): ReservationReason | undefined {
  return error.status === 409 ? refusalReasons.get(error.code) : undefined;
}

export function ReservationStockLine({ stock }: { stock: ReservationStock }) {
  const locale = useUiLocale();
  const values = [
    { label: uiText("reservations.observed"), grams: stock.observed_g },
    { label: uiText("reservations.reserved"), grams: stock.pending_g },
    { label: uiText("reservations.margin"), grams: stock.margin_g },
    { label: uiText("reservations.free"), grams: stock.free_g },
  ];
  return (
    <dl className="flex flex-wrap gap-x-3 gap-y-1 text-sm">
      {values.map(({ label, grams }) => (
        <div key={label} className="inline-flex items-baseline gap-1">
          <dt className="text-muted-foreground">{label}</dt>
          <dd className="tabular-nums">{formatReservationGrams(grams, locale)}</dd>
        </div>
      ))}
    </dl>
  );
}

function feedLabel(key: string) {
  if (key === "external") return uiText("External spool");
  const ams = /^ams:(\d+):(\d+)$/.exec(key);
  if (!ams) return key;
  return [
    uiText("AMS {value1}", { value1: formatNumber(Number(ams[1]) + 1) }),
    uiText("Tray {value1}", { value1: formatNumber(Number(ams[2]) + 1) }),
  ].join(" · ");
}

const releaseBlockerMessages = {
  feed_assignment_required: ["Assign a feed for each filament.", "fleet.reservations.correctFeed"],
  feed_assignment_incomplete: [
    "Assign a feed for each filament.",
    "fleet.reservations.correctFeed",
  ],
  feed_slot_empty: ["An assigned feed is empty.", "fleet.reservations.reloadFeed"],
  feed_material_changed: [
    "An assigned feed has a different material.",
    "fleet.reservations.correctFeed",
  ],
  feed_color_changed: ["An assigned feed has a different color.", "fleet.reservations.correctFeed"],
  feed_unit_missing: ["An assigned AMS unit is missing.", "fleet.reservations.refreshFeed"],
  feed_state_unknown: [
    "Current feed information is unavailable.",
    "fleet.reservations.refreshFeed",
  ],
  feed_mapping_unsupported: [
    "Feed assignment is unavailable for this printer or AMS.",
    "fleet.reservations.correctFeed",
  ],
  material_mismatch_confirmation_required: ["fleet.reservations.reviewPhysicalSetup"],
} satisfies Record<ReservationReleaseBlockerCode, MessageKey[]>;

export function isReservationReleaseBlocker(code: string): code is ReservationReleaseBlockerCode {
  return Object.hasOwn(releaseBlockerMessages, code);
}

export function reservationReleaseBlockerLabel(blocker: ReservationReleaseBlocker) {
  const guidance = releaseBlockerMessages[blocker.code].map((key) => uiText(key)).join(" ");
  return blocker.slot_key ? `${feedLabel(blocker.slot_key)} · ${guidance}` : guidance;
}

export function reservationLoadingLabel(
  loading: ReservationLoading | undefined,
  destination: string | null,
  tool?: number | null,
): string {
  if (destination === null) return uiText("fleet.reservations.loadPending");
  const slot =
    tool == null ? loading?.slot_key : (loading?.tool_slots?.[tool] ?? loading?.slot_key);
  return uiText("fleet.reservations.load", {
    destination: slot ? `${destination} · ${feedLabel(slot)}` : destination,
  });
}

export function ReservationReplacementGuidance({
  roll,
  destination,
}: {
  roll: ReservationRoll;
  destination: string | null;
}) {
  const locale = useUiLocale();
  const { replacements } = roll;
  if (roll.shortage_g === null && !replacements.length) return null;
  return (
    <div className="space-y-1 text-sm">
      {replacements.length > 0 ? (
        <>
          <p className="font-medium">{uiText("reservations.recommendations")}</p>
          <ul className="space-y-1">
            {replacements.map((replacement) => (
              <li
                key={replacement.spool_id}
                className="wrap-anywhere rounded-md bg-muted/40 px-2 py-1"
              >
                {spoolIdentityLabel(replacement.spool_id, replacement.name)} ·{" "}
                {spoolLocationLabel(replacement)} · {uiText("reservations.free")}{" "}
                {formatReservationGrams(replacement.free_g, locale)}
              </li>
            ))}
          </ul>
        </>
      ) : (
        <p className="text-muted-foreground">{uiText("reservations.chooseReplacement")}</p>
      )}
      <p className="text-muted-foreground">
        {reservationLoadingLabel(roll.loading ?? replacements[0]?.loading, destination)}
      </p>
    </div>
  );
}
