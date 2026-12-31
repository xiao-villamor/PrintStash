import { uiText } from "@/lib/locale";
import type { NotificationChannel, NotificationTarget } from "@/types";
import type { TargetText } from "./text";

/** One editable entry of a channel's `config` map. */
export interface TargetField {
  key: string;
  label: string;
  placeholder: string;
  hint?: string;
  secret?: boolean;
  required?: boolean;
}

type PhotoDelivery = "with_text" | "after_text" | "none";

export interface TargetForm {
  label: string;
  fields: TargetField[];
  photo: PhotoDelivery;
}

const TARGETS = [
  "webhook",
  "discord",
  "telegram",
  "ntfy",
  "bark",
  "wecom",
  "feishu",
  "dingtalk",
] as const satisfies readonly NotificationTarget[];

/** What the settings show for a channel of this target. */
export function targetForm(target: NotificationTarget, text: TargetText): TargetForm {
  switch (target) {
    case "webhook":
      return {
        label: uiText("Webhook"),
        photo: "with_text",
        fields: [
          {
            key: "url",
            label: uiText("Webhook URL"),
            placeholder: "https://example.com/hook",
            secret: true,
            required: true,
          },
          {
            key: "secret",
            label: uiText("Signing secret (optional)"),
            placeholder: uiText("notifications.signingSecretPlaceholder"),
            secret: true,
          },
        ],
      };
    case "discord":
      return {
        label: uiText("Discord"),
        photo: "with_text",
        fields: [
          {
            key: "url",
            label: uiText("Discord webhook URL"),
            placeholder: "https://discord.com/api/webhooks/…",
            secret: true,
            required: true,
          },
        ],
      };
    case "telegram":
      return {
        label: uiText("Telegram"),
        photo: "with_text",
        fields: [
          {
            key: "bot_token",
            label: uiText("Bot token"),
            placeholder: "123456:ABC-DEF…",
            secret: true,
          },
          { key: "chat_id", label: uiText("Chat ID"), placeholder: "-1001234567890" },
        ],
      };
    case "ntfy":
      return {
        label: uiText("ntfy"),
        photo: "with_text",
        fields: [
          { key: "server_url", label: uiText("Server URL"), placeholder: "https://ntfy.sh" },
          { key: "topic", label: uiText("Topic"), placeholder: "my-printer-alerts" },
          {
            key: "token",
            label: uiText("Access token (optional)"),
            placeholder: "tk_…",
            secret: true,
          },
        ],
      };
    case "bark":
      return {
        label: text("bark"),
        photo: "none",
        fields: [
          {
            key: "device_key",
            label: text("device_key"),
            placeholder: "",
            hint: text("device_key.hint"),
            secret: true,
            required: true,
          },
          {
            key: "server_url",
            label: text("server"),
            placeholder: "https://api.day.app",
            hint: text("server.hint"),
          },
        ],
      };
    case "wecom":
      return {
        label: text("wecom"),
        photo: "after_text",
        fields: [robotAddress("https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=…", text)],
      };
    case "feishu":
      return {
        label: text("feishu"),
        photo: "none",
        fields: [
          robotAddress("https://open.feishu.cn/open-apis/bot/v2/hook/…", text),
          robotSecret("", text),
        ],
      };
    case "dingtalk":
      return {
        label: text("dingtalk"),
        photo: "none",
        fields: [
          robotAddress("https://oapi.dingtalk.com/robot/send?access_token=…", text),
          robotSecret("SEC…", text),
        ],
      };
  }
}

/** What the settings show for a channel that exists. */
export function channelForm(
  channel: Pick<NotificationChannel, "target" | "telegram_chat">,
  text: TargetText,
): TargetForm {
  const form = targetForm(channel.target, text);
  if (channel.telegram_chat === null) return form;
  return { ...form, label: text(`telegram.${channel.telegram_chat}`), fields: [] };
}

function robotAddress(placeholder: string, text: TargetText): TargetField {
  return {
    key: "url",
    label: text("robot_url"),
    placeholder,
    hint: text("robot_url.hint"),
    secret: true,
    required: true,
  };
}

function robotSecret(placeholder: string, text: TargetText): TargetField {
  return {
    key: "secret",
    label: uiText("Signing secret (optional)"),
    placeholder,
    hint: text("robot_secret.hint"),
    secret: true,
  };
}

export function targetChoices(text: TargetText): { value: NotificationTarget; label: string }[] {
  return TARGETS.map((value) => ({ value, label: targetForm(value, text).label }));
}

/** Decode a `<select>` value back into a target, ignoring anything not offered. */
export function parseNotificationTarget(value: string): NotificationTarget | null {
  return TARGETS.find((target) => target === value) ?? null;
}
