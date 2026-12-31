/*
 * Telling somebody a print finished — or that a printer went quiet.
 *
 * A channel is a credential the operator hands over once: a webhook URL, a bot
 * token, an ntfy access token. The panel reads those back masked, and that
 * creates the one bug this file exists to prevent — an edit that saves the mask
 * as the value, silently replacing a working webhook with the literal string
 * "********". Leaving a secret field untouched has to mean "keep what is
 * stored", so the mask never travels back.
 *
 * Scope is the other half. A channel is either "all printers" or an explicit
 * list, and those are different states, not the same state with a shortcut:
 * dropping the distinction turns "alert me about the resin printer" into "alert
 * me about everything", which is how people turn notifications off entirely.
 *
 * A repeatedly failing channel disables itself, and the panel must say *that*
 * rather than "disabled" — the operator who turned it off knows; the operator
 * whose webhook host went away does not, and would otherwise be waiting on
 * alerts that stopped days ago.
 *
 * The test button reports the real outcome. Reporting "sent" for a delivery the
 * server could not make is worse than not offering the button.
 */

import "@testing-library/jest-dom/vitest";
import { act, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { NotificationsPanel, type NotificationsPanelDeps } from "@/components/notifications-panel";
import { ApiError } from "@/lib/errors";
import { clearLogin } from "@/lib/auth-store";
import { notificationKeys } from "@/lib/queries/settings-notifications";
import { aPrinter } from "@/test-support/factories";
import { renderApp } from "@/test-support/render";
import type {
  NotificationChannel,
  NotificationChannelCreate,
  NotificationChannelUpdate,
  NotificationDelivery,
  NotificationsSettings,
  NotificationTestResult,
  NotificationTarget,
  PrinterRead,
} from "@/types";
import type { TelegramChatKind } from "@/types/telegram";

const EDIT_BASE = { edit_epoch: "a".repeat(32), edit_version: 1 };

const FROZEN_NOW = "2026-01-01T00:00:00Z";

type ConfiguredChannel = Extract<NotificationChannel, { telegram_chat: null }>;

function aChannel(over: Partial<ConfiguredChannel> = {}): ConfiguredChannel {
  return {
    ...EDIT_BASE,
    id: 3,
    name: "Workshop webhook",
    target: "webhook",
    telegram_chat: null,
    enabled: true,
    // As the server returns it: the URL is a secret, so it comes back masked.
    config: { url: "********" },
    config_flags: { has_url: true },
    events: ["print_completed", "print_failed"],
    printer_ids: null,
    include_photo: false,
    last_status: "sent",
    last_failure: null,
    last_failure_http_status: null,
    last_delivered_at: FROZEN_NOW,
    consecutive_failures: 0,
    ...over,
  };
}

function aBotChat(chat: TelegramChatKind, name: string): NotificationChannel {
  return {
    ...aChannel({ id: chat === "person" ? 7 : 8, name }),
    target: "telegram",
    telegram_chat: chat,
    config: {},
    config_flags: {},
  };
}

function aDelivery(over: Partial<NotificationDelivery> = {}): NotificationDelivery {
  return {
    id: 90,
    channel_id: 3,
    event_type: "print_completed",
    printer_id: 4,
    status: "sent",
    attempts: 1,
    last_failure: null,
    last_failure_http_status: null,
    created_at: FROZEN_NOW,
    delivered_at: FROZEN_NOW,
    ...over,
  };
}

/**
 * The panel declares every outbound call as a port, toast included, so a test
 * drives it with fakes rather than replacing the modules underneath.
 */
function stubDeps(over: Partial<NotificationsPanelDeps> = {}): NotificationsPanelDeps {
  return {
    getNotificationsSettings: vi
      .fn<() => Promise<NotificationsSettings>>()
      .mockResolvedValue({ ...EDIT_BASE, enabled: true, channels: [aChannel()] }),
    setNotificationsEnabled: vi
      .fn<(enabled: boolean) => Promise<NotificationsSettings>>()
      .mockResolvedValue({ ...EDIT_BASE, enabled: false, channels: [] }),
    createNotificationChannel: vi
      .fn<(body: NotificationChannelCreate) => Promise<NotificationChannel>>()
      .mockResolvedValue(aChannel()),
    updateNotificationChannel: vi
      .fn<(id: number, body: NotificationChannelUpdate) => Promise<NotificationChannel>>()
      .mockResolvedValue(aChannel()),
    deleteNotificationChannel: vi.fn<(id: number) => Promise<void>>().mockResolvedValue(undefined),
    testNotificationChannel: vi
      .fn<(id: number) => Promise<NotificationTestResult>>()
      .mockResolvedValue({ ok: true, failure: null, http_status: null }),
    listNotificationDeliveries: vi
      .fn<(limit?: number) => Promise<NotificationDelivery[]>>()
      .mockResolvedValue([aDelivery()]),
    listPrinters: vi
      .fn<() => Promise<PrinterRead[]>>()
      .mockResolvedValue([aPrinter({ id: 4, name: "Voron" })]),
    toast: {
      // `toast.error` takes whatever was thrown, so its parameter is genuinely
      // untyped at the call site.
      // oxlint-disable-next-line anti-slop/no-unknown-in-signatures
      error: vi.fn<(cause: unknown) => void>(),
      success: vi.fn<(message: string) => void>(),
      warning: vi.fn<(message: string, description?: string) => void>(),
    },
    ...over,
  };
}

function renderPanel(
  over: Partial<NotificationsPanelDeps> = {},
  canEdit = true,
  locale: import("@/lib/locale").Locale = "en",
) {
  const deps = stubDeps(over);
  const result = renderApp(<NotificationsPanel canEdit={canEdit} deps={deps} />, { locale });
  return { ...result, deps };
}

/** Open the create-a-channel form. */
async function openDraft(user: ReturnType<typeof userEvent.setup>) {
  await user.click(await screen.findByRole("button", { name: /Add channel/ }));
}

async function openConflictingDraft(over: Partial<NotificationsPanelDeps> = {}) {
  const result = renderPanel({
    updateNotificationChannel: vi
      .fn<NotificationsPanelDeps["updateNotificationChannel"]>()
      .mockRejectedValueOnce(new ApiError(412, "edit_conflict", "edit_conflict"))
      .mockResolvedValue(
        aChannel({ name: "Local draft", edit_version: 3, events: ["printer_offline"] }),
      ),
    ...over,
  });
  await userEvent.click(await screen.findByTitle("Edit channel"));
  const input = screen.getByPlaceholderText(/Living-room/);
  await userEvent.clear(input);
  await userEvent.type(input, "Local draft");
  await userEvent.click(screen.getByRole("button", { name: "Save changes" }));
  await screen.findByRole("button", { name: "Review current values" });
  return result;
}

beforeEach(() => {
  window.localStorage.clear();
});

afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
});

const targetLabels = {
  webhook: ["Webhook URL", "Signing secret (optional)"],
  discord: ["Discord webhook URL"],
  telegram: ["Bot token", "Chat ID"],
  ntfy: ["Server URL", "Topic", "Access token (optional)"],
  bark: ["Device key", "Server URL (optional)"],
  wecom: ["Robot webhook URL"],
  feishu: ["Robot webhook URL", "Signing secret (optional)"],
  dingtalk: ["Robot webhook URL", "Signing secret (optional)"],
} satisfies Record<NotificationTarget, string[]>;

const targetLabelCases = Object.entries(targetLabels).flatMap(([target, labels]) =>
  labels.map((label) => ({ target, label })),
);

describe("NotificationsPanel", () => {
  describe("field labels", () => {
    it.each(["Channel name", "Type"])("focuses %s from its visible label", async (label) => {
      const user = userEvent.setup();
      renderPanel();
      await openDraft(user);

      const control = screen.getByLabelText(label, { exact: true });
      await user.click(screen.getByText(label, { selector: "label, label > span", exact: true }));

      expect(control).toHaveFocus();
      expect(control).toHaveAccessibleName(label);
    });

    it.each(targetLabelCases)(
      "focuses $target field $label from its visible label",
      async ({ target, label }) => {
        const user = userEvent.setup();
        renderPanel();
        await openDraft(user);
        await user.selectOptions(screen.getByRole("combobox", { name: "Type" }), target);

        const control = screen.getByLabelText(label, { exact: true });
        await user.click(screen.getByText(label, { selector: "label, label > span", exact: true }));

        expect(control).toHaveFocus();
        expect(control).toHaveAccessibleName(label);
      },
    );

    it.each(["Events", "Printers"])("names the %s option group", async (name) => {
      const user = userEvent.setup();
      renderPanel();
      await openDraft(user);

      expect(screen.getByRole("group", { name })).toBeVisible();
    });
  });

  describe("group robots", () => {
    async function choose(target: NotificationTarget, locale?: import("@/lib/locale").Locale) {
      const user = userEvent.setup();
      const result = renderPanel({}, true, locale);
      await openDraft(user);
      await user.selectOptions(screen.getByRole("combobox", { name: "Type" }), target);
      return { user, ...result };
    }

    it("creates a signed DingTalk channel", async () => {
      const { user, deps } = await choose("dingtalk");
      await user.type(screen.getByLabelText("Channel name"), "Workshop group");
      await user.type(screen.getByLabelText("Robot webhook URL"), "https://robot.test/send");
      await user.type(screen.getByLabelText("Signing secret (optional)"), "SEC-fake");

      await user.click(screen.getByRole("button", { name: "Create channel" }));

      await waitFor(() =>
        expect(deps.createNotificationChannel).toHaveBeenCalledWith(
          expect.objectContaining({
            target: "dingtalk",
            config: { url: "https://robot.test/send", secret: "SEC-fake" },
          }),
          expect.anything(),
        ),
      );
    });

    it("names the keyword a robot can filter by", async () => {
      await choose("feishu");

      expect(screen.getByText(/use PrintStash as the keyword/)).toBeVisible();
    });

    it("asks for the Bark device key before saving", async () => {
      const { user, deps } = await choose("bark");
      await user.type(screen.getByLabelText("Channel name"), "Phone");

      await user.click(screen.getByRole("button", { name: "Create channel" }));

      expect(screen.getByLabelText("Device key")).toBeInvalid();
      expect(deps.createNotificationChannel).not.toHaveBeenCalled();
    });

    it.each([
      ["bark", "Bark"],
      ["feishu", "Feishu"],
      ["dingtalk", "DingTalk"],
    ] as const)("explains that %s receives no photo", async (target, name) => {
      await choose(target);

      expect(
        screen.getByText(
          `PrintStash can't send photos to ${name}, so this channel sends only text.`,
        ),
      ).toBeVisible();
      expect(screen.queryByRole("switch", { name: "Include photo" })).not.toBeInTheDocument();
    });

    it("says that WeCom shows the photo after the text", async () => {
      await choose("wecom");

      expect(screen.getByRole("switch", { name: "Include photo" })).toHaveAccessibleDescription(
        "WeCom shows the photo as a second message.",
      );
    });

    it("says in the reader's language that a message was delivered", async () => {
      renderPanel({}, true, "zh-CN");

      expect(await screen.findAllByText("已送达")).not.toHaveLength(0);
    });

    it("names the channel type in the reader's language", async () => {
      renderPanel(
        {
          getNotificationsSettings: vi
            .fn<NotificationsPanelDeps["getNotificationsSettings"]>()
            .mockResolvedValue({
              ...EDIT_BASE,
              enabled: true,
              channels: [aChannel({ name: "工作室", target: "wecom" })],
            }),
        },
        true,
        "zh-CN",
      );

      expect(await screen.findByText("企业微信")).toBeVisible();
    });
  });

  it("retries unavailable notification settings", async () => {
    const read = vi
      .fn<NotificationsPanelDeps["getNotificationsSettings"]>()
      .mockRejectedValueOnce(new Error("unavailable"))
      .mockResolvedValue({ ...EDIT_BASE, enabled: true, channels: [aChannel()] });
    renderPanel({ getNotificationsSettings: read });
    expect(await screen.findByRole("alert")).toBeVisible();
    expect(screen.queryByText(/No notification channels yet/)).not.toBeInTheDocument();
    expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Retry notification settings" }));
    expect(await screen.findByText("Workshop webhook")).toBeVisible();
  });

  it("blocks draft replacement during a notification save", async () => {
    const pending = Promise.withResolvers<NotificationChannel>();
    const write = vi
      .fn<NotificationsPanelDeps["updateNotificationChannel"]>()
      .mockReturnValue(pending.promise);
    renderPanel({ updateNotificationChannel: write });
    await userEvent.click(await screen.findByTitle("Edit channel"));
    await userEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(write).toHaveBeenCalledTimes(1));
    expect(screen.getByPlaceholderText(/Living-room/)).toBeDisabled();
    expect(screen.getByTitle("Edit channel")).toBeDisabled();
    await act(async () => {
      pending.resolve(aChannel());
      await pending.promise;
    });
  });

  it("reads a delivery time without an offset as UTC", async () => {
    vi.stubEnv("TZ", "America/Los_Angeles");
    renderPanel({
      listNotificationDeliveries: vi
        .fn<NotificationsPanelDeps["listNotificationDeliveries"]>()
        .mockResolvedValue([aDelivery({ created_at: "2026-12-24T03:38:55.123456" })]),
    });

    expect(await screen.findByText("Dec 23, 2026, 7:38 PM")).toBeVisible();
  });

  it("reports unavailable delivery history separately", async () => {
    const read = vi
      .fn<NotificationsPanelDeps["listNotificationDeliveries"]>()
      .mockRejectedValueOnce(new Error("unavailable"))
      .mockResolvedValue([aDelivery({ attempts: 4 })]);
    renderPanel({ listNotificationDeliveries: read });

    expect(
      await screen.findByText("Notification delivery history could not be loaded."),
    ).toBeVisible();
    expect(screen.getByText("Workshop webhook")).toBeVisible();
    await userEvent.click(screen.getByRole("button", { name: "Retry delivery history" }));

    expect(await screen.findByText("×4")).toBeVisible();
  });

  it("refuses fabricated empty printer choices", async () => {
    const read = vi
      .fn<NotificationsPanelDeps["listPrinters"]>()
      .mockRejectedValueOnce(new Error("unavailable"))
      .mockResolvedValue([aPrinter({ id: 4, name: "Voron" })]);
    renderPanel({ listPrinters: read });
    await openDraft(userEvent.setup());
    await userEvent.type(screen.getByPlaceholderText(/Living-room/), "Scoped draft");
    await userEvent.click(screen.getByRole("checkbox", { name: "All printers" }));

    expect(await screen.findByText("Printer choices could not be loaded.")).toBeVisible();
    expect(screen.queryByText("No printers configured.")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Create channel" })).toBeDisabled();
    await userEvent.click(screen.getByRole("button", { name: "Retry printer choices" }));

    expect(await screen.findByRole("checkbox", { name: "Voron" })).toBeEnabled();
    expect(screen.getByPlaceholderText(/Living-room/)).toHaveValue("Scoped draft");
  });

  it("retires notification work with the session", async () => {
    const pending = Promise.withResolvers<NotificationChannel>();
    const write = vi
      .fn<NotificationsPanelDeps["updateNotificationChannel"]>()
      .mockReturnValue(pending.promise);
    const { client, deps } = renderPanel({ updateNotificationChannel: write });
    await userEvent.click(await screen.findByTitle("Edit channel"));
    await userEvent.type(
      screen.getAllByPlaceholderText("•••••••• (unchanged)")[0]!,
      "https://fake-secret.test/hook",
    );
    await userEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(write).toHaveBeenCalledTimes(1));

    act(() => clearLogin());
    await act(async () => {
      pending.resolve(aChannel({ name: "Old session receipt" }));
      await pending.promise;
    });

    expect(write.mock.calls[0]?.[2]?.signal?.aborted).toBe(true);
    expect(screen.queryByDisplayValue("https://fake-secret.test/hook")).not.toBeInTheDocument();
    expect(JSON.stringify(client.getQueryData(notificationKeys.settings) ?? null)).not.toContain(
      "Old session receipt",
    );
    expect(deps.toast.success).not.toHaveBeenCalled();
    expect(deps.toast.error).not.toHaveBeenCalled();
  });

  it("cancels notification reads after disposal", async () => {
    const pending = Promise.withResolvers<NotificationsSettings>();
    const read = vi
      .fn<NotificationsPanelDeps["getNotificationsSettings"]>()
      .mockReturnValue(pending.promise);
    const { unmount, client } = renderPanel({ getNotificationsSettings: read });
    await waitFor(() => expect(read).toHaveBeenCalledTimes(1));

    unmount();
    await act(async () => {
      pending.resolve({ ...EDIT_BASE, enabled: true, channels: [aChannel()] });
      await pending.promise;
    });

    expect(read.mock.calls[0]?.[0]?.signal?.aborted).toBe(true);
    expect(client.getQueryData(notificationKeys.settings)).toBeUndefined();
  });

  it("keeps raw credentials outside shared caches", async () => {
    const pending = Promise.withResolvers<NotificationChannel>();
    const write = vi
      .fn<NotificationsPanelDeps["updateNotificationChannel"]>()
      .mockReturnValue(pending.promise);
    const { client } = renderPanel({ updateNotificationChannel: write });
    await userEvent.click(await screen.findByTitle("Edit channel"));
    await userEvent.type(
      screen.getAllByPlaceholderText("•••••••• (unchanged)")[0]!,
      "https://fake-secret.test/hook",
    );
    await userEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(write).toHaveBeenCalledTimes(1));

    expect(client.getMutationCache().getAll()).toEqual([]);
    expect(JSON.stringify(client.getQueryData(notificationKeys.settings))).not.toContain(
      "https://fake-secret.test/hook",
    );
    await act(async () => {
      pending.resolve(aChannel());
      await pending.promise;
    });

    expect(
      client.getQueryData<NotificationsSettings>(notificationKeys.settings)?.channels[0]?.config
        .url,
    ).toBe("********");
  });

  it("uses the confirmed master switch", async () => {
    renderPanel({
      setNotificationsEnabled: vi
        .fn<NotificationsPanelDeps["setNotificationsEnabled"]>()
        .mockResolvedValue({ ...EDIT_BASE, enabled: true }),
    });
    const toggle = await screen.findByRole("switch", { name: "Notifications" });

    await userEvent.click(toggle);

    await waitFor(() => expect(toggle).toBeEnabled());
    expect(toggle).toBeChecked();
  });

  it("avoids private reads for a nonadministrator", () => {
    const { deps } = renderPanel({}, false);

    expect(
      screen.getByText("Only an administrator can manage notification channels."),
    ).toBeVisible();
    expect(deps.getNotificationsSettings).not.toHaveBeenCalled();
    expect(deps.listNotificationDeliveries).not.toHaveBeenCalled();
    expect(deps.listPrinters).not.toHaveBeenCalled();
    expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
  });

  it("retains an editable draft after a transient settings error", async () => {
    const read = vi
      .fn<NotificationsPanelDeps["getNotificationsSettings"]>()
      .mockResolvedValueOnce({ ...EDIT_BASE, enabled: true, channels: [aChannel()] })
      .mockRejectedValueOnce(new Error("unavailable"))
      .mockResolvedValue({ ...EDIT_BASE, enabled: true, channels: [aChannel()] });
    const { client } = renderPanel({ getNotificationsSettings: read });
    await userEvent.click(await screen.findByTitle("Edit channel"));
    const input = screen.getByPlaceholderText(/Living-room/);
    await userEvent.clear(input);
    await userEvent.type(input, "Unsaved draft");

    await act(async () => {
      await client.invalidateQueries({ queryKey: notificationKeys.settings });
    });

    expect(await screen.findByRole("alert")).toBeVisible();
    expect(input).toHaveValue("Unsaved draft");
    expect(input).toBeDisabled();
    await userEvent.click(screen.getByRole("button", { name: "Retry notification settings" }));

    await waitFor(() => expect(input).toBeEnabled());
    expect(input).toHaveValue("Unsaved draft");
  });

  it("completes delivery history during a channel save", async () => {
    const pending = Promise.withResolvers<NotificationDelivery[]>();
    renderPanel({
      listNotificationDeliveries: vi
        .fn<NotificationsPanelDeps["listNotificationDeliveries"]>()
        .mockReturnValue(pending.promise),
    });
    await userEvent.click(await screen.findByTitle("Edit channel"));
    await userEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() =>
      expect(screen.queryByRole("button", { name: "Save changes" })).not.toBeInTheDocument(),
    );

    await act(async () => {
      pending.resolve([aDelivery({ attempts: 4 })]);
      await pending.promise;
    });

    expect(await screen.findByText("×4")).toBeVisible();
  });

  it("rejects a pre-save read after confirmation", async () => {
    const pending = Promise.withResolvers<NotificationsSettings>();
    const read = vi
      .fn<NotificationsPanelDeps["getNotificationsSettings"]>()
      .mockResolvedValueOnce({ ...EDIT_BASE, enabled: true, channels: [aChannel()] })
      .mockReturnValue(pending.promise);
    const { client } = renderPanel({
      getNotificationsSettings: read,
      updateNotificationChannel: vi
        .fn<NotificationsPanelDeps["updateNotificationChannel"]>()
        .mockResolvedValue(aChannel({ name: "Confirmed name" })),
    });
    await userEvent.click(await screen.findByTitle("Edit channel"));
    act(() => {
      void client.invalidateQueries({ queryKey: notificationKeys.settings });
    });
    await waitFor(() => expect(read).toHaveBeenCalledTimes(2));
    await userEvent.click(screen.getByRole("button", { name: "Save changes" }));
    expect(await screen.findByText("Confirmed name")).toBeVisible();

    await act(async () => {
      pending.resolve({ ...EDIT_BASE, enabled: true, channels: [aChannel()] });
      await pending.promise;
    });

    expect(screen.getByText("Confirmed name")).toBeVisible();
    expect(screen.queryByText("Workshop webhook")).not.toBeInTheDocument();
  });

  it("retires an unmounted notification command", async () => {
    const pending = Promise.withResolvers<NotificationChannel>();
    const write = vi
      .fn<NotificationsPanelDeps["updateNotificationChannel"]>()
      .mockReturnValue(pending.promise);
    const { unmount, client, deps } = renderPanel({ updateNotificationChannel: write });
    await userEvent.click(await screen.findByTitle("Edit channel"));
    await userEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(write).toHaveBeenCalledTimes(1));

    unmount();
    await act(async () => {
      pending.resolve(aChannel({ name: "Abandoned receipt" }));
      await pending.promise;
    });

    expect(write.mock.calls[0]?.[2]?.signal?.aborted).toBe(true);
    expect(
      client.getQueryData<NotificationsSettings>(notificationKeys.settings)?.channels[0]?.name,
    ).toBe("Workshop webhook");
    expect(deps.toast.success).not.toHaveBeenCalled();
    expect(deps.toast.error).not.toHaveBeenCalled();
  });

  it("retains a rejected notification draft", async () => {
    renderPanel({
      updateNotificationChannel: vi
        .fn<NotificationsPanelDeps["updateNotificationChannel"]>()
        .mockRejectedValue(new ApiError(400, "invalid_config", "invalid_config")),
    });
    await userEvent.click(await screen.findByTitle("Edit channel"));
    const input = screen.getByPlaceholderText(/Living-room/);
    await userEvent.clear(input);
    await userEvent.type(input, "Retained draft");

    await userEvent.click(screen.getByRole("button", { name: "Save changes" }));

    await waitFor(() => expect(screen.getByRole("button", { name: "Save changes" })).toBeEnabled());
    expect(input).toHaveValue("Retained draft");
  });

  it("publishes the confirmed master editing base", async () => {
    const receipt = { ...EDIT_BASE, edit_version: 2, enabled: false };
    const { client } = renderPanel({
      setNotificationsEnabled: vi
        .fn<NotificationsPanelDeps["setNotificationsEnabled"]>()
        .mockResolvedValue(receipt),
    });

    await userEvent.click(await screen.findByRole("switch", { name: "Notifications" }));

    await waitFor(() =>
      expect(client.getQueryData<NotificationsSettings>(notificationKeys.settings)).toMatchObject(
        receipt,
      ),
    );
  });

  it("requires review after a conflicting channel save", async () => {
    renderPanel({
      updateNotificationChannel: vi
        .fn<NotificationsPanelDeps["updateNotificationChannel"]>()
        .mockRejectedValue(new ApiError(412, "edit_conflict", "edit_conflict")),
    });
    await userEvent.click(await screen.findByTitle("Edit channel"));
    const input = screen.getByPlaceholderText(/Living-room/);
    await userEvent.clear(input);
    await userEvent.type(input, "My draft");

    await userEvent.click(screen.getByRole("button", { name: "Save changes" }));

    expect(await screen.findByRole("button", { name: "Review current values" })).toBeEnabled();
    expect(input).toHaveValue("My draft");
    expect(screen.getByRole("button", { name: "Save changes" })).toBeDisabled();
  });

  it("retains the original channel editing base after refresh", async () => {
    const { client, deps } = renderPanel();
    await userEvent.click(await screen.findByTitle("Edit channel"));
    const input = screen.getByPlaceholderText(/Living-room/);
    await userEvent.clear(input);
    await userEvent.type(input, "My draft");
    act(() =>
      client.setQueryData(notificationKeys.settings, {
        ...EDIT_BASE,
        enabled: true,
        channels: [aChannel({ name: "Other edit", edit_version: 2, events: ["printer_offline"] })],
      }),
    );

    await userEvent.click(screen.getByRole("button", { name: "Save changes" }));

    await waitFor(() =>
      expect(deps.updateNotificationChannel).toHaveBeenCalledWith(
        3,
        { name: "My draft" },
        { base: EDIT_BASE, signal: expect.any(AbortSignal) },
      ),
    );
  });

  it("refuses an empty selected-printer scope", async () => {
    renderPanel();
    await openDraft(userEvent.setup());
    await userEvent.type(screen.getByPlaceholderText(/Living-room/), "Scoped draft");

    await userEvent.click(screen.getByRole("checkbox", { name: "All printers" }));

    expect(screen.getByRole("button", { name: "Create channel" })).toBeDisabled();
    expect(screen.getByText("Select at least one printer, or choose All printers.")).toBeVisible();
  });

  it("presents legacy empty scopes as all printers", async () => {
    renderPanel({
      getNotificationsSettings: vi
        .fn<NotificationsPanelDeps["getNotificationsSettings"]>()
        .mockResolvedValue({
          ...EDIT_BASE,
          enabled: true,
          channels: [aChannel({ printer_ids: [] })],
        }),
    });

    await userEvent.click(await screen.findByTitle("Edit channel"));

    expect(screen.getByRole("checkbox", { name: "All printers" })).toBeChecked();
  });

  it("saves deliberate changes against the reviewed channel", async () => {
    const read = vi
      .fn<NotificationsPanelDeps["getNotificationsSettings"]>()
      .mockResolvedValueOnce({ ...EDIT_BASE, enabled: true, channels: [aChannel()] })
      .mockResolvedValue({
        ...EDIT_BASE,
        enabled: true,
        channels: [aChannel({ name: "Remote edit", edit_version: 2, events: ["printer_offline"] })],
      });
    const { deps } = await openConflictingDraft({ getNotificationsSettings: read });

    await userEvent.click(screen.getByRole("button", { name: "Review current values" }));
    await userEvent.click(await screen.findByRole("button", { name: "Save revised changes" }));

    expect(await screen.findByText("Local draft")).toBeVisible();
    expect(deps.updateNotificationChannel).toHaveBeenLastCalledWith(
      3,
      { name: "Local draft" },
      { base: { ...EDIT_BASE, edit_version: 2 }, signal: expect.any(AbortSignal) },
    );
    expect(screen.getByText(/Printer offline · all printers/)).toBeVisible();
  });

  it("requires review after an uncertain channel save", async () => {
    const { deps } = await openConflictingDraft({
      updateNotificationChannel: vi
        .fn<NotificationsPanelDeps["updateNotificationChannel"]>()
        .mockRejectedValue(new TypeError("Failed to fetch")),
    });

    expect(screen.getByPlaceholderText(/Living-room/)).toHaveValue("Local draft");
    expect(screen.getByRole("button", { name: "Save changes" })).toBeDisabled();
    expect(deps.updateNotificationChannel).toHaveBeenCalledTimes(1);
    expect(deps.toast.success).not.toHaveBeenCalled();
  });

  it("adopts a replacement channel before editing", async () => {
    const pending = Promise.withResolvers<NotificationsSettings>();
    const replacement = {
      ...EDIT_BASE,
      enabled: true,
      channels: [aChannel({ name: "Replacement", edit_epoch: "b".repeat(32) })],
    };
    const read = vi
      .fn<NotificationsPanelDeps["getNotificationsSettings"]>()
      .mockResolvedValueOnce({ ...EDIT_BASE, enabled: true, channels: [aChannel()] })
      .mockResolvedValueOnce(replacement)
      .mockReturnValue(pending.promise);
    await openConflictingDraft({ getNotificationsSettings: read });
    await userEvent.type(
      screen.getAllByPlaceholderText("•••••••• (unchanged)")[0]!,
      "fake-old-secret",
    );

    await userEvent.click(screen.getByRole("button", { name: "Review current values" }));

    expect(await screen.findByRole("button", { name: "Save revised changes" })).toBeDisabled();
    await userEvent.click(screen.getByRole("button", { name: "Use current values" }));
    await waitFor(() => expect(read).toHaveBeenCalledTimes(3));
    expect(screen.getByRole("textbox", { name: "Channel name" })).toHaveValue("Local draft");

    await act(async () => {
      pending.resolve(replacement);
      await pending.promise;
    });

    await waitFor(() =>
      expect(screen.getByRole("textbox", { name: "Channel name" })).toHaveValue("Replacement"),
    );
    expect(screen.queryByDisplayValue("fake-old-secret")).not.toBeInTheDocument();
  });

  it.each([
    {
      label: "missing",
      review: () => Promise.resolve({ ...EDIT_BASE, enabled: true, channels: [] }),
    },
    {
      label: "denied",
      review: () => Promise.reject(new ApiError(403, "admin_required", "admin_required")),
    },
  ])("retires a missing or denied channel editor: $label", async ({ review }) => {
    const read = vi
      .fn<NotificationsPanelDeps["getNotificationsSettings"]>()
      .mockResolvedValueOnce({ ...EDIT_BASE, enabled: true, channels: [aChannel()] })
      .mockImplementation(review);
    const { deps } = await openConflictingDraft({ getNotificationsSettings: read });

    await userEvent.click(screen.getByRole("button", { name: "Review current values" }));

    await waitFor(() =>
      expect(screen.queryByPlaceholderText(/Living-room/)).not.toBeInTheDocument(),
    );
    expect(screen.queryByRole("button", { name: "Save revised changes" })).not.toBeInTheDocument();
    expect(deps.updateNotificationChannel).toHaveBeenCalledTimes(1);
  });

  it("preserves a channel draft when review fails temporarily", async () => {
    const read = vi
      .fn<NotificationsPanelDeps["getNotificationsSettings"]>()
      .mockResolvedValueOnce({ ...EDIT_BASE, enabled: true, channels: [aChannel()] })
      .mockRejectedValueOnce(new ApiError(503, "unavailable", "unavailable"))
      .mockResolvedValue({
        ...EDIT_BASE,
        enabled: true,
        channels: [aChannel({ edit_version: 2 })],
      });
    await openConflictingDraft({ getNotificationsSettings: read });

    await userEvent.click(screen.getByRole("button", { name: "Review current values" }));

    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Review current values" })).toBeEnabled(),
    );
    expect(screen.getByPlaceholderText(/Living-room/)).toHaveValue("Local draft");
    await userEvent.click(screen.getByRole("button", { name: "Review current values" }));
    expect(await screen.findByRole("button", { name: "Save revised changes" })).toBeEnabled();
  });

  it.each([
    { label: "conflict", failure: new ApiError(412, "edit_conflict", "edit_conflict") },
    { label: "uncertain", failure: new TypeError("Failed to fetch") },
  ])("reviews a failed master switch intent: $label", async ({ failure }) => {
    const read = vi
      .fn<NotificationsPanelDeps["getNotificationsSettings"]>()
      .mockResolvedValueOnce({ ...EDIT_BASE, enabled: true, channels: [aChannel()] })
      .mockResolvedValue({ ...EDIT_BASE, edit_version: 2, enabled: true, channels: [aChannel()] });
    const write = vi
      .fn<NotificationsPanelDeps["setNotificationsEnabled"]>()
      .mockRejectedValueOnce(failure)
      .mockResolvedValue({ ...EDIT_BASE, edit_version: 3, enabled: false });
    renderPanel({ getNotificationsSettings: read, setNotificationsEnabled: write });
    await userEvent.click(await screen.findByRole("switch", { name: "Notifications" }));

    await userEvent.click(await screen.findByRole("button", { name: "Review current values" }));
    await userEvent.click(await screen.findByRole("button", { name: "Save revised changes" }));

    await waitFor(() =>
      expect(screen.getByRole("switch", { name: "Notifications" })).not.toBeChecked(),
    );
    expect(write).toHaveBeenLastCalledWith(false, {
      base: { ...EDIT_BASE, edit_version: 2 },
      signal: expect.any(AbortSignal),
    });
  });

  it("retires a notification review with its session", async () => {
    const pending = Promise.withResolvers<NotificationsSettings>();
    const read = vi
      .fn<NotificationsPanelDeps["getNotificationsSettings"]>()
      .mockResolvedValueOnce({ ...EDIT_BASE, enabled: true, channels: [aChannel()] })
      .mockReturnValue(pending.promise);
    await openConflictingDraft({ getNotificationsSettings: read });
    await userEvent.click(screen.getByRole("button", { name: "Review current values" }));
    await waitFor(() => expect(read).toHaveBeenCalledTimes(2));

    act(() => clearLogin());
    await act(async () => {
      pending.resolve({
        ...EDIT_BASE,
        enabled: true,
        channels: [aChannel({ name: "Private review", edit_version: 2 })],
      });
      await pending.promise;
    });

    expect(screen.queryByRole("button", { name: "Save revised changes" })).not.toBeInTheDocument();
    expect(screen.queryByText("Private review")).not.toBeInTheDocument();
    expect(screen.queryByDisplayValue("Local draft")).not.toBeInTheDocument();
  });

  it.each([
    {
      label: "newer version",
      observed: [aChannel({ name: "Observed", edit_version: 3 })],
      expected: ["Observed"],
    },
    {
      label: "replacement history",
      observed: [aChannel({ name: "Observed", edit_epoch: "b".repeat(32) })],
      expected: ["Observed"],
    },
    { label: "removed channel", observed: [], expected: [] },
  ])("preserves newer observed notification receipts: $label", async ({ observed, expected }) => {
    const pending = Promise.withResolvers<NotificationChannel>();
    const write = vi
      .fn<NotificationsPanelDeps["updateNotificationChannel"]>()
      .mockReturnValue(pending.promise);
    const { client } = renderPanel({ updateNotificationChannel: write });
    await userEvent.click(await screen.findByTitle("Edit channel"));
    await userEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(write).toHaveBeenCalledTimes(1));

    act(() =>
      client.setQueryData(notificationKeys.settings, {
        ...EDIT_BASE,
        enabled: true,
        channels: observed,
      }),
    );
    await act(async () => {
      pending.resolve(aChannel({ name: "Older acknowledgement", edit_version: 2 }));
      await pending.promise;
    });

    expect(
      client
        .getQueryData<NotificationsSettings>(notificationKeys.settings)
        ?.channels.map((channel) => channel.name),
    ).toEqual(expected);
  });

  it("requires adoption after the master history changes", async () => {
    const read = vi
      .fn<NotificationsPanelDeps["getNotificationsSettings"]>()
      .mockResolvedValueOnce({ ...EDIT_BASE, enabled: true, channels: [aChannel()] })
      .mockResolvedValue({
        ...EDIT_BASE,
        edit_epoch: "b".repeat(32),
        enabled: false,
        channels: [aChannel()],
      });
    renderPanel({
      getNotificationsSettings: read,
      setNotificationsEnabled: vi
        .fn<NotificationsPanelDeps["setNotificationsEnabled"]>()
        .mockRejectedValue(new ApiError(412, "edit_conflict", "edit_conflict")),
    });
    await userEvent.click(await screen.findByRole("switch", { name: "Notifications" }));

    await userEvent.click(await screen.findByRole("button", { name: "Review current values" }));

    expect(await screen.findByRole("button", { name: "Save revised changes" })).toBeDisabled();
    await userEvent.click(screen.getByRole("button", { name: "Use current values" }));
    expect(screen.getByRole("switch", { name: "Notifications" })).not.toBeChecked();
    expect(screen.getByRole("switch", { name: "Notifications" })).toBeEnabled();
  });

  it("preserves a newer observed master receipt", async () => {
    const pending = Promise.withResolvers<NotificationsSettings>();
    const write = vi
      .fn<NotificationsPanelDeps["setNotificationsEnabled"]>()
      .mockReturnValue(pending.promise);
    const { client } = renderPanel({ setNotificationsEnabled: write });
    await userEvent.click(await screen.findByRole("switch", { name: "Notifications" }));
    await waitFor(() => expect(write).toHaveBeenCalledTimes(1));

    act(() =>
      client.setQueryData(notificationKeys.settings, {
        ...EDIT_BASE,
        edit_version: 3,
        enabled: true,
        channels: [aChannel()],
      }),
    );
    await act(async () => {
      pending.resolve({ ...EDIT_BASE, edit_version: 2, enabled: false, channels: [] });
      await pending.promise;
    });

    expect(screen.getByRole("switch", { name: "Notifications" })).toBeChecked();
    expect(
      client.getQueryData<NotificationsSettings>(notificationKeys.settings)?.edit_version,
    ).toBe(3);
  });

  it("adopts current state after history changes during review", async () => {
    const read = vi
      .fn<NotificationsPanelDeps["getNotificationsSettings"]>()
      .mockResolvedValueOnce({ ...EDIT_BASE, enabled: true, channels: [aChannel()] })
      .mockResolvedValueOnce({
        ...EDIT_BASE,
        edit_version: 2,
        enabled: false,
        channels: [aChannel()],
      })
      .mockResolvedValue({ ...EDIT_BASE, edit_epoch: "b".repeat(32), enabled: true, channels: [] });
    const { client } = renderPanel({
      getNotificationsSettings: read,
      setNotificationsEnabled: vi
        .fn<NotificationsPanelDeps["setNotificationsEnabled"]>()
        .mockRejectedValue(new ApiError(412, "edit_conflict", "edit_conflict")),
    });
    await userEvent.click(await screen.findByRole("switch", { name: "Notifications" }));
    await userEvent.click(await screen.findByRole("button", { name: "Review current values" }));
    await screen.findByRole("button", { name: "Use current values" });
    act(() =>
      client.setQueryData(notificationKeys.settings, {
        ...EDIT_BASE,
        edit_epoch: "b".repeat(32),
        enabled: true,
        channels: [],
      }),
    );

    await userEvent.click(screen.getByRole("button", { name: "Use current values" }));

    await waitFor(() =>
      expect(screen.getByRole("switch", { name: "Notifications" })).toBeEnabled(),
    );
    expect(screen.getByRole("switch", { name: "Notifications" })).toBeChecked();
    expect(client.getQueryData<NotificationsSettings>(notificationKeys.settings)?.edit_epoch).toBe(
      "b".repeat(32),
    );
  });

  describe("the master switch", () => {
    it("waits for the settings before rendering a state", () => {
      // Painting "Off" and correcting it makes a working setup flash as broken.
      renderPanel({
        getNotificationsSettings: vi
          .fn<() => Promise<NotificationsSettings>>()
          .mockReturnValue(new Promise(() => {})),
      });

      expect(screen.getByText("Loading…")).toBeInTheDocument();
    });

    it("reads as on when notifications are enabled", async () => {
      renderPanel();

      expect(await screen.findByRole("switch", { name: "Notifications" })).toBeChecked();
    });

    it("turns notifications off when the operator asks", async () => {
      const user = userEvent.setup();
      const { deps } = renderPanel();

      await user.click(await screen.findByRole("switch", { name: "Notifications" }));

      await waitFor(() =>
        expect(deps.setNotificationsEnabled).toHaveBeenCalledWith(false, {
          base: EDIT_BASE,
          signal: expect.any(AbortSignal),
        }),
      );
      await waitFor(() => expect(deps.toast.success).toHaveBeenCalledWith("Saved."));
    });

    it("leaves the switch alone when the server refuses", async () => {
      // A switch showing "Off" over a server that never turned it off is a lie
      // the operator only finds out about via an alert that still arrives.
      const user = userEvent.setup();
      renderPanel({
        setNotificationsEnabled: vi
          .fn<(enabled: boolean) => Promise<NotificationsSettings>>()
          .mockRejectedValue(new Error("nope")),
      });
      const toggle = await screen.findByRole("switch", { name: "Notifications" });

      await user.click(toggle);

      await waitFor(() => expect(toggle).toBeChecked());
    });
  });

  describe("the channels already configured", () => {
    it("names each channel", async () => {
      renderPanel();

      expect(await screen.findByText("Workshop webhook")).toBeInTheDocument();
    });

    it("says which events it fires on", async () => {
      renderPanel();

      expect(await screen.findByText(/Print completed, Print failed/)).toBeInTheDocument();
    });

    it("says a channel covers every printer", async () => {
      renderPanel();

      expect(await screen.findByText(/all printers/)).toBeInTheDocument();
    });

    it("says how many printers a scoped channel covers", async () => {
      // "All printers" and "these two" are different grants; collapsing them is
      // how an alert arrives about a printer the operator never subscribed to.
      renderPanel({
        getNotificationsSettings: vi.fn<() => Promise<NotificationsSettings>>().mockResolvedValue({
          ...EDIT_BASE,
          enabled: true,
          channels: [aChannel({ printer_ids: [4, 5] })],
        }),
      });

      expect(await screen.findByText(/2 printer\(s\)/)).toBeInTheDocument();
    });

    it("says so when no channel has been configured", async () => {
      renderPanel({
        getNotificationsSettings: vi
          .fn<() => Promise<NotificationsSettings>>()
          .mockResolvedValue({ ...EDIT_BASE, enabled: true, channels: [] }),
      });

      expect(await screen.findByText(/No notification channels yet/)).toBeInTheDocument();
    });

    it("distinguishes a channel that disabled itself from one the operator turned off", async () => {
      // The operator who turned it off knows; the one whose webhook host went
      // away has been waiting on alerts that stopped days ago.
      renderPanel({
        getNotificationsSettings: vi.fn<() => Promise<NotificationsSettings>>().mockResolvedValue({
          ...EDIT_BASE,
          enabled: true,
          channels: [
            aChannel({
              enabled: false,
              consecutive_failures: 5,
              last_failure: "http",
              last_failure_http_status: 410,
            }),
          ],
        }),
      });

      expect(await screen.findByText("Auto-disabled")).toHaveAttribute(
        "title",
        "The receiver answered HTTP 410.",
      );
    });

    it("marks a channel the operator turned off as simply disabled", async () => {
      renderPanel({
        getNotificationsSettings: vi.fn<() => Promise<NotificationsSettings>>().mockResolvedValue({
          ...EDIT_BASE,
          enabled: true,
          channels: [aChannel({ enabled: false, consecutive_failures: 0 })],
        }),
      });

      expect(await screen.findByText("disabled")).toBeInTheDocument();
    });

    it("shows the last delivery outcome", async () => {
      renderPanel();

      expect(await screen.findAllByText("Delivered")).not.toHaveLength(0);
    });

    it("shows a channel whose last delivery failed", async () => {
      renderPanel({
        getNotificationsSettings: vi.fn<() => Promise<NotificationsSettings>>().mockResolvedValue({
          ...EDIT_BASE,
          enabled: true,
          channels: [aChannel({ last_status: "failed", last_failure: "unreachable" })],
        }),
        listNotificationDeliveries: vi
          .fn<(limit?: number) => Promise<NotificationDelivery[]>>()
          .mockResolvedValue([]),
      });

      expect(await screen.findByText("Failed")).toHaveAttribute(
        "title",
        "Couldn't connect to the receiver.",
      );
    });

    it("shows a channel that has never delivered anything", async () => {
      renderPanel({
        getNotificationsSettings: vi.fn<() => Promise<NotificationsSettings>>().mockResolvedValue({
          ...EDIT_BASE,
          enabled: true,
          channels: [aChannel({ last_status: null })],
        }),
        listNotificationDeliveries: vi
          .fn<(limit?: number) => Promise<NotificationDelivery[]>>()
          .mockResolvedValue([]),
      });

      expect(await screen.findByText("—")).toBeInTheDocument();
    });
  });

  describe("creating a channel", () => {
    it("refuses a channel with no name", async () => {
      const user = userEvent.setup();
      const { deps } = renderPanel();
      await openDraft(user);

      await user.click(screen.getByRole("button", { name: /Create channel/ }));

      expect(deps.createNotificationChannel).not.toHaveBeenCalled();
    });

    it("refuses a channel subscribed to nothing", async () => {
      // A channel with no events never fires, so saving one silently produces a
      // channel the operator believes is working.
      const user = userEvent.setup();
      const { deps } = renderPanel();
      await openDraft(user);
      await user.type(screen.getByPlaceholderText(/Living-room/), "Alerts");
      await user.click(screen.getByRole("checkbox", { name: "Print completed" }));
      await user.click(screen.getByRole("checkbox", { name: "Print failed" }));

      await user.click(screen.getByRole("button", { name: /Create channel/ }));

      expect(deps.createNotificationChannel).not.toHaveBeenCalled();
    });

    it("creates the channel the operator described", async () => {
      const user = userEvent.setup();
      const { deps } = renderPanel();
      await openDraft(user);
      await user.type(screen.getByPlaceholderText(/Living-room/), "Alerts");
      await user.type(
        screen.getByPlaceholderText("https://example.com/hook"),
        "https://hooks.example/abc",
      );

      await user.click(screen.getByRole("button", { name: /Create channel/ }));

      await waitFor(() =>
        expect(deps.createNotificationChannel).toHaveBeenCalledWith(
          expect.objectContaining({
            name: "Alerts",
            target: "webhook",
            config: { url: "https://hooks.example/abc" },
            events: ["print_completed", "print_failed"],
            printer_ids: null,
            include_photo: true,
          }),
          { signal: expect.any(AbortSignal) },
        ),
      );
    });

    it("turns the photo on for an existing channel", async () => {
      const { deps } = renderPanel();
      await userEvent.click(await screen.findByTitle("Edit channel"));
      const photo = screen.getByRole("switch", { name: "Include photo" });
      expect(photo).not.toBeChecked();

      await userEvent.click(photo);
      await userEvent.click(screen.getByRole("button", { name: "Save changes" }));

      await waitFor(() =>
        expect(deps.updateNotificationChannel).toHaveBeenCalledWith(
          3,
          { include_photo: true },
          expect.anything(),
        ),
      );
    });

    it("asks for the fields the chosen target needs", async () => {
      // A Telegram channel needs a bot token and a chat id; showing the webhook
      // form for it collects nothing the server can deliver with.
      const user = userEvent.setup();
      renderPanel();
      await openDraft(user);

      await user.selectOptions(screen.getByRole("combobox"), "telegram");

      expect(screen.getByPlaceholderText("123456:ABC-DEF…")).toBeInTheDocument();
    });

    it("localizes explanatory configuration placeholders", async () => {
      const user = userEvent.setup();
      renderPanel({}, true, "es");

      await user.click(await screen.findByRole("button", { name: "Añadir canal" }));

      expect(
        screen.getByPlaceholderText("se usa para firmar la carga útil con HMAC"),
      ).toBeInTheDocument();
    });

    it("drops config typed for the previous target", async () => {
      // A webhook URL left in a Telegram channel's config is a stale secret the
      // operator cannot see and never meant to store.
      const user = userEvent.setup();
      const { deps } = renderPanel();
      await openDraft(user);
      await user.type(screen.getByPlaceholderText(/Living-room/), "Alerts");
      await user.type(screen.getByPlaceholderText("https://example.com/hook"), "https://x.test/h");

      await user.selectOptions(screen.getByRole("combobox"), "ntfy");
      await user.type(screen.getByPlaceholderText("my-printer-alerts"), "prints");
      await user.click(screen.getByRole("button", { name: /Create channel/ }));

      await waitFor(() =>
        expect(deps.createNotificationChannel).toHaveBeenCalledWith(
          expect.objectContaining({ config: { topic: "prints" } }),
          { signal: expect.any(AbortSignal) },
        ),
      );
    });

    it("scopes the channel to the printers the operator picked", async () => {
      const user = userEvent.setup();
      const { deps } = renderPanel();
      await openDraft(user);
      await user.type(screen.getByPlaceholderText(/Living-room/), "Alerts");
      await user.type(screen.getByPlaceholderText("https://example.com/hook"), "https://x.test/h");
      await user.click(screen.getByRole("checkbox", { name: "All printers" }));
      await user.click(await screen.findByRole("checkbox", { name: "Voron" }));

      await user.click(screen.getByRole("button", { name: /Create channel/ }));

      await waitFor(() =>
        expect(deps.createNotificationChannel).toHaveBeenCalledWith(
          expect.objectContaining({ printer_ids: [4] }),
          { signal: expect.any(AbortSignal) },
        ),
      );
    });

    it("says so when a scoped channel has no printers to pick from", async () => {
      const user = userEvent.setup();
      renderPanel({
        listPrinters: vi.fn<() => Promise<PrinterRead[]>>().mockResolvedValue([]),
      });
      await openDraft(user);

      await user.click(screen.getByRole("checkbox", { name: "All printers" }));

      expect(screen.getByText("No printers configured.")).toBeInTheDocument();
    });

    it("surfaces a channel the server rejected", async () => {
      const user = userEvent.setup();
      const { deps } = renderPanel({
        createNotificationChannel: vi
          .fn<(body: NotificationChannelCreate) => Promise<NotificationChannel>>()
          .mockRejectedValue(new Error("invalid_webhook_url")),
      });
      await openDraft(user);
      await user.type(screen.getByPlaceholderText(/Living-room/), "Alerts");
      await user.type(screen.getByPlaceholderText("https://example.com/hook"), "https://x.test/h");

      await user.click(screen.getByRole("button", { name: /Create channel/ }));

      await waitFor(() => expect(deps.toast.error).toHaveBeenCalled());
    });

    it("abandons the draft when the operator cancels", async () => {
      const user = userEvent.setup();
      const { deps } = renderPanel();
      await openDraft(user);
      await user.type(screen.getByPlaceholderText(/Living-room/), "Alerts");

      await user.click(screen.getByRole("button", { name: "Cancel" }));

      expect(deps.createNotificationChannel).not.toHaveBeenCalled();
    });
  });

  describe("editing a channel", () => {
    it("starts a secret field blank rather than holding the mask", async () => {
      // "********" is what the server *shows*, never what it stores. Sending it
      // back replaces a working webhook with eight asterisks.
      const user = userEvent.setup();
      renderPanel();

      await user.click(await screen.findByTitle("Edit channel"));

      expect(screen.queryByDisplayValue("********")).toBeNull();
    });

    it("keeps the stored secret when the field is left alone", async () => {
      const user = userEvent.setup();
      const { deps } = renderPanel();
      await user.click(await screen.findByTitle("Edit channel"));

      await user.click(screen.getByRole("button", { name: /Save changes/ }));

      await waitFor(() =>
        expect(deps.updateNotificationChannel).toHaveBeenCalledWith(
          3,
          {},
          { base: EDIT_BASE, signal: expect.any(AbortSignal) },
        ),
      );
    });

    it("saves the rest of what the operator changed", async () => {
      const user = userEvent.setup();
      const { deps } = renderPanel();
      await user.click(await screen.findByTitle("Edit channel"));
      const name = screen.getByPlaceholderText(/Living-room/);

      await user.clear(name);
      await user.type(name, "Renamed");
      await user.click(screen.getByRole("button", { name: /Save changes/ }));

      await waitFor(() =>
        expect(deps.updateNotificationChannel).toHaveBeenCalledWith(
          3,
          expect.objectContaining({ name: "Renamed" }),
          { base: EDIT_BASE, signal: expect.any(AbortSignal) },
        ),
      );
    });

    it("will not let the target be changed under an existing channel", async () => {
      // The stored config belongs to the old target; switching would leave the
      // channel holding credentials for a service it no longer talks to.
      const user = userEvent.setup();
      renderPanel();

      await user.click(await screen.findByTitle("Edit channel"));

      expect(screen.getByRole("combobox")).toBeDisabled();
    });

    it("publishes a confirmed channel receipt", async () => {
      const user = userEvent.setup();
      renderPanel({
        updateNotificationChannel: vi
          .fn<NotificationsPanelDeps["updateNotificationChannel"]>()
          .mockResolvedValue(aChannel({ name: "Confirmed channel" })),
      });
      await user.click(await screen.findByTitle("Edit channel"));

      await user.click(screen.getByRole("button", { name: /Save changes/ }));

      expect(await screen.findByText("Confirmed channel")).toBeVisible();
    });
  });

  describe("a chat of the Telegram bot", () => {
    const withChats = (...channels: NotificationChannel[]) => ({
      getNotificationsSettings: vi
        .fn<() => Promise<NotificationsSettings>>()
        .mockResolvedValue({ ...EDIT_BASE, enabled: true, channels }),
    });

    it.each([
      { chat: "person" as const, badge: "Telegram, private chat" },
      { chat: "group" as const, badge: "Telegram, group" },
    ])("is recognisable as a $chat in the list", async ({ chat, badge }) => {
      renderPanel(withChats(aBotChat(chat, "Workshop")));

      expect(await screen.findByText(badge)).toBeVisible();
    });

    it("keeps the plain name for a channel with its own token", async () => {
      renderPanel(withChats(aChannel({ target: "telegram", config: { chat_id: "-100" } })));

      expect(await screen.findByText("Telegram")).toBeVisible();
    });

    it("asks for no credentials when edited", async () => {
      const user = userEvent.setup();
      renderPanel(withChats(aBotChat("person", "Workshop")));

      await user.click(await screen.findByTitle("Edit channel"));

      expect(screen.getByRole("combobox", { name: "Type" })).toHaveTextContent(
        "Telegram, private chat",
      );
      expect(screen.queryByLabelText("Bot token")).toBeNull();
      expect(screen.queryByLabelText("Chat ID")).toBeNull();
    });

    it("saves its events without a config", async () => {
      const user = userEvent.setup();
      const { deps } = renderPanel(withChats(aBotChat("group", "Workshop")));
      await user.click(await screen.findByTitle("Edit channel"));

      await user.click(screen.getByRole("checkbox", { name: "Printer offline" }));
      await user.click(screen.getByRole("button", { name: "Save changes" }));

      await waitFor(() =>
        expect(deps.updateNotificationChannel).toHaveBeenCalledWith(
          8,
          { events: ["print_completed", "print_failed", "printer_offline"] },
          expect.anything(),
        ),
      );
    });

    it("rereads who is linked after its channel is deleted", async () => {
      const user = userEvent.setup();
      const { client } = renderPanel(withChats(aBotChat("person", "Workshop")));
      client.setQueryData(notificationKeys.telegram, "linked");

      await user.click(await screen.findByTitle("Delete channel"));

      await waitFor(() =>
        expect(client.getQueryState(notificationKeys.telegram)?.isInvalidated).toBe(true),
      );
    });
  });

  describe("testing a channel", () => {
    it("asks the server to deliver a test", async () => {
      const user = userEvent.setup();
      const { deps } = renderPanel();

      await user.click(await screen.findByTitle("Send a test notification"));

      await waitFor(() =>
        expect(deps.testNotificationChannel).toHaveBeenCalledWith(3, {
          signal: expect.any(AbortSignal),
        }),
      );
    });

    it("reports a test the server could not deliver", async () => {
      // Reporting "sent" for a delivery that failed is worse than not offering
      // the button at all.
      const user = userEvent.setup();
      const { deps } = renderPanel({
        testNotificationChannel: vi
          .fn<(id: number) => Promise<NotificationTestResult>>()
          .mockResolvedValue({ ok: false, failure: "http", http_status: 401 }),
      });

      await user.click(await screen.findByTitle("Send a test notification"));

      await waitFor(() =>
        expect(deps.toast.warning).toHaveBeenCalledWith(
          "Test failed",
          "The receiver answered HTTP 401.",
        ),
      );
    });

    it("confirms a test that went through", async () => {
      const user = userEvent.setup();
      const { deps } = renderPanel();

      await user.click(await screen.findByTitle("Send a test notification"));

      await waitFor(() =>
        expect(deps.toast.success).toHaveBeenCalledWith("Test notification sent."),
      );
    });
  });

  describe("deleting a channel", () => {
    it("deletes the channel the operator chose", async () => {
      const user = userEvent.setup();
      const { deps } = renderPanel();

      await user.click(await screen.findByTitle("Delete channel"));

      await waitFor(() =>
        expect(deps.deleteNotificationChannel).toHaveBeenCalledWith(3, {
          signal: expect.any(AbortSignal),
        }),
      );
    });

    it("removes a confirmed deleted channel", async () => {
      const user = userEvent.setup();
      const pending = Promise.withResolvers<void>();
      renderPanel({
        deleteNotificationChannel: vi
          .fn<NotificationsPanelDeps["deleteNotificationChannel"]>()
          .mockReturnValue(pending.promise),
      });

      await user.click(await screen.findByTitle("Delete channel"));

      expect(screen.getByText("Workshop webhook")).toBeVisible();
      await act(async () => {
        pending.resolve();
        await pending.promise;
      });
      expect(await screen.findByText(/No notification channels yet/)).toBeVisible();
    });
  });

  describe("recent deliveries", () => {
    it("lists what was sent lately", async () => {
      renderPanel();

      expect(await screen.findByText("Recent deliveries")).toBeInTheDocument();
    });

    it("shows how many attempts a delivery took", async () => {
      // A delivery that eventually succeeded after four tries is a channel
      // heading for auto-disable, and the retry count is the only warning.
      renderPanel({
        listNotificationDeliveries: vi
          .fn<(limit?: number) => Promise<NotificationDelivery[]>>()
          .mockResolvedValue([aDelivery({ attempts: 4 })]),
      });

      expect(await screen.findByText("×4")).toBeInTheDocument();
    });

    it("shows the empty delivery history", async () => {
      renderPanel({
        listNotificationDeliveries: vi
          .fn<(limit?: number) => Promise<NotificationDelivery[]>>()
          .mockResolvedValue([]),
      });

      expect(await screen.findByText("No notification deliveries yet.")).toBeVisible();
      expect(screen.getByRole("heading", { name: "Recent deliveries" })).toBeVisible();
    });

    it("still renders the panel when the delivery log cannot be read", async () => {
      // The log is context, not the feature; losing it must not take the
      // channels down with it.
      renderPanel({
        listNotificationDeliveries: vi
          .fn<(limit?: number) => Promise<NotificationDelivery[]>>()
          .mockRejectedValue(new Error("boom")),
      });

      expect(await screen.findByText("Workshop webhook")).toBeInTheDocument();
    });
  });

  describe("a viewer who is not an administrator", () => {
    it("says who can manage channels", async () => {
      renderPanel({}, false);

      expect(
        await screen.findByText("Only an administrator can manage notification channels."),
      ).toBeInTheDocument();
    });

    it("offers no channels to manage", async () => {
      renderPanel({}, false);

      await screen.findByText(/Only an administrator/);
      expect(screen.queryByRole("button", { name: /Add channel/ })).toBeNull();
    });

    it("offers no master switch to flip", async () => {
      renderPanel({}, false);

      expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
    });
  });

  describe("when the settings cannot be read", () => {
    it("stops loading rather than hanging", async () => {
      renderPanel({
        getNotificationsSettings: vi
          .fn<() => Promise<NotificationsSettings>>()
          .mockRejectedValue(new Error("boom")),
      });

      expect(await screen.findByRole("alert")).toBeVisible();
      expect(screen.queryByText("Loading…")).toBeNull();
    });
  });
});

describe("Migration notifications", () => {
  it("offers Vault migration events on configured channels", async () => {
    renderPanel();
    await openDraft(userEvent.setup());
    expect(await screen.findByRole("checkbox", { name: "Vault migration" })).toBeVisible();
  });
});
