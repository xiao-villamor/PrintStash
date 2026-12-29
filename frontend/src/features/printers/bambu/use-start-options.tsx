import { Suspense, useState } from "react";

import type { PrinterRead } from "@/types";
import type { StartOption, StartOptions } from "@/types/printers";
import { StartOptionsField } from "./lazy-start-options-field";

type StartTarget = Pick<PrinterRead, "id" | "start_options">;

/**
 * What someone decides about a start on `targets`. Only options every target supports
 * are offered, and a choice belongs to the file and plate in `key`.
 */
export function useStartOptions(key: string, targets: readonly StartTarget[]) {
  const [choice, setChoice] = useState<{ key: string; options: StartOptions }>({
    key,
    options: {},
  });
  const [first, ...others] = targets;
  const offered = (first?.start_options ?? []).filter((option) =>
    others.every((printer) => printer.start_options?.includes(option)),
  );
  const current = choice.key === key ? choice.options : {};
  const options: StartOptions = {};
  for (const option of offered) {
    const enabled = current[option];
    if (enabled !== undefined) options[option] = enabled;
  }
  const chosen = Object.keys(options).length > 0 ? options : undefined;

  function choose(option: StartOption, enabled: boolean | undefined) {
    setChoice({ key, options: { ...current, [option]: enabled } });
  }

  return {
    of: (printerId: number | undefined) =>
      targets.some((printer) => printer.id === printerId) ? chosen : undefined,
    field:
      offered.length > 0 ? (
        <Suspense fallback={null}>
          <StartOptionsField offered={offered} chosen={options} onChange={choose} />
        </Suspense>
      ) : null,
  };
}
