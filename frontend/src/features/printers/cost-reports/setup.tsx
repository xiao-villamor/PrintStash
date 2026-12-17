import { CircleAlert } from "lucide-react";

import { StatsPanel } from "@/components/statistics/stats-panel";
import { Button, buttonVariants } from "@/components/ui/button";
import type { CountCoverage } from "@/lib/api/cost-reports";
import { formatNumber } from "@/lib/format";
import { Link } from "@/lib/link";
import { setupSteps, type RecordGap } from "./setup-steps";
import { reportText as t } from "./text";

/**
 * The report's setup state above its figures: for every missing input, how
 * many prints it leaves unpriced and where to set it. The headline below
 * already counts the fully priced prints. Hidden once every print is priced
 * and measured.
 */
export function SetupChecklist({
  priced,
  measured,
  missing,
  onRecords,
}: {
  onRecords: (filter: RecordGap) => void;
  /** Prints with a complete price. */
  priced: CountCoverage;
  /** Prints with an energy reading. */
  measured: CountCoverage;
  /** Each print's missing price inputs, as the report names them. */
  missing: readonly (readonly string[])[];
}) {
  const steps = setupSteps(measured, missing);
  if (!steps.length || !priced.eligible) return null;
  return (
    <StatsPanel title={t("setup.title")}>
      <div className="grid gap-3 p-4">
        <ol className="grid gap-2">
          {steps.map((step) => (
            <li
              key={step.key}
              className="flex flex-wrap items-center gap-x-3 gap-y-1 rounded-md border px-3 py-2"
            >
              <CircleAlert aria-hidden className="size-4 shrink-0 text-warning" />
              <span className="min-w-0 flex-1 basis-36 text-sm wrap-anywhere">
                {t(step.text, { count: formatNumber(step.count) })}
              </span>
              {step.href !== null ? (
                <Link
                  href={step.href}
                  className={buttonVariants({
                    variant: "outline",
                    size: "xs",
                    className: "h-auto min-h-8 max-w-full py-1.5 whitespace-normal",
                  })}
                >
                  {t(step.action)}
                </Link>
              ) : (
                <Button
                  type="button"
                  variant="outline"
                  size="xs"
                  onClick={() => onRecords(step.key)}
                >
                  {t(step.action)}
                </Button>
              )}
            </li>
          ))}
        </ol>
      </div>
    </StatsPanel>
  );
}
