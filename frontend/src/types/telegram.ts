/** The languages the bot speaks. */
export type TelegramLocale = "en" | "es" | "fr" | "de" | "ja" | "zh-CN";

export type TelegramChatKind = "person" | "group";

export type TelegramBotProblem = "unauthorized" | "another_reader" | "webhook" | "unreachable";

export interface TelegramBot {
  username: string;
  locale: TelegramLocale;
  problem: TelegramBotProblem | null;
  updated_at: string;
}

export interface TelegramBotDraft {
  token: string;
  locale: TelegramLocale;
}

/** The reader's own chat with the bot. */
export type TelegramLink =
  | { state: "no_bot" }
  | { state: "unlinked"; bot: string }
  | { state: "linked"; bot: string; linkedAt: string };

export interface TelegramPairingRequest {
  kind: TelegramChatKind;
  locale: TelegramLocale;
}

export interface TelegramPairing {
  id: number;
  url: string;
  expires_at: string;
}

export type TelegramPairingState = "waiting" | "linked" | "expired";
