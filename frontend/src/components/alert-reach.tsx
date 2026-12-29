import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";

import { Button } from "@/components/ui/button";
import { useAuth } from "@/lib/auth-context";
import { useI18n } from "@/lib/i18n";
import { Link } from "@/lib/link";
import {
  alertReachOptions,
  notificationKeys,
  notificationSettingsOptions,
  useNotificationCommands,
} from "@/lib/queries/settings-notifications";
import { getSessionVersion } from "@/lib/session-transport";
import { toast } from "@/lib/toast";
import type { NotificationChannel, NotificationEvent } from "@/types";

interface Alert {
  event: NotificationEvent;
  /** `null` for an event that no printer raises. */
  printer: number | null;
}

/**
 * Says beside a switch whether its alert leaves PrintStash, and lets an
 * administrator send it from there. An alert nobody receives looks the same as
 * no alert at all.
 */
export function AlertReachNote({ event, printer }: Alert) {
  const { t } = useI18n();
  const { user } = useAuth();
  const reach = useQuery(alertReachOptions(event, printer)).data?.reach;
  if (reach === undefined) return null;
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-2 text-sm text-muted-foreground">
      <p>{t(reach === "sent" ? "alertReach.sent" : "alertReach.onlyHere")}</p>
      {reach === "not_chosen" && user?.is_superuser && (
        <ChooseChannel event={event} printer={printer} />
      )}
      {reach === "no_channel" && user?.is_superuser && <OpenChannels />}
    </div>
  );
}

function OpenChannels() {
  const { t } = useI18n();
  return (
    <Link href="/settings?section=notifications" className="text-primary hover:underline">
      {t("alertReach.setUp")}
    </Link>
  );
}

function ChooseChannel({ event, printer }: Alert) {
  const { t } = useI18n();
  const client = useQueryClient();
  const commands = useNotificationCommands(true);
  const [sending, setSending] = useState(false);
  const channels = (useQuery(notificationSettingsOptions()).data?.channels ?? []).filter(
    ({ enabled, printer_ids }) =>
      enabled && (!printer_ids?.length || (printer !== null && printer_ids.includes(printer))),
  );
  if (channels.length !== 1) return <OpenChannels />;
  const [channel] = channels as [NotificationChannel];
  async function send() {
    setSending(true);
    try {
      await commands.update(
        channel.id,
        { events: [...channel.events, event] },
        channel,
        getSessionVersion(),
      );
    } catch (error) {
      toast.error(error);
    } finally {
      await client.invalidateQueries({ queryKey: notificationKeys.all });
      setSending(false);
    }
  }
  return (
    <Button size="sm" variant="outline" loading={sending} onClick={() => void send()}>
      {t("alertReach.send", { channel: channel.name })}
    </Button>
  );
}
