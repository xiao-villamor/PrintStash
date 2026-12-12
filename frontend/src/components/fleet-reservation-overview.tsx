import { useId } from "react";
import { ChevronRight } from "lucide-react";
import {
  formatReservationGrams,
  ReservationReplacementGuidance,
  ReservationStockLine,
} from "@/components/reservation-stock";
import { Button } from "@/components/ui/button";
import { spoolIdentityLabel } from "@/features/printers/spool-display";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import type {
  ReservationQueueIdentity,
  ReservationQueueReview,
  ReservationRoll,
} from "@/types/spool-reservations";

export function RollFacts({
  rolls,
  destination,
}: {
  rolls: ReservationRoll[];
  destination: string | null;
}) {
  const locale = useUiLocale();
  return (
    <ul className="divide-y divide-border">
      {rolls.map((roll) => (
        <li key={roll.stock.spool_id} className="space-y-2 py-2">
          <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
            <strong className="wrap-anywhere">
              {spoolIdentityLabel(roll.stock.spool_id, roll.stock.name)}
            </strong>
            <span className="text-xs text-muted-foreground">
              {uiText("fleet.reservations.demand")} {formatReservationGrams(roll.demand_g, locale)}
            </span>
            {roll.shortage_g !== null && (
              <span className="font-medium text-warning">
                {uiText("fleet.reservations.short", {
                  weight: formatReservationGrams(roll.shortage_g, locale),
                })}
              </span>
            )}
          </div>
          <ReservationStockLine stock={roll.stock} />
          <ReservationReplacementGuidance roll={roll} destination={destination} />
        </li>
      ))}
    </ul>
  );
}

export function FleetReservationOverview({
  data,
  showStock,
  canNavigate,
  hasPreviousPage,
  balancesOpen,
  describeJob,
  onReviewJob,
  onToggleBalances,
  onPreviousPage,
  onNextPage,
  onJobTrigger,
}: {
  data: ReservationQueueReview;
  showStock: boolean;
  canNavigate: boolean;
  hasPreviousPage: boolean;
  balancesOpen: boolean;
  describeJob: (job: ReservationQueueIdentity) => {
    name: string;
    context: string;
    destination: string | null;
  };
  onReviewJob: (jobId: number) => void;
  onToggleBalances: () => void;
  onPreviousPage: () => void;
  onNextPage: (offset: number) => void;
  onJobTrigger: (jobId: number, element: HTMLButtonElement | null) => void;
}) {
  const firstHeading = useId();
  const balancesId = useId();
  const firstShortage = showStock ? data.first_shortage : null;
  const shortageDetails = firstShortage && describeJob(firstShortage);
  const displayJobs = data.jobs.filter(
    (job) => job.job_id !== firstShortage?.job_id && (job.held || job.state !== "no_plan"),
  );
  const nextOffset = data.next_offset;

  function reviewJob(jobId: number) {
    return (
      <Button
        ref={(element) => onJobTrigger(jobId, element)}
        size="sm"
        variant="outline"
        disabled={!canNavigate}
        onClick={() => onReviewJob(jobId)}
      >
        {uiText("fleet.reservations.reviewJob", { id: jobId })}
      </Button>
    );
  }

  return (
    <>
      {firstShortage && shortageDetails && (
        <section
          aria-labelledby={firstHeading}
          className="space-y-2 rounded-md border border-border p-3 text-sm"
        >
          <h3 id={firstHeading} className="font-semibold">
            {uiText("fleet.reservations.firstShortage")}
          </h3>
          <div className="flex flex-wrap items-start justify-between gap-2">
            <div>
              <p>{shortageDetails.name}</p>
              <p className="text-xs text-muted-foreground">{shortageDetails.context}</p>
            </div>
            {reviewJob(firstShortage.job_id)}
          </div>
          <p className="text-xs text-muted-foreground">
            {uiText("fleet.reservations.reservedAhead")}
          </p>
          <RollFacts rolls={firstShortage.rolls} destination={shortageDetails.destination} />
        </section>
      )}
      {!!displayJobs.length && (
        <ul className="divide-y divide-border rounded-md border border-border">
          {displayJobs.map((job) => {
            const details = describeJob(job);
            return (
              <li
                key={job.job_id}
                className="flex flex-wrap items-center justify-between gap-2 p-3 text-sm"
              >
                <div>
                  <p className="wrap-anywhere font-medium">{details.name}</p>
                  <p className="text-xs text-muted-foreground">
                    {details.context}
                    {job.held && ` · ${uiText("fleet.reservations.held")}`}
                  </p>
                </div>
                {reviewJob(job.job_id)}
              </li>
            );
          })}
        </ul>
      )}
      {data.total_jobs === 0 && (
        <p className="text-sm">{uiText("fleet.reservations.stockEmpty")}</p>
      )}
      {(hasPreviousPage || nextOffset !== null) && (
        <div className="flex flex-wrap gap-2">
          <Button
            size="sm"
            variant="outline"
            disabled={!canNavigate || !hasPreviousPage}
            onClick={onPreviousPage}
          >
            {uiText("fleet.reservations.previousPage")}
          </Button>
          <Button
            size="sm"
            variant="outline"
            disabled={!canNavigate || nextOffset === null}
            onClick={() => {
              if (nextOffset !== null) onNextPage(nextOffset);
            }}
          >
            {uiText("fleet.reservations.nextPage")}
          </Button>
        </div>
      )}
      {showStock && !!data.spools.length && (
        <div className="rounded-md border border-border p-3 text-sm">
          <Button
            type="button"
            size="sm"
            variant="ghost"
            className="px-1"
            aria-expanded={balancesOpen}
            aria-controls={balancesId}
            onClick={onToggleBalances}
          >
            <ChevronRight
              className={balancesOpen ? "rotate-90" : undefined}
              size={14}
              aria-hidden
            />
            {uiText("fleet.reservations.spoolBalances")}
          </Button>
          <ul id={balancesId} hidden={!balancesOpen} className="mt-2 divide-y divide-border">
            {data.spools.map((stock) => (
              <li key={stock.spool_id} className="py-2">
                <p className="wrap-anywhere font-medium">
                  {spoolIdentityLabel(stock.spool_id, stock.name)}
                </p>
                <ReservationStockLine stock={stock} />
              </li>
            ))}
          </ul>
        </div>
      )}
    </>
  );
}
