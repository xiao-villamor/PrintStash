/**
 * The Telegram endpoints: one bot for the installation, one chat per reader, and
 * the pairings that link them. The reader's link arrives as two nullable fields
 * and leaves as one state, so a screen cannot read a chat without its bot.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  chooseTelegramLanguage,
  createTelegramPairing,
  disconnectTelegram,
  getTelegramBot,
  getTelegramLink,
  getTelegramPairingState,
  removeTelegramBot,
  saveTelegramBot,
} from "@/lib/api/telegram";
import { getSessionVersion } from "@/lib/session-transport";
import { expectRequest, fetchMock, lastBody, lastCall, respondWith } from "./_wire";

const BOT = {
  username: "workshop_bot",
  locale: "en",
  problem: null,
  updated_at: "2026-01-01T00:00:00Z",
};

beforeEach(() => {
  vi.stubGlobal("fetch", fetchMock);
  fetchMock.mockReset();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("getTelegramBot", () => {
  it("returns the configured bot", async () => {
    respondWith({ bot: BOT });

    expect(await getTelegramBot()).toEqual(BOT);
    expectRequest("/api/v1/telegram/bot");
  });

  it("returns null when there is none", async () => {
    respondWith({ bot: null });

    expect(await getTelegramBot()).toBeNull();
  });
});

describe("saveTelegramBot", () => {
  it("sends the token with the reader's language", async () => {
    respondWith({ bot: BOT });

    await saveTelegramBot({ token: "1:fake", locale: "zh-CN" });

    expect(lastCall().init.method).toBe("PUT");
    expect(lastBody()).toEqual({ token: "1:fake", locale: "zh-CN" });
  });
});

describe("removeTelegramBot", () => {
  it("deletes the bot", async () => {
    respondWith(null, 204);

    await removeTelegramBot();

    expect(lastCall().url).toContain("/api/v1/telegram/bot");
    expect(lastCall().init.method).toBe("DELETE");
  });
});

describe("chooseTelegramLanguage", () => {
  it("sends the language", async () => {
    respondWith(null, 204);

    await chooseTelegramLanguage("es", getSessionVersion());

    expect(lastCall().url).toContain("/api/v1/telegram/language");
    expect(lastCall().init.method).toBe("PUT");
    expect(lastBody()).toEqual({ locale: "es" });
  });

  it("sends nothing once the session that chose has ended", async () => {
    await expect(chooseTelegramLanguage("es", getSessionVersion() - 1)).rejects.toThrow(
      "request_session_changed",
    );

    expect(fetchMock).not.toHaveBeenCalled();
  });
});

describe("getTelegramLink", () => {
  it.each([
    { label: "no bot", bot: null, at: null, link: { state: "no_bot" } },
    {
      label: "no chat yet",
      bot: "workshop_bot",
      at: null,
      link: { state: "unlinked", bot: "workshop_bot" },
    },
    {
      label: "a linked chat",
      bot: "workshop_bot",
      at: "2026-01-01T00:00:00Z",
      link: { state: "linked", bot: "workshop_bot", linkedAt: "2026-01-01T00:00:00Z" },
    },
  ])("reads $label", async ({ bot, at, link }) => {
    respondWith({ bot_username: bot, linked_at: at });

    expect(await getTelegramLink()).toEqual(link);
  });
});

describe("disconnectTelegram", () => {
  it("deletes the reader's own link", async () => {
    respondWith(null, 204);

    await disconnectTelegram();

    expect(lastCall().url).toContain("/api/v1/telegram/me");
    expect(lastCall().init.method).toBe("DELETE");
  });
});

describe("createTelegramPairing", () => {
  it("asks for a link of the chosen kind", async () => {
    respondWith({ id: 5, url: "https://t.me/workshop_bot", expires_at: "2026-01-01T00:10:00Z" });

    await createTelegramPairing({ kind: "group", locale: "fr" });

    expect(lastCall().init.method).toBe("POST");
    expect(lastBody()).toEqual({ kind: "group", locale: "fr" });
  });
});

describe("getTelegramPairingState", () => {
  it("reads the state of one pairing", async () => {
    respondWith({ state: "waiting" });

    expect(await getTelegramPairingState(5)).toBe("waiting");
    expectRequest("/api/v1/telegram/pairings/5");
  });
});
