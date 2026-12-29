import { queryOptions, skipToken, useMutation, useQueryClient } from "@tanstack/react-query";
import * as telegramApi from "@/lib/api/telegram";
import { getUser } from "@/lib/auth-store";
import { isUnknownOutcome } from "@/lib/errors";
import { notificationKeys } from "@/lib/queries/settings-notifications";
import { getSessionVersion, requireSessionVersion } from "@/lib/session-transport";
import { useCommandLifecycle } from "@/lib/use-command-lifecycle";
import type { TelegramBotDraft, TelegramLocale, TelegramPairingRequest } from "@/types/telegram";

const BOT_CHECK_MS = 15_000;
const PAIRING_POLL_MS = 2_000;

export const telegramKeys = {
  bot: [...notificationKeys.telegram, "bot"] as const,
  link: [...notificationKeys.telegram, "link"] as const,
  pairing: (id: number | null) => ["telegram-pairing", id] as const,
};

export function telegramBotOptions() {
  return queryOptions({
    queryKey: telegramKeys.bot,
    queryFn: ({ signal }) => telegramApi.getTelegramBot({ signal }),
    refetchInterval: ({ state }) => (state.data ? BOT_CHECK_MS : false),
    retry: false,
  });
}

export function telegramLinkOptions() {
  return queryOptions({
    queryKey: telegramKeys.link,
    queryFn: ({ signal }) => telegramApi.getTelegramLink({ signal }),
    retry: false,
  });
}

/** Asks whether a pairing was used, until it is or it expires. */
export function telegramPairingOptions(id: number | null) {
  return queryOptions({
    queryKey: telegramKeys.pairing(id),
    queryFn:
      id === null ? skipToken : ({ signal }) => telegramApi.getTelegramPairingState(id, { signal }),
    enabled: ({ state }) => state.data === undefined || state.data === "waiting",
    refetchInterval: PAIRING_POLL_MS,
    staleTime: 0,
    gcTime: 0,
    retry: false,
  });
}

/** Tells the bot which language the reader just chose, after the menu that asked has closed. */
export function useTelegramLanguage(): (locale: TelegramLocale) => void {
  const { mutate } = useMutation({
    retry: false,
    scope: { id: "telegram-language" },
    mutationFn: ({ locale, session }: { locale: TelegramLocale; session: number }) => {
      requireSessionVersion(session);
      return telegramApi.chooseTelegramLanguage(locale);
    },
    onError: (error) => console.warn("the Telegram bot kept its language:", error),
  });
  return (locale) => {
    if (getUser()) mutate({ locale, session: getSessionVersion() });
  };
}

export function useTelegramCommands() {
  const client = useQueryClient();
  const lifecycle = useCommandLifecycle();
  const refresh = () => client.invalidateQueries({ queryKey: notificationKeys.all });

  async function run<T>(session: number, operation: (signal: AbortSignal) => Promise<T>) {
    requireSessionVersion(session);
    if (!lifecycle.isLive()) throw new DOMException("Telegram settings disposed", "AbortError");
    const request = lifecycle.begin();
    const current = () => {
      requireSessionVersion(session);
      request.signal.throwIfAborted();
    };
    try {
      const result = await operation(request.signal);
      current();
      return result;
    } catch (error) {
      current();
      if (isUnknownOutcome(error)) void refresh();
      throw error;
    } finally {
      lifecycle.end(request);
    }
  }

  function change(session: number, operation: (signal: AbortSignal) => Promise<void>) {
    return run(session, async (signal) => {
      await operation(signal);
      await refresh();
    });
  }

  return {
    refresh,
    save: (draft: TelegramBotDraft, session: number) =>
      change(session, (signal) => telegramApi.saveTelegramBot(draft, { signal })),
    remove: (session: number) =>
      change(session, (signal) => telegramApi.removeTelegramBot({ signal })),
    disconnect: (session: number) =>
      change(session, (signal) => telegramApi.disconnectTelegram({ signal })),
    pair: (request: TelegramPairingRequest, session: number) =>
      run(session, (signal) => telegramApi.createTelegramPairing(request, { signal })),
  };
}
