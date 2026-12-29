import { getJson, jsonHeaders, requestApi, type GetJsonOptions } from "@/lib/api/request";
import { requireSessionVersion } from "@/lib/session-transport";
import type {
  TelegramBot,
  TelegramBotDraft,
  TelegramLink,
  TelegramLocale,
  TelegramPairing,
  TelegramPairingRequest,
  TelegramPairingState,
} from "@/types/telegram";

const TELEGRAM = "/api/v1/telegram";

export async function getTelegramBot(options: GetJsonOptions = {}): Promise<TelegramBot | null> {
  const { bot } = await getJson<{ bot: TelegramBot | null }>(`${TELEGRAM}/bot`, { ...options });
  return bot;
}

export async function saveTelegramBot(
  draft: TelegramBotDraft,
  options: GetJsonOptions = {},
): Promise<void> {
  await requestApi<{ bot: TelegramBot }>(`${TELEGRAM}/bot`, {
    method: "PUT",
    headers: jsonHeaders(),
    body: JSON.stringify(draft),
    signal: options.signal,
  });
}

export function removeTelegramBot(options: GetJsonOptions = {}): Promise<void> {
  return requestApi<void>(`${TELEGRAM}/bot`, { method: "DELETE", signal: options.signal });
}

export async function getTelegramLink(options: GetJsonOptions = {}): Promise<TelegramLink> {
  const { bot_username: bot, linked_at: linkedAt } = await getJson<{
    bot_username: string | null;
    linked_at: string | null;
  }>(`${TELEGRAM}/me`, { ...options });
  if (bot === null) return { state: "no_bot" };
  return linkedAt === null ? { state: "unlinked", bot } : { state: "linked", bot, linkedAt };
}

export function disconnectTelegram(options: GetJsonOptions = {}): Promise<void> {
  return requestApi<void>(`${TELEGRAM}/me`, { method: "DELETE", signal: options.signal });
}

/** Sent only for the session that chose, which may have ended while this module loaded. */
export async function chooseTelegramLanguage(
  locale: TelegramLocale,
  session: number,
): Promise<void> {
  requireSessionVersion(session);
  await requestApi<void>(`${TELEGRAM}/language`, {
    method: "PUT",
    headers: jsonHeaders(),
    body: JSON.stringify({ locale }),
  });
}

export function createTelegramPairing(
  request: TelegramPairingRequest,
  options: GetJsonOptions = {},
): Promise<TelegramPairing> {
  return requestApi<TelegramPairing>(`${TELEGRAM}/pairings`, {
    method: "POST",
    headers: jsonHeaders(),
    body: JSON.stringify(request),
    signal: options.signal,
  });
}

export async function getTelegramPairingState(
  id: number,
  options: GetJsonOptions = {},
): Promise<TelegramPairingState> {
  const { state } = await getJson<{ state: TelegramPairingState }>(`${TELEGRAM}/pairings/${id}`, {
    ...options,
  });
  return state;
}
