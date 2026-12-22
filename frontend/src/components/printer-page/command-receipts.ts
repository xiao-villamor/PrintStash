import type { CommandResult } from "@/components/printer-bed-surface";
import type { CommandReceipts } from "@/components/printer-controls";
import { userMessage } from "@/lib/errors";
import { formatNumber } from "@/lib/format";
import { uiText, type MessageDescriptor } from "@/lib/locale";

export type CommandSuccess = MessageDescriptor | { target: number };

export type CommandOutcome =
  | { kind: "success"; message: CommandSuccess }
  | Extract<CommandResult, { kind: "error" }>;

export type CommandOutcomes = Partial<Record<keyof CommandReceipts, CommandOutcome>>;

export function displayCommandReceipts(outcomes: CommandOutcomes): CommandReceipts {
  const receipts: CommandReceipts = {};
  for (const key of Object.keys(outcomes)) {
    // SAFETY: the keys are printer command panels or the emergency stop.
    const panel = key as keyof CommandReceipts;
    const outcome = outcomes[panel];
    if (!outcome) continue;
    if (outcome.kind === "error") {
      receipts[panel] = { kind: "error", message: userMessage(outcome.error) };
      continue;
    }
    const { message } = outcome;
    receipts[panel] = {
      kind: "success",
      message:
        "target" in message
          ? uiText("Target command sent for {value1} °C", { value1: formatNumber(message.target) })
          : uiText(message.key, message.values),
    };
  }
  return receipts;
}
