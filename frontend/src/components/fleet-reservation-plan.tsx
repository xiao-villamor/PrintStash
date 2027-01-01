import { useEffect, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { reservationLoadingLabel } from "@/components/reservation-stock";
import { SpoolPicker } from "@/components/spool-picker";
import { Button } from "@/components/ui/button";
import { ErrorState } from "@/components/ui/error-state";
import { chooseSpool, currentSpool, type SpoolChoice } from "@/features/printers/spool-plan";
import { formatNumber } from "@/lib/format";
import { uiText } from "@/lib/locale";
import { currentPickerStock, useSpools } from "@/lib/queries";
import { parseApiError } from "@/lib/errors";
import type { SpoolRead } from "@/types";
import type { ReservationQueueDecision, ReservationQueueRow } from "@/types/spool-reservations";

type Reselection = Extract<ReservationQueueDecision, { action: "reselect" }>;
type Choices = ReadonlyMap<number | null, SpoolChoice | null>;

function savedChoice(job: ReservationQueueRow, tool: number | null): SpoolChoice | undefined {
  const planned = job.planned.find(({ tool_index }) => tool === tool_index);
  if (
    !job.selection_target ||
    !planned ||
    (planned.spool_filament_id === null && !job.selection_target.startsWith("local-target-e"))
  )
    return;
  return {
    spool_id: planned.spool_id,
    spool_filament_id: planned.spool_filament_id,
    spool_name: planned.spool_name ?? "",
    spool_selection_target: job.selection_target,
  };
}

function preservedSpool(
  job: ReservationQueueRow,
  tool: number | null,
  inventory: readonly SpoolRead[],
): SpoolRead | undefined {
  const saved = savedChoice(job, tool);
  const proof = job.plan_requirements?.preserved.find(({ tool_index }) => tool === tool_index);
  if (!saved || !proof) return;
  const spool = currentSpool(saved, inventory);
  if (!spool || spool.material?.trim().toLowerCase() !== proof.material) return;
  const color = spool.color_hex?.trim().replace(/^#/, "");
  const rgb =
    color && /^(?:[\da-f]{6}|[\da-f]{8})$/i.test(color)
      ? `#${color.slice(0, 6).toUpperCase()}`
      : null;
  if (rgb === proof.color_hex) return spool;
}

type VerifiedSpool = SpoolRead & { selection_target: string };

function selectableSpool(
  spool: SpoolRead,
  job: ReservationQueueRow,
  tool: number | null,
): spool is VerifiedSpool {
  const material = spool.material?.trim();
  const required = job.plan_requirements?.required_materials?.find(
    ({ tool_index }) => tool_index === tool,
  )?.material;
  // The server compares case-folded material names. Only rule out obvious
  // mismatches here, where the ASCII comparison has the same semantics.
  const incompatible =
    material && required && /^\p{ASCII}+$/u.test(material) && required !== material.toLowerCase();
  return Boolean(
    !spool.archived &&
    spool.selection_target &&
    (spool.filament_id !== null || spool.selection_target.startsWith("local-target-e")) &&
    material &&
    !incompatible,
  );
}

function currentChoice(
  job: ReservationQueueRow,
  tool: number | null,
  choices: Choices,
  inventory: readonly SpoolRead[],
): VerifiedSpool | undefined {
  const choice = choices.get(tool);
  const spool = choice
    ? currentSpool(choice, inventory)
    : choices.has(tool)
      ? undefined
      : preservedSpool(job, tool, inventory);
  return spool && selectableSpool(spool, job, tool) ? spool : undefined;
}

function replacementPlan(
  job: ReservationQueueRow,
  roles: readonly (number | null)[],
  choices: Choices,
  inventory: readonly SpoolRead[],
): Reselection | undefined {
  if (!job.plan_requirements?.demand_ready || choices.size === 0 || roles.length === 0) return;
  const plan: Reselection["spool_plan"] = [];
  let target: string | undefined;
  for (const tool of roles) {
    const spool = currentChoice(job, tool, choices, inventory);
    if (!spool?.selection_target || (target && spool.selection_target !== target)) return;
    target = spool.selection_target;
    plan.push({
      tool_index: tool,
      spool_id: spool.id,
      spool_name: chooseSpool(spool).spool_name,
      spool_filament_id: spool.filament_id,
    });
  }
  if (target) return { action: "reselect", spool_selection_target: target, spool_plan: plan };
}

export function FleetReservationPlan({
  job,
  destination,
  disabled,
  busy,
  expired,
  onSave,
  onCancel,
  onDenied,
}: {
  job: ReservationQueueRow;
  destination: string | null;
  disabled: boolean;
  busy: boolean;
  expired: boolean;
  onSave: (plan: Reselection) => void;
  onCancel: () => void;
  onDenied: () => void;
}) {
  const [choices, setChoices] = useState<Choices>(new Map());
  const client = useQueryClient();
  const requirements = job.plan_requirements;
  const roles =
    requirements?.kind === "whole"
      ? [null]
      : requirements?.kind === "per_tool"
        ? requirements.tool_indexes
        : [];
  const hasRoles = roles.length > 0;
  const stock = useSpools({ enabled: hasRoles });
  const { isFetchedAfterMount, isFetching, refetch } = stock;
  const requestedFreshCatalog = useRef(false);
  const status = parseApiError(stock.error).status;
  const denied = status === 401 || status === 403;
  const cancel = (
    <Button size="sm" type="button" variant="outline" disabled={busy} onClick={onCancel}>
      {uiText("Cancel")}
    </Button>
  );
  useEffect(() => {
    if (hasRoles && denied) onDenied();
  }, [hasRoles, denied, onDenied]);

  useEffect(() => {
    // A cached catalog can predate an inventory switch in another session.
    // Wait for this editor's first verified catalog before carrying forward a role.
    if (
      !hasRoles ||
      expired ||
      denied ||
      isFetchedAfterMount ||
      isFetching ||
      requestedFreshCatalog.current
    )
      return;
    requestedFreshCatalog.current = true;
    void refetch();
  }, [hasRoles, expired, denied, isFetchedAfterMount, isFetching, refetch]);

  if (!hasRoles) {
    return (
      <>
        {job.reason !== "demand_unverified" && (
          <p className="text-sm text-muted-foreground">
            {uiText("reservations.reason.demandUnverified")}
          </p>
        )}
        {cancel}
      </>
    );
  }

  const inventory = !isFetchedAfterMount || isFetching || denied ? [] : (stock.data ?? []);
  const loading = (!isFetchedAfterMount || isFetching) && !stock.isError;
  const ready = replacementPlan(job, roles, choices, inventory);

  return (
    <div className="space-y-3">
      <p className="text-sm text-muted-foreground" role={loading ? "status" : undefined}>
        {loading ? uiText("Loading…") : uiText("fleet.reservations.chooseAgain")}
      </p>
      {!requirements?.demand_ready && job.reason !== "demand_unverified" && (
        <p className="text-sm text-muted-foreground">
          {uiText("reservations.reason.demandUnverified")}
        </p>
      )}
      {stock.isError && (
        <ErrorState
          message={uiText(
            denied ? "fleet.reservations.accessUnavailable" : "fleet.reservations.stockUnavailable",
          )}
          onRetry={denied || expired ? undefined : () => void stock.refetch()}
          retryLabel={uiText("Retry")}
          retrying={stock.isFetching}
        />
      )}
      <ul className="space-y-3" aria-label={uiText("fleet.reservations.replacementPlan")}>
        {roles.map((tool) => {
          const selection = currentChoice(job, tool, choices, inventory);
          const retained = selection && preservedSpool(job, tool, inventory)?.id === selection.id;
          const previous = savedChoice(job, tool);
          const roll = job.rolls.find(({ stock }) => stock.spool_id === previous?.spool_id);
          return (
            // Leave room for the location and decision while the catalog loads.
            <li key={tool === null ? "whole" : tool} className="min-h-26 space-y-1">
              <SpoolPicker
                inventory={inventory}
                label={
                  tool === null
                    ? uiText("fleet.reservations.wholeSpool")
                    : uiText("fleet.reservations.toolSpool", { index: formatNumber(tool) })
                }
                value={selection?.id ?? null}
                canSelect={(spool) => selectableSpool(spool, job, tool)}
                disabled={disabled || inventory.length === 0}
                onChange={(id) => {
                  if (disabled) return;
                  const spool = inventory.find((entry) => entry.id === id);
                  setChoices((previous) =>
                    new Map(previous).set(tool, spool ? chooseSpool(spool) : null),
                  );
                }}
              />
              {selection && !expired && (
                <p className="text-sm text-muted-foreground">
                  {retained ? (
                    uiText("fleet.reservations.planRetained")
                  ) : (
                    <>
                      <span className="font-medium">
                        {uiText("fleet.reservations.planChanged")}
                      </span>
                      {" · "}
                      {reservationLoadingLabel(
                        roll?.loading ?? roll?.replacements[0]?.loading,
                        destination,
                        tool,
                      )}
                    </>
                  )}
                </p>
              )}
            </li>
          );
        })}
      </ul>
      <div className="flex flex-wrap gap-2">
        <Button
          size="sm"
          type="button"
          disabled={disabled || !ready}
          onClick={() => {
            if (!ready) return;
            const latest = currentPickerStock(client);
            const plan = latest && replacementPlan(job, roles, choices, latest);
            if (plan) onSave(plan);
          }}
        >
          {uiText("fleet.reservations.saveReplacement")}
        </Button>
        {cancel}
      </div>
    </div>
  );
}
