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
const GROUP = "group:";
const groupChoice = (name: string) => `${GROUP}${name}`;

function plannedDestination(plan: MultipartBuildPlan | null): string {
  if (plan === null) return "";
  if (plan.strategy !== "manual")
    return plan.target_group === null ? "" : groupChoice(plan.target_group);
  return plan.printer_id === null || plan.changes.includes("printer")
    ? NO_PRINTER
    : String(plan.printer_id);
}

interface BuildPartPlanProps {
  build: MultipartBuild;
  part: MultipartBuildPart;
  printers: PrinterRead[];
  printersLoaded: boolean;
  disabled: boolean;
  mutate: (operation: () => Promise<MultipartBuild>) => Promise<boolean>;
}

function usePartPlan({ build, part, printers, printersLoaded, mutate }: BuildPartPlanProps) {
  const { user } = useAuth();
  const { plan } = part;
  const [draft, setDraft] = useState<{ units?: number; count?: number; printer?: string }>({});
  const changed = (change: MultipartBuildPlanChange) => plan?.changes.includes(change) ?? false;
  const plannedPrinter = plannedDestination(plan);
  const units = draft.units ?? plan?.units_per_job ?? 1;
  const printer = draft.printer ?? plannedPrinter;
  const destination = printers.find((item) => String(item.id) === printer);
  const administrator = user?.is_superuser === true;
  const groups = administrator
    ? [...new Set(printers.flatMap((item) => (item.group ? [item.group] : [])))].sort()
    : [];
  const group = printer.startsWith(GROUP) ? printer.slice(GROUP.length) : undefined;
  const groupReady = group !== undefined && groups.includes(group);
  const groupGone =
    (group === plan?.target_group && changed("group")) || (administrator && printersLoaded);
  const unusableGroup = groupGone && !groupReady ? group : undefined;
  const canRoute = printer ? destination !== undefined || groupReady : administrator;
  const [pending, setPending] = useState<"plan" | "queue" | null>(null);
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
  const commit = (action: "plan" | "queue", operation: () => Promise<MultipartBuild>) => {
    setPending(action);
    void mutate(operation).then((done) => {
      setPending(null);
      if (!done) return;
      setDraft({});
      setAcceptedExcess(null);
    });
  };
  const savePlan = () =>
    commit("plan", () =>
      saveBuildPartPlan(build.id, part.id, {
        version: build.version,
        units_per_job: units,
        job_count: count,
        strategy,
        printer_id: destination?.id,
        target_group: group,
      }),
    );
  const queue = () =>
    commit("queue", () =>
      queueBuildPart(build.id, part.id, {
        version: build.version,
        units_per_job: units,
        job_count: count,
        expected_remaining_units: part.unreserved_units,
        confirm_excess: excessAccepted,
        routing: { strategy, printer_id: destination?.id, target_group: group },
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
    groups,
    group,
    groupReady,
    unusableGroup,
    canRoute,
    pending,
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

function DestinationField({
  printers,
  groups,
  value,
  group,
  unavailable,
  disabled,
  onChange,
}: {
  printers: PrinterRead[];
  groups: string[];
  value: string;
  group: string | undefined;
  unavailable: boolean;
  disabled: boolean;
  onChange: (value: string) => void;
}) {
  const { t } = useI18n();
  const { user } = useAuth();
  return (
    <label className="field-label">
      {t("build.printer")}
      <select
        className={inputClasses}
        disabled={disabled}
        value={value}
        onChange={(event) => onChange(event.target.value)}
      >
        {unavailable && (
          <option value={value} disabled>
            {group ?? t("build.choosePrinter")}
          </option>
        )}
        <option value="">
          {t(user?.is_superuser ? "build.automatic" : "build.choosePrinter")}
        </option>
        {groups.length > 0 && (
          <optgroup label={t("Group")}>
            {groups.map((name) => (
              <option key={name} value={groupChoice(name)}>
                {name}
              </option>
            ))}
          </optgroup>
        )}
        <optgroup label={t("Printers")}>
          {printers.map((item) => (
            <option key={item.id} value={item.id}>
              {item.name}
            </option>
          ))}
        </optgroup>
      </select>
    </label>
  );
}

function PlanChanges({
  plan,
  remaining,
  unusableGroup,
}: {
  plan: MultipartBuildPlan | null;
  remaining: number;
  unusableGroup: string | undefined;
}) {
  const { t } = useI18n();
  const changes = plan?.changes.filter((change) => change !== "group") ?? [];
  if (changes.length === 0 && unusableGroup === undefined) return null;
  return (
    <div role="status" className="space-y-1 rounded-md bg-muted px-4 py-3 text-sm">
      {plan && changes.includes("remaining") && (
        <p>
          {t("build.remainingChanged", {
            before: String(plan.remaining_units),
            now: String(remaining),
          })}
        </p>
      )}
      {changes.includes("revision") && <p>{t("build.planRevisionChanged")}</p>}
      {changes.includes("printer") && <p>{t("build.planPrinterGone")}</p>}
      {unusableGroup !== undefined && <p>{t("build.planGroupGone", { group: unusableGroup })}</p>}
    </div>
  );
}

/** How a part's remaining pieces will be printed. It stays with the build once saved. */
export function BuildPartPlan(props: BuildPartPlanProps) {
  const { part, printers, disabled } = props;
  const { t } = useI18n();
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
    groups,
    group,
    groupReady,
    unusableGroup,
    canRoute,
    pending,
    excess,
    excessAccepted,
    acceptExcess,
    planning,
    planSaved,
    savePlan,
    lastFailure,
    elsewhere,
  } = usePartPlan(props);
  const showExcess = planning && excess > 0;
  const canQueue =
    !disabled &&
    planning &&
    canRoute &&
    lastFailure.problem === null &&
    (!showExcess || excessAccepted);
  return (
    <>
      <form
        {...validation.formProps}
        className="space-y-4 border-t border-border pt-4"
        onSubmit={(event) =>
          validation.handle(event, () => {
            event.preventDefault();
            if (canQueue) elsewhere.ask();
          })
        }
      >
        <FieldErrors errors={validation.errors}>
          {planning && (
            <PlanChanges
              plan={plan}
              remaining={part.unreserved_units}
              unusableGroup={unusableGroup}
            />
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
            <DestinationField
              printers={printers}
              groups={groups}
              value={printer}
              unavailable={!!printer && !destination && !groupReady}
              group={group}
              disabled={disabled}
              onChange={setPrinter}
            />
          </div>
          <FailedDestinationNote {...lastFailure} />
          {showExcess && (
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
            <Button type="submit" loading={pending === "queue"} disabled={!canQueue}>
              {t("build.queue")}
            </Button>
            <Button
              type="button"
              variant="outline"
              loading={pending === "plan"}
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
