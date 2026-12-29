/**
 * The bot an administrator sets up once, and the chat each person links to it.
 *
 * The token is written and never read back. A bot that stopped hearing people looks
 * healthy from Telegram, so its problem is said here in words with the way out. People
 * without administrator rights see their own chat and nothing of the bot's settings.
 */
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { TelegramCard } from "@/components/settings/telegram/telegram-card";
import { clearLogin } from "@/lib/auth-store";
import { SUPPORTED_LOCALES } from "@/lib/locale";
import { notificationKeys } from "@/lib/queries/settings-notifications";
import { json, memberSession, renderApp, type RouteTable } from "@/test-support/render";
import type { TelegramBot, TelegramBotProblem } from "@/types/telegram";

const READ_BOT = "GET /api/v1/telegram/bot";
const SAVE_BOT = "PUT /api/v1/telegram/bot";
const REMOVE_BOT = "DELETE /api/v1/telegram/bot";
const READ_ME = "GET /api/v1/telegram/me";
const REMOVE_ME = "DELETE /api/v1/telegram/me";
const TOKEN = "123456:made-up-token-for-a-test";
const LINKED_AT = "2026-01-15T10:00:00Z";

function aBot(problem: TelegramBotProblem | null = null): TelegramBot {
  return { username: "workshop_bot", locale: "en", problem, updated_at: LINKED_AT };
}

const me = (bot: string | null, linkedAt: string | null = null) =>
  json({ bot_username: bot, linked_at: linkedAt });
const NO_BOT: RouteTable = { [READ_BOT]: json({ bot: null }), [READ_ME]: me(null) };
const WITH_BOT: RouteTable = {
  [READ_BOT]: json({ bot: aBot() }),
  [READ_ME]: me("workshop_bot"),
};
const LINKED: RouteTable = { ...WITH_BOT, [READ_ME]: me("workshop_bot", LINKED_AT) };

function renderCard(routes: RouteTable, locale: import("@/lib/locale").Locale = "en") {
  return renderApp(<TelegramCard canEdit />, { routes, locale });
}

function renderForMember(routes: RouteTable) {
  return renderApp(<TelegramCard canEdit={false} />, { routes, auth: memberSession() });
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("TelegramCard", () => {
  describe("without a bot", () => {
    it("tells an administrator how to get a token", async () => {
      renderCard(NO_BOT);

      expect(await screen.findByLabelText("Bot token")).toHaveAccessibleDescription(
        "In Telegram, open @BotFather, send /newbot and paste the token here.",
      );
      expect(screen.getByRole("link", { name: "Open @BotFather" })).toHaveAttribute(
        "href",
        "https://t.me/BotFather",
      );
    });

    it("hides the token while it is typed", async () => {
      renderCard(NO_BOT);

      expect(await screen.findByLabelText("Bot token")).toHaveAttribute("type", "password");
    });

    it("offers no chat to connect", async () => {
      renderCard(NO_BOT);

      await screen.findByLabelText("Bot token");
      expect(screen.queryByRole("button", { name: /Connect/ })).toBeNull();
    });

    it("refuses an empty token before asking the server", async () => {
      const app = renderCard(NO_BOT);

      await userEvent.click(await screen.findByRole("button", { name: "Save" }));

      expect(screen.getByRole("alert")).toHaveTextContent("Bot token is required.");
      expect(app.requestsWithMethod("PUT")).toEqual([]);
    });

    it("saves the token with the interface's language", async () => {
      const app = renderCard({ ...NO_BOT, [SAVE_BOT]: json({ bot: aBot() }) }, "de");
      await userEvent.type(await screen.findByLabelText("Bot-Token"), ` ${TOKEN} `);

      await userEvent.click(screen.getByRole("button", { name: "Speichern" }));

      await waitFor(() => expect(app.requestsWithMethod("PUT")).toHaveLength(1));
      expect(JSON.parse(app.requestsWithMethod("PUT")[0]!.body)).toEqual({
        token: TOKEN,
        locale: "de",
      });
    });

    it("shows the bot once it is saved", async () => {
      const app = renderCard(NO_BOT);
      await userEvent.type(await screen.findByLabelText("Bot token"), TOKEN);
      app.route({ ...WITH_BOT, [SAVE_BOT]: json({ bot: aBot() }) });

      await userEvent.click(screen.getByRole("button", { name: "Save" }));

      expect(await screen.findByText("@workshop_bot")).toBeVisible();
      expect(screen.getByRole("button", { name: "Connect my Telegram" })).toBeVisible();
      expect(screen.queryByLabelText("Bot token")).toBeNull();
    });

    it("keeps the token out of every cache", async () => {
      const app = renderCard({ ...NO_BOT, [SAVE_BOT]: json({ bot: aBot() }) });
      await userEvent.type(await screen.findByLabelText("Bot token"), TOKEN);

      await userEvent.click(screen.getByRole("button", { name: "Save" }));

      await waitFor(() => expect(app.requestsWithMethod("PUT")).toHaveLength(1));
      const cached = app.client.getQueryCache().getAll();
      expect(JSON.stringify(cached.map((query) => query.state.data))).not.toContain(TOKEN);
      expect(app.client.getMutationCache().getAll()).toEqual([]);
    });

    it.each([
      {
        code: "telegram_token_refused",
        status: 422,
        says: "Telegram does not know this token. Copy it again from @BotFather.",
      },
      {
        code: "telegram_bot_in_use",
        status: 409,
        says: "Another program already uses this bot. Create a new one for PrintStash.",
      },
      {
        code: "telegram_unreachable",
        status: 502,
        says: "PrintStash could not reach Telegram. Check the server's internet connection and try again.",
      },
    ])("explains $code beside the token it keeps", async ({ code, status, says }) => {
      renderCard({ ...NO_BOT, [SAVE_BOT]: json({ detail: code }, status) });
      const field = await screen.findByLabelText("Bot token");
      await userEvent.type(field, TOKEN);

      await userEvent.click(screen.getByRole("button", { name: "Save" }));

      expect(await screen.findByRole("alert")).toHaveTextContent(says);
      expect(field).toHaveValue(TOKEN);
      expect(field).toHaveAccessibleDescription(expect.stringContaining(says));
    });
  });

  describe("with a bot", () => {
    it("says that it works", async () => {
      renderCard(WITH_BOT);

      expect(await screen.findByText("@workshop_bot")).toBeVisible();
      expect(screen.getByText("Working")).toBeVisible();
    });

    it.each([
      {
        problem: "unauthorized" as const,
        says: "Telegram no longer accepts the token. Get a new one from @BotFather and replace it.",
      },
      {
        problem: "another_reader" as const,
        says: "Another program is using this bot. Stop it, or use a different bot here.",
      },
      {
        problem: "webhook" as const,
        says: "This bot sends its messages to another service. Disconnect it there, or use a different bot here.",
      },
      {
        problem: "unreachable" as const,
        says: "PrintStash cannot reach Telegram. Check the server's internet connection.",
      },
    ])("says what to do about $problem", async ({ problem, says }) => {
      renderCard({ ...WITH_BOT, [READ_BOT]: json({ bot: aBot(problem) }) });

      expect(await screen.findByText("Not working")).toBeVisible();
      expect(screen.getByText(says)).toBeVisible();
    });

    it("notices a problem that starts while the page is open", async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      try {
        const app = renderCard(WITH_BOT);
        await screen.findByText("Working");
        app.route({ [READ_BOT]: json({ bot: aBot("another_reader") }) });

        await act(() => vi.advanceTimersByTimeAsync(15_000));

        expect(await screen.findByText("Not working")).toBeVisible();
      } finally {
        vi.useRealTimers();
      }
    });

    it("replaces the token in a dialog", async () => {
      const app = renderCard({ ...WITH_BOT, [SAVE_BOT]: json({ bot: aBot() }) });
      await userEvent.click(await screen.findByRole("button", { name: "Replace token" }));
      const dialog = screen.getByRole("dialog", { name: "Replace the bot token" });
      expect(dialog).toHaveTextContent(
        "With the token of a different bot, everyone has to connect again.",
      );

      await userEvent.type(within(dialog).getByLabelText("Bot token"), TOKEN);
      await userEvent.click(within(dialog).getByRole("button", { name: "Save" }));

      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
      expect(JSON.parse(app.requestsWithMethod("PUT")[0]!.body)).toMatchObject({ token: TOKEN });
    });

    it("keeps the dialog open when the new token is refused", async () => {
      renderCard({ ...WITH_BOT, [SAVE_BOT]: json({ detail: "telegram_token_refused" }, 422) });
      await userEvent.click(await screen.findByRole("button", { name: "Replace token" }));
      const dialog = screen.getByRole("dialog");

      await userEvent.type(within(dialog).getByLabelText("Bot token"), TOKEN);
      await userEvent.click(within(dialog).getByRole("button", { name: "Save" }));

      expect(await within(dialog).findByRole("alert")).toHaveTextContent(
        "Telegram does not know this token.",
      );
    });

    it("warns before it removes the bot", async () => {
      const app = renderCard(WITH_BOT);

      await userEvent.click(await screen.findByRole("button", { name: "Remove bot" }));

      expect(screen.getByRole("dialog", { name: "Remove @workshop_bot?" })).toHaveTextContent(
        "People and groups stop getting messages",
      );
      expect(app.requestsWithMethod("DELETE")).toEqual([]);
    });

    it("asks for a token again after the bot is removed", async () => {
      const app = renderCard({ ...WITH_BOT, [REMOVE_BOT]: json(null, 204) });
      app.client.setQueryData(notificationKeys.settings, { channels: [] });
      await userEvent.click(await screen.findByRole("button", { name: "Remove bot" }));
      app.route(NO_BOT);

      await userEvent.click(
        within(screen.getByRole("dialog")).getByRole("button", { name: "Remove bot" }),
      );

      expect(await screen.findByLabelText("Bot token")).toBeVisible();
      expect(app.client.getQueryState(notificationKeys.settings)?.isInvalidated).toBe(true);
    });

    it("says why the bot could not be removed", async () => {
      renderCard({ ...WITH_BOT, [REMOVE_BOT]: json({ detail: "admin_required" }, 403) });
      await userEvent.click(await screen.findByRole("button", { name: "Remove bot" }));
      const dialog = screen.getByRole("dialog");

      await userEvent.click(within(dialog).getByRole("button", { name: "Remove bot" }));

      expect(await within(dialog).findByRole("alert")).toBeVisible();
    });

    it.each([
      { button: "Connect my Telegram", kind: "person" },
      { button: "Connect a group", kind: "group" },
    ])("starts a $kind link from $button", async ({ button, kind }) => {
      const app = renderCard({
        ...WITH_BOT,
        "POST /api/v1/telegram/pairings": json(
          { id: 5, url: "https://t.me/workshop_bot?start=x", expires_at: "2999-01-01T00:00:00Z" },
          201,
        ),
        "GET /api/v1/telegram/pairings/5": json({ state: "waiting" }),
      });

      await userEvent.click(await screen.findByRole("button", { name: button }));

      expect(await screen.findByRole("dialog", { name: button })).toBeVisible();
      await screen.findByRole("img", { name: "QR code that opens Telegram" });
      expect(JSON.parse(app.requestsWithMethod("POST")[0]!.body)).toMatchObject({ kind });
    });

    it("closes its dialog when the session ends", async () => {
      renderCard(WITH_BOT);
      await userEvent.click(await screen.findByRole("button", { name: "Remove bot" }));

      act(() => clearLogin());

      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    });
  });

  describe("the reader's own chat", () => {
    it("says since when it is connected", async () => {
      renderCard(LINKED);

      expect(await screen.findByText("Connected")).toBeVisible();
      expect(
        screen.getByText("Since Jan 15, 2026. Messages come from @workshop_bot."),
      ).toBeVisible();
      expect(screen.queryByRole("button", { name: "Connect my Telegram" })).toBeNull();
    });

    it("disconnects after a confirmation", async () => {
      const app = renderCard({ ...LINKED, [REMOVE_ME]: json(null, 204) });
      app.client.setQueryData(notificationKeys.settings, { channels: [] });
      await userEvent.click(await screen.findByRole("button", { name: "Disconnect" }));
      app.route({ [READ_ME]: me("workshop_bot") });

      await userEvent.click(
        within(screen.getByRole("dialog")).getByRole("button", { name: "Disconnect" }),
      );

      expect(await screen.findByRole("button", { name: "Connect my Telegram" })).toBeVisible();
      expect(app.client.getQueryState(notificationKeys.settings)?.isInvalidated).toBe(true);
    });
  });

  describe("for a person who is not an administrator", () => {
    it("says who can set Telegram up", async () => {
      renderForMember(NO_BOT);

      expect(
        await screen.findByText(
          "Telegram is not set up yet. An administrator has to add a bot first.",
        ),
      ).toBeVisible();
      expect(screen.queryByRole("textbox")).toBeNull();
      expect(screen.queryByRole("button")).toBeNull();
    });

    it("offers only their own chat", async () => {
      const app = renderForMember(WITH_BOT);

      expect(await screen.findByRole("button", { name: "Connect my Telegram" })).toBeVisible();
      expect(screen.getAllByRole("button")).toHaveLength(1);
      expect(app.requests().map(({ url }) => url)).not.toContainEqual(
        expect.stringContaining("/telegram/bot"),
      );
    });

    it("lets them disconnect", async () => {
      renderForMember(LINKED);

      expect(await screen.findByRole("button", { name: "Disconnect" })).toBeVisible();
    });
  });

  describe("when the settings cannot be read", () => {
    it("offers another try", async () => {
      const app = renderCard({ ...WITH_BOT, [READ_BOT]: json({ detail: "unavailable" }, 503) });
      expect(await screen.findByRole("alert")).toHaveTextContent(
        "Telegram settings could not be loaded.",
      );
      app.route(WITH_BOT);

      await userEvent.click(screen.getByRole("button", { name: "Retry" }));

      expect(await screen.findByText("@workshop_bot")).toBeVisible();
    });
  });

  it.each(SUPPORTED_LOCALES)("names the bot in %s", async (locale) => {
    renderCard(WITH_BOT, locale);

    expect(await screen.findByText(/^[^{}]*@workshop_bot[^{}]+$/)).toBeVisible();
  });
});
