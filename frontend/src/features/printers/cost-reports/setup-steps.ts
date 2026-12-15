import type { CountCoverage } from "@/lib/api/cost-reports";
import { materialReviewNotice } from "../attempts/material-review";
import type { ReportMessage } from "./text";

/** What a missing price input means, and where it is set. */
interface Gap {
  key: string;
  text: ReportMessage;
  href: string | null;
  action: ReportMessage | null;
}

const PRINTER_RATES = "/profiles?tab=printers";
const PRINTERS = "/printers";

/** Each code an attempt reports as missing, as one step the reader can take. */
function gapFor(code: string, missing: readonly string[]): Gap {
  switch (code) {
    case "currency":
      return {
        key: code,
        text: "setup.currency",
        href: PRINTER_RATES,
        action: "setup.setRates",
      };
    case "machine":
      return { key: code, text: "setup.machine", href: PRINTER_RATES, action: "setup.setRates" };
    case "material":
      return { key: code, text: "setup.material", href: "/materials", action: "setup.setPrices" };
    case "electricity":
      return { key: code, text: "setup.electricity", href: PRINTERS, action: "setup.setTariff" };
    default:
      return materialReviewNotice(missing)?.code === code
        ? { key: "review", text: "setup.review", href: null, action: null }
        : { key: "other", text: "setup.other", href: null, action: null };
  }
}

export interface SetupStep extends Gap {
  /** How many prints this step would price. */
  count: number;
}

/**
 * Why prints in the report have no price, most common first: one step per
 * missing input, counted over each print's missing codes, then prints
 * without an energy reading (`measured`).
 */
export function setupSteps(
  measured: CountCoverage,
  missing: readonly (readonly string[])[],
): SetupStep[] {
  const steps = new Map<string, SetupStep>();
  for (const codes of missing) {
    // A print counts once per step, however many of its codes lead there.
    const seen = new Set<string>();
    for (const code of codes) {
      const gap = gapFor(code, codes);
      if (seen.has(gap.key)) continue;
      seen.add(gap.key);
      const step = steps.get(gap.key) ?? { ...gap, count: 0 };
      step.count += 1;
      steps.set(gap.key, step);
    }
  }
  const ordered = [...steps.values()].sort((left, right) => right.count - left.count);
  if (measured.n < measured.eligible)
    ordered.push({
      key: "energy",
      text: "setup.energy",
      href: PRINTERS,
      action: "setup.assignPlug",
      count: measured.eligible - measured.n,
    });
  return ordered;
}
