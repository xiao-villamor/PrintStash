import { parseApiError, userMessage } from "@/lib/errors";
import { useFeatureText, type FeatureText } from "@/lib/feature-text";
import type english from "./messages/en.json";

type TelegramMessage = keyof typeof english;
export type TelegramText = FeatureText<TelegramMessage>;

const loaders = import.meta.glob<Record<TelegramMessage, string>>("./messages/*.json", {
  import: "default",
});

const FAILURES = new Map<string, TelegramMessage>([
  ["telegram_token_refused", "error.telegram_token_refused"],
  ["telegram_bot_in_use", "error.telegram_bot_in_use"],
  ["telegram_unreachable", "error.telegram_unreachable"],
  ["telegram_bot_not_configured", "error.telegram_bot_not_configured"],
]);

/** Why a request failed, in the words of this screen when it has some. */
export function telegramFailure(text: TelegramText, cause: unknown): string {
  const known = FAILURES.get(parseApiError(cause).code);
  return known === undefined ? userMessage(cause) : text(known);
}

export function useTelegramText(): TelegramText | null {
  return useFeatureText("telegram", loaders);
}
