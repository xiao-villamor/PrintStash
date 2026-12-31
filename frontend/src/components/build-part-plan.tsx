import { useState } from "react";

import { FailedDestinationNote } from "@/components/failed-destination";
import { useElsewhereReview } from "@/components/use-elsewhere-review";
import { useFailedDestination } from "@/components/use-failed-destination";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { FieldErrors } from "@/components/ui/field-errors";
import { FormField } from "@/components/ui/form-field";
import { Input, inputClasses } from "@/components/ui/input";
import { queueBuildPart, saveBuildPartPlan } from "@/lib/api/multipart-builds";
import { useAuth } from "@/lib/auth-context";
import { useFormValidation } from "@/lib/form-validation";
import { useI18n } from "@/lib/i18n";
import { fieldProblem, wholeNumberProblem } from "@/lib/whole-number";
import type { PrinterRead, RoutingStrategy } from "@/types";
import type {
  MultipartBuild,
  MultipartBuildPart,
  MultipartBuildPlan,
  MultipartBuildPlanChange,
} from "@/types/multipart-builds";

const MAX_UNITS = 10_000;
const MAX_JOBS = 1000;
const NO_PRINTER = "none";

interface BuildPartPlanProps {
  build: MultipartBuild;
  part: MultipartBuildPart;
  printers: PrinterRead[];
  disabled: boolean;
  mutate: (operation: () => Promise<MultipartBuild>) => Promise<boolean>;
}

function usePartPlan({ build, part, printers, mutate }: BuildPartPlanProps) {
  const { user } = useAuth();
  const { plan } = part;
  const [draft, setDraft] = useState<{ units?: number; count?: number; printer?: string }>({});
  const changed = (change: MultipartBuildPlanChange) => plan?.changes.includes(change) ?? false;
  const plannedPrinter =
    plan?.strategy === "manual"
      ? plan.printer_id !== null && !changed("printer")
        ? String(plan.printer_id)
        : NO_PRINTER
      : "";
  const units = draft.units ?? plan?.units_per_job ?? 1;
  const printer = draft.printer ?? plannedPrinter;
  const destination = printers.find((item) => String(item.id) === printer);
  const canRoute = printer ? destination !== undefined : user?.is_superuser === true;
  const [acceptedExcess, setAcceptedExcess] = useState<number | null>(null);
  const plannedCount =
    draft.units === undefined && !changed("remaining") ? plan?.job_count : undefined;
  const count =
    draft.count ??
    plannedCount ??
    Math.max(1, Math.min(100, Math.ceil(part.unreserved_units / Math.max(1, units))));
  const excess = Math.max(count * units - part.unreserved_units, 0);
  const excessAccepted = acceptedExcess === excess;
  const strategy: RoutingStrategy = destination
    ? "manual"
    : plan?.strategy === "default" && draft.printer === undefined
      ? "default"
      : "least_busy";
  const planSaved =
    plan !== null &&
    plan.changes.length === 0 &&
    plan.units_per_job === units &&
    plan.job_count === count &&
    plannedPrinter === printer;
  const planning = part.unreserved_units > 0 && part.queueable;
  const lastFailure = useFailedDestination(
    planning ? part.revision_id : null,
    undefined,
    part.attempts.map(({ id, state }) => `${id}:${state}`).join(),
  );
  const commit = (operation: () => Promise<MultipartBuild>) =>
    void mutate(operation).then((done) => {
      if (!done) return;
      setDraft({});
      setAcceptedExcess(null);
    });
  const savePlan = () =>
    commit(() =>
      saveBuildPartPlan(build.id, part.id, {
        version: build.version,
        units_per_job: units,
        job_count: count,
        strategy,
        printer_id: destination?.id,
      }),
    );
  const queue = () =>
    commit(() =>
      queueBuildPart(build.id, part.id, {
        version: build.version,
        units_per_job: units,
        job_count: count,
        expected_remaining_units: part.unreserved_units,
        confirm_excess: excessAccepted,
        routing: { strategy, printer_id: destination?.id },
      }),
    );
  const elsewhere = useElsewhereReview(
    lastFailure,
    [destination],
    [build.version, units, count, printer].join(),
    queue,
  );
  const setUnits = (next: number) => {
    setDraft((current) => ({ printer: current.printer, units: next }));
    setAcceptedExcess(null);
  };
  const setCount = (next: number) => {
    setDraft((current) => ({ ...current, count: next }));
    setAcceptedExcess(null);
  };
  return {
    units,
    setUnits,
    count,
    setCount,
    printer,
    setPrinter: (next: string) => setDraft((current) => ({ ...current, printer: next })),
    destination,
    canRoute,
    excess,
    excessAccepted,
    acceptExcess: (accepted: boolean) => setAcceptedExcess(accepted ? excess : null),
    planning,
    planSaved,
    savePlan,
    lastFailure,
    elsewhere,
  };
}

function PlanChanges({ plan, remaining }: { plan: MultipartBuildPlan; remaining: number }) {
  const { t } = useI18n();
  if (plan.changes.length === 0) return null;
  const changed = (change: MultipartBuildPlanChange) => plan.changes.includes(change);
  return (
    <div role="status" className="space-y-1 rounded-md bg-muted px-4 py-3 text-sm">
      {changed("remaining") && (
        <p>
          {t("build.remainingChanged", {
            before: String(plan.remaining_units),
            now: String(remaining),
          })}
        </p>
      )}
      {changed("revision") && <p>{t("build.planRevisionChanged")}</p>}
      {changed("printer") && <p>{t("build.planPrinterGone")}</p>}
    </div>
  );
}

/** How a part's remaining pieces will be printed. It stays with the build once saved. */
export function BuildPartPlan(props: BuildPartPlanProps) {
  const { part, printers, disabled } = props;
  const { t } = useI18n();
  const { user } = useAuth();
  const validation = useFormValidation();
  const { plan } = part;
  const {
    units,
    setUnits,
    count,
    setCount,
    printer,
    setPrinter,
    destination,
    canRoute,
    excess,
    excessAccepted,
    acceptExcess,
    planning,
    planSaved,
    savePlan,
    lastFailure,
    elsewhere,
  } = usePartPlan(props);
  return (
    <>
      <form
        {...validation.formProps}
        className="space-y-4 border-t border-border pt-4"
        onSubmit={(event) =>
          validation.handle(event, () => {
            event.preventDefault();
            if (canRoute) elsewhere.ask();
          })
        }
      >
        <FieldErrors errors={validation.errors}>
          {planning && plan !== null && (
            <PlanChanges plan={plan} remaining={part.unreserved_units} />
          )}
          <div className="grid gap-4 @min-[34rem]/part:grid-cols-3">
            <FormField label={t("build.unitsPerFile")} htmlFor={`build-units-${part.id}`}>
              <Input
                id={`build-units-${part.id}`}
                type="number"
                min={1}
                max={MAX_UNITS}
                required
                disabled={disabled}
                ref={fieldProblem(wholeNumberProblem(units, 1, MAX_UNITS))}
                value={units}
                onChange={(event) => setUnits(Number(event.target.value))}
              />
            </FormField>
            <FormField label={t("build.jobs")} htmlFor={`build-jobs-${part.id}`}>
              <Input
                id={`build-jobs-${part.id}`}
                type="number"
                min={1}
                max={MAX_JOBS}
                required
                disabled={disabled}
                ref={fieldProblem(wholeNumberProblem(count, 1, MAX_JOBS))}
                value={count}
                onChange={(event) => setCount(Number(event.target.value))}
              />
            </FormField>
            <label className="field-label">
              {t("build.printer")}
              <select
                className={inputClasses}
                disabled={disabled}
                value={printer}
                onChange={(event) => setPrinter(event.target.value)}
              >
                {printer && !destination && (
                  <option value={printer} disabled>
                    {t("build.choosePrinter")}
                  </option>
                )}
                <option value="">
                  {t(user?.is_superuser ? "build.automatic" : "build.choosePrinter")}
                </option>
                {printers.map((item) => (
                  <option key={item.id} value={item.id}>
                    {item.name}
                  </option>
                ))}
              </select>
            </label>
          </div>
          <FailedDestinationNote {...lastFailure} />
          {excess > 0 && (
            <label className="flex items-center gap-2">
              <Checkbox
                disabled={disabled}
                checked={excessAccepted}
                onChange={(value) => acceptExcess(value === true)}
              />
              {t("build.excess", { count: String(excess) })}
            </label>
          )}
          <div className="flex flex-wrap items-center gap-3">
            <Button
              type="submit"
              disabled={
                disabled ||
                !planning ||
                !canRoute ||
                lastFailure.problem !== null ||
                (excess > 0 && !excessAccepted)
              }
            >
              {t("build.queue")}
            </Button>
            <Button
              type="button"
              variant="outline"
              disabled={disabled || !planning || !canRoute || planSaved}
              onClick={(event) => {
                const { form } = event.currentTarget;
                if (form && validation.validate(form)) savePlan();
              }}
            >
              {t("build.savePlan")}
            </Button>
            {planning && (
              <p className="text-sm text-muted-foreground">
                {t(planSaved ? "build.planSaved" : "build.planUnsaved")}
              </p>
            )}
          </div>
        </FieldErrors>
      </form>
      {elsewhere.dialog}
    </>
  );
}
