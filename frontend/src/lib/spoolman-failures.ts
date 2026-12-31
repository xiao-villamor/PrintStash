/**
 * What to tell an administrator when Spoolman could not be used.
 *
 * The server reports a closed reason and, for an HTTP answer, its status. It
 * never forwards Spoolman's own text, which can echo addresses or API keys.
 */
import { parseApiError, userMessage } from "@/lib/errors";
import { uiText } from "@/lib/locale";
import type { SpoolmanFailure } from "@/types";
import type { SpoolmanConsumptionReason, SpoolmanOwnership } from "@/types/spoolman";
import type { MessageKey } from "@/lib/locale";

const consumptionReasons = {
  integration_disabled: "spoolman.reason.integrationDisabled",
  write_disabled: "spoolman.reason.writeDisabled",
  component_absent: "spoolman.reason.componentAbsent",
  slicer_estimate: "spoolman.reason.slicerEstimate",
  native_active: "spoolman.reason.nativeActive",
  native_pending: "spoolman.reason.nativePending",
  not_configured: "spoolman.reason.notConfigured",
  provider_unsupported: "spoolman.reason.providerUnsupported",
  provider_unavailable: "spoolman.reason.providerUnavailable",
  provider_permission_denied: "spoolman.reason.providerPermission",
  provider_timeout: "spoolman.reason.providerTimeout",
  evidence_incomplete: "spoolman.reason.incompleteEvidence",
  controller_identity_unavailable: "spoolman.reason.controllerUnverified",
  native_inactive: "spoolman.reason.nativeInactive",
  native_offline: "spoolman.reason.nativeOffline",
  configuration_changed: "spoolman.reason.configurationChanged",
  native_target_unverified: "spoolman.reason.nativeTargetUnverified",
  spool_mismatch: "spoolman.reason.spoolMismatch",
  attempt_unverified: "spoolman.reason.attemptUnverified",
  attempt_identity_collision: "spoolman.reason.attemptCollision",
  spool_not_chosen: "spoolman.reason.spoolNotChosen",
  interrupted_before_dispatch: "spoolman.reason.interrupted",
  dispatch_outcome_unknown: "spoolman.reason.outcomeUnknown",
  spool_selection_unverified: "spoolman.reason.spoolSelectionUnverified",
  spool_selection_target_changed: "spoolman.reason.spoolSelectionTargetChanged",
  applied: "spoolman.reason.applied",
} satisfies Record<SpoolmanConsumptionReason | SpoolmanOwnership["reason"], MessageKey>;

export function spoolmanConsumptionReason(
  reason: SpoolmanConsumptionReason | SpoolmanOwnership["reason"],
): string {
  return uiText(consumptionReasons[reason]);
}

export function isSpoolSelectionTargetChanged(cause: unknown): boolean {
  const error = parseApiError(cause);
  return error.status === 412 && error.code === "spool_selection_target_changed";
}

const FAILURES: readonly SpoolmanFailure[] = [
  "disabled",
  "not_configured",
  "timeout",
  "unreachable",
  "transport",
  "malformed_inventory",
  "http",
];

export function spoolmanFailureMessage(
  failure: SpoolmanFailure,
  httpStatus: number | null,
): string {
  switch (failure) {
    case "disabled":
      return uiText("Spoolman is turned off.");
    case "not_configured":
      return uiText("Spoolman's address isn't set.");
    case "timeout":
      return uiText("Spoolman didn't answer in time.");
    case "unreachable":
      return uiText("Couldn't connect to Spoolman. Check the address and that it's running.");
    case "transport":
      return uiText("The connection to Spoolman failed.");
    case "malformed_inventory":
      return uiText("materials.malformedInventory");
    case "http":
      return httpStatus === null
        ? uiText("Spoolman refused the request.")
        : uiText("Spoolman answered HTTP {value1}.", { value1: String(httpStatus) });
  }
}

/** The message for a failed Spoolman request, with its reason when the server gave one. */
export function spoolmanErrorMessage(cause: unknown): string {
  const detail = spoolmanDetail(parseApiError(cause).detail);
  if (detail === null) return userMessage(cause);
  return detail.reason === null
    ? uiText("Spoolman is unavailable right now.")
    : spoolmanFailureMessage(detail.reason, detail.httpStatus);
}

/** `{"detail": {"code": "spoolman_unavailable", "reason", "http_status"}}`, or null. */
function spoolmanDetail(
  body: string,
): { reason: SpoolmanFailure | null; httpStatus: number | null } | null {
  let parsed: unknown;
  try {
    parsed = JSON.parse(body);
  } catch {
    return null;
  }
  if (!(parsed instanceof Object) || !("detail" in parsed)) return null;
  const detail = parsed.detail;
  if (!(detail instanceof Object) || !("code" in detail) || detail.code !== "spoolman_unavailable")
    return null;
  const reason = "reason" in detail ? FAILURES.find((failure) => failure === detail.reason) : null;
  const status =
    "http_status" in detail && Number.isInteger(detail.http_status)
      ? Number(detail.http_status)
      : null;
  return { reason: reason ?? null, httpStatus: status };
}
