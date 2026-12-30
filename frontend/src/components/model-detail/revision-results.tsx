import { formatNumber } from "@/lib/format";
import { useUiLocale } from "@/lib/i18n";
import { currentLocale, uiText } from "@/lib/locale";
import type { ModelPrintJobRead } from "@/types";

import { PRINT_JOB_PRESENTATION } from "./presentation";
import { knownState } from "./print-job-text";

type State = ReturnType<typeof knownState>;

const OTHER_STATES = [
  "failed",
  "unknown",
  "cancelled",
  "paused",
  "printing",
  "started",
  "uploading",
  "queued",
] as const satisfies readonly Exclude<State, "completed">[];

function countLabel(state: State, count: number): string {
  if (state === "completed") return uiText("modelDetail.goodCount", { count });
  if (state === "failed") return uiText("modelDetail.failedCount", { count });
  const label =
    state === "unknown" ? uiText("Print outcome unknown") : PRINT_JOB_PRESENTATION[state].label;
  return uiText("modelDetail.stateCount", {
    count: formatNumber(count),
    status: label.charAt(0).toLocaleLowerCase(currentLocale()) + label.slice(1),
  });
}

/** Where a Revision was printed: one line for each printer, with how its prints ended. */
export function RevisionResults({
  fileId,
  jobs,
}: {
  fileId: number;
  jobs: ModelPrintJobRead[] | null;
}) {
  useUiLocale();
  if (jobs === null) return <span className="text-muted-foreground">{uiText("Not recorded")}</span>;
  const printers = new Map<string, Map<State, number>>();
  for (const job of jobs) {
    if (job.file_id !== fileId || !job.is_print) continue;
    const counts = printers.get(job.printer_name) ?? new Map<State, number>();
    const state = knownState(job);
    counts.set(state, (counts.get(state) ?? 0) + 1);
    printers.set(job.printer_name, counts);
  }
  if (printers.size === 0)
    return <span className="text-muted-foreground">{uiText("No recorded prints")}</span>;
  const rows = [...printers].sort(([left], [right]) =>
    left.localeCompare(right, currentLocale(), { numeric: true }),
  );
  return (
    <ul
      aria-label={uiText("modelDetail.printedOn")}
      className="grid w-full grid-cols-[fit-content(50%)_auto_minmax(0,1fr)] gap-x-3 gap-y-1.5 tabular-nums"
    >
      {rows.map(([printer, counts]) => {
        const good = counts.get("completed");
        return (
          <li key={printer} className="col-span-3 grid grid-cols-subgrid items-baseline">
            <span className="font-medium wrap-anywhere">{printer}</span>
            <span>{good !== undefined && countLabel("completed", good)}</span>
            <span className="text-xs text-muted-foreground">
              {OTHER_STATES.flatMap((state) => {
                const count = counts.get(state);
                return count === undefined
                  ? []
                  : [countLabel(state, count).replaceAll(" ", "\u00a0")];
              }).join(" · ")}
            </span>
          </li>
        );
      })}
    </ul>
  );
}
