import { remedy } from "@/features/printers/observed/diagnosis/remedy";
import type { ObservedText } from "@/features/printers/observed/text";
import type { PrinterProvider } from "@/types";
import { discoveryText } from "./text";

/** Why a printer's connection test failed, in words its owner can act on. */
export function connectionProblem(
  code: string,
  provider: PrinterProvider,
  explain: ObservedText | null,
): string {
  if (code.endsWith("authentication_failed")) return discoveryText("test.refused");
  if (code.endsWith("host_unresolved")) return discoveryText("test.unresolved");
  const advice = remedy(code, provider);
  return explain && advice !== "remedy.other"
    ? explain(advice)
    : discoveryText("test.failed", { code });
}
