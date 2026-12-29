import { useMutation } from "@tanstack/react-query";
import { getUser } from "@/lib/auth-store";
import { getSessionVersion } from "@/lib/session-transport";
import type { TelegramLocale } from "@/types/telegram";

/** Tells the bot which language the reader just chose, after the menu that asked has closed. */
export function useTelegramLanguage(): (locale: TelegramLocale) => void {
  const { mutate } = useMutation({
    scope: { id: "telegram" },
    mutationFn: async ([locale, session]: [locale: TelegramLocale, session: number]) =>
      (await import("@/lib/api/telegram")).chooseTelegramLanguage(locale, session),
    onError: console.warn,
  });
  return (locale) => {
    if (getUser()) mutate([locale, getSessionVersion()]);
  };
}
