import type { EditingBase } from "./editing";
import type { TelegramChatKind } from "./telegram";

export type NotificationTarget =
  | "webhook"
  | "discord"
  | "telegram"
  | "ntfy"
  | "bark"
  | "wecom"
  | "feishu"
  | "dingtalk";

export type NotificationEvent =
  | "analytics_insight"
  | "print_completed"
  | "print_failed"
  | "print_cancelled"
  | "print_request_received"
  | "print_failure_suspected"
  | "printer_needs_you"
  | "printer_offline"
  | "storage_regression"
  | "storage_recovery"
  | "storage_audit_failed"
  | "storage_audit_cancelled"
  | "storage_audit_overdue"
  | "storage_repair_failed"
  | "vault_migration";

/** Whether a channel sends an event, leaves it out, or none could send it. */
export type AlertReach = "sent" | "not_chosen" | "no_channel";

type ChannelDestination =
  | {
      telegram_chat: null;
      target: NotificationTarget;
      /** Non-secret config returned as-is; secret values appear as "********". */
      config: Record<string, string>;
    }
  | { telegram_chat: TelegramChatKind; target: "telegram"; config: Record<string, never> };

export type NotificationChannel = ChannelDestination & ChannelSettings;

interface ChannelSettings extends EditingBase {
  id: number;
  name: string;
  enabled: boolean;
  /** has_<secretKey> booleans, e.g. { has_url: true }. */
  config_flags: Record<string, boolean>;
  events: NotificationEvent[];
  /** null = all printers. */
  printer_ids: number[] | null;
  include_photo: boolean;
  last_status: string | null;
  last_failure: NotificationFailure | null;
  /** The receiver's HTTP status when `last_failure` is "http". */
  last_failure_http_status: number | null;
  last_delivered_at: string | null;
  /** Consecutive permanently-failed deliveries; channel auto-disables past a threshold. */
  consecutive_failures: number;
}

export interface NotificationSwitch extends EditingBase {
  enabled: boolean;
}

export interface NotificationsSettings extends NotificationSwitch {
  channels: NotificationChannel[];
}

export interface NotificationChannelCreate {
  name: string;
  target: NotificationTarget;
  config: Record<string, string>;
  events: NotificationEvent[];
  printer_ids?: number[] | null;
  include_photo?: boolean;
  enabled?: boolean;
}

export interface NotificationChannelUpdate {
  name?: string;
  config?: Record<string, string>;
  events?: NotificationEvent[];
  printer_ids?: number[] | null;
  include_photo?: boolean;
  enabled?: boolean;
}

/** Why the last notification attempt failed: a closed set from the server. */
export type NotificationFailure =
  | "render_failed"
  | "blocked_host"
  | "http"
  | "timeout"
  | "unreachable"
  | "transport"
  | "cancelled"
  | "insight_subscription_withdrawn"
  | "refused";

export interface NotificationTestResult {
  ok: boolean;
  failure: NotificationFailure | null;
  http_status: number | null;
}

export interface NotificationDelivery {
  id: number;
  channel_id: number;
  event_type: NotificationEvent;
  printer_id: number | null;
  status: "pending" | "sent" | "failed";
  attempts: number;
  last_failure: NotificationFailure | null;
  last_failure_http_status: number | null;
  created_at: string | null;
  delivered_at: string | null;
}
