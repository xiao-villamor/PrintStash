/**
 * Linking a chat: a one-time link shown as a QR code and as a button, followed until
 * somebody uses it. The link gives access to an account's printers, so it stays out of
 * every cache, and the question to the server ends with the dialog.
 */
import { act, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { StrictMode, useState } from "react";
import { encode } from "uqr";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { TelegramPairingDialog } from "@/components/settings/telegram/pairing-dialog";
import { useTelegramText } from "@/components/settings/telegram/text";
import { notificationKeys } from "@/lib/queries/settings-notifications";
import { json, renderApp, type RouteTable } from "@/test-support/render";
import type { TelegramChatKind, TelegramPairingState } from "@/types/telegram";

const NOW = new Date("2026-08-24T01:00:00Z");
const LINK = "https://t.me/workshop_bot?start=one-time-code";
const PAIRING = { id: 5, url: LINK, expires_at: "2026-08-24T01:10:00Z" };
const CREATE = "POST /api/v1/telegram/pairings";
const STATE = "GET /api/v1/telegram/pairings/5";

let state: TelegramPairingState;

function Host({ kind }: { kind: TelegramChatKind }) {
  const text = useTelegramText();
  const [open, setOpen] = useState(true);
  return text && open ? (
    <TelegramPairingDialog kind={kind} text={text} onClose={() => setOpen(false)} />
  ) : null;
}

function renderDialog(
  kind: TelegramChatKind = "person",
  routes: RouteTable = {},
  locale: import("@/lib/locale").Locale = "en",
) {
  const app = renderApp(<Host kind={kind} />, {
    locale,
    routes: {
      [CREATE]: json(PAIRING, 201),
      [STATE]: () => json({ state }),
      ...routes,
    },
  });
  const polls = () => app.requests().filter(({ url }) => url.endsWith("/pairings/5")).length;
  return { ...app, polls };
}

const later = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));
const pointer = () => userEvent.setup({ advanceTimers: vi.advanceTimersByTimeAsync });

beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true, now: NOW });
  state = "waiting";
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("TelegramPairingDialog", () => {
  describe("waiting", () => {
    it("draws the link as a QR code", async () => {
      renderDialog();

      const code = await screen.findByRole("img", { name: "QR code that opens Telegram" });

      const { size, data } = encode(LINK, { ecc: "M", border: 4 });
      expect(code).toHaveAttribute("viewBox", `0 0 ${size} ${size}`);
      expect(code.querySelector("path")?.getAttribute("d")?.match(/M/g)).toHaveLength(
        data.flat().filter(Boolean).length,
      );
    });

    it("offers the same link to open here", async () => {
      renderDialog();

      expect(await screen.findByRole("link", { name: "Open Telegram" })).toHaveAttribute(
        "href",
        LINK,
      );
    });

    it("shows how long the code lasts", async () => {
      renderDialog();

      expect(await screen.findByRole("timer")).toHaveTextContent("10:00");
      expect(screen.getByText("Waiting for Telegram")).toBeVisible();
    });

    it.each(["person", "group"] as const)(
      "asks for a %s link in the interface's language",
      async (kind) => {
        const app = renderDialog(kind, {}, "es");
        await screen.findByRole("timer");

        const [request] = app.requestsWithMethod("POST");
        expect(JSON.parse(request!.body)).toEqual({ kind, locale: "es" });
      },
    );

    it("asks for one link when React mounts it twice", async () => {
      const app = renderApp(
        <StrictMode>
          <Host kind="person" />
        </StrictMode>,
        { routes: { [CREATE]: json(PAIRING, 201), [STATE]: () => json({ state }) } },
      );

      expect(await screen.findByRole("timer")).toBeVisible();
      expect(app.requestsWithMethod("POST")).toHaveLength(1);
    });

    it("keeps the link out of every cache", async () => {
      const { client } = renderDialog();
      await screen.findByRole("timer");

      const cached = client.getQueryCache().getAll();
      expect(JSON.stringify(cached.map((query) => query.state.data))).not.toContain(LINK);
      expect(client.getMutationCache().getAll()).toEqual([]);
    });

    it("asks again every two seconds", async () => {
      const { polls } = renderDialog();
      await waitFor(() => expect(polls()).toBe(1));

      await later(6000);

      expect(polls()).toBe(4);
    });

    it("stops asking when it closes", async () => {
      const { polls } = renderDialog();
      await screen.findByRole("timer");
      await pointer().click(screen.getAllByRole("button", { name: "Close" })[0]!);
      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
      const before = polls();

      await later(10_000);

      expect(polls()).toBe(before);
    });

    it("keeps the code while the server does not answer", async () => {
      renderDialog("person", { [STATE]: json({ detail: "unavailable" }, 503) });

      expect(await screen.findByRole("alert")).toBeVisible();
      expect(screen.getByRole("link", { name: "Open Telegram" })).toBeVisible();
    });
  });

  describe("linked", () => {
    it.each([
      { kind: "person" as const, says: "Your Telegram is connected." },
      {
        kind: "group" as const,
        says: "The group is connected. Manage its channel in Notifications.",
      },
    ])("says that the $kind is connected", async ({ kind, says }) => {
      renderDialog(kind);
      await screen.findByRole("timer");
      state = "linked";

      await later(2000);

      expect(await screen.findByText(says)).toBeVisible();
      expect(screen.queryByRole("img")).toBeNull();
      expect(screen.queryByText(/Scan the code/)).toBeNull();
      expect(screen.getByRole("button", { name: "Done" })).toBeVisible();
    });

    it("rereads the notification settings", async () => {
      const { client } = renderDialog();
      await screen.findByRole("timer");
      client.setQueryData(notificationKeys.settings, { channels: [] });
      state = "linked";

      await later(2000);

      await waitFor(() =>
        expect(client.getQueryState(notificationKeys.settings)?.isInvalidated).toBe(true),
      );
    });

    it("stops asking", async () => {
      const { polls } = renderDialog();
      await screen.findByRole("timer");
      state = "linked";
      await later(2000);
      await screen.findByText("Your Telegram is connected.");
      const before = polls();

      await later(10_000);

      expect(polls()).toBe(before);
    });
  });

  describe("expired", () => {
    it("replaces the code with a way to get another", async () => {
      state = "expired";
      const app = renderDialog();
      expect(await screen.findByText("This code expired.")).toBeVisible();
      expect(screen.queryByRole("link", { name: "Open Telegram" })).toBeNull();
      const next = "https://t.me/workshop_bot?start=second-code";
      app.route({
        [CREATE]: json({ id: 6, url: next, expires_at: "2026-08-24T01:30:00Z" }, 201),
        "GET /api/v1/telegram/pairings/6": json({ state: "waiting" }),
      });

      await pointer().click(screen.getByRole("button", { name: "New code" }));

      expect(await screen.findByRole("link", { name: "Open Telegram" })).toHaveAttribute(
        "href",
        next,
      );
    });
  });

  describe("when no code can be created", () => {
    it("says why", async () => {
      renderDialog("person", { [CREATE]: json({ detail: "telegram_bot_not_configured" }, 409) });

      expect(await screen.findByRole("alert")).toHaveTextContent(
        "The Telegram bot was removed. An administrator has to add one again.",
      );
    });

    it("tries again on request", async () => {
      const app = renderDialog("person", { [CREATE]: json({ detail: "unavailable" }, 503) });
      await screen.findByRole("alert");
      app.route({ [CREATE]: json(PAIRING, 201) });

      await pointer().click(screen.getByRole("button", { name: "Retry" }));

      expect(await screen.findByRole("timer")).toBeVisible();
    });
  });
});
