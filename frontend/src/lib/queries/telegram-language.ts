import { useMutation } from "@tanstack/react-query";
import { getUser } from "@/lib/auth-store";
import { getSessionVersion, requireSessionVersion } from "@/lib/session-transport";
import type { TelegramLocale } from "@/types/telegram";

/** Tells the bot which language the reader just chose, after the menu that asked has closed. */
export function useTelegramLanguage(): (locale: TelegramLocale) => void {
  const { mutate } = useMutation({
    retry: false,
    scope: { id: "telegram-language" },
    mutationFn: async ({ locale, session }: { locale: TelegramLocale; session: number }) => {
      const { chooseTelegramLanguage } = await import("@/lib/api/telegram");
      requireSessionVersion(session);
      await chooseTelegramLanguage(locale);
    },
    onError: (error) => console.warn("the Telegram bot kept its language:", error),
  });
  return (locale) => {
    if (getUser()) mutate({ locale, session: getSessionVersion() });
  };
}
