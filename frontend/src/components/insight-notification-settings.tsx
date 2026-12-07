import { useState } from "react";
import { skipToken, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { insightTitles } from "@/lib/queries/insights";
import { Bell } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Modal } from "@/components/ui/modal";
import { Checkbox } from "@/components/ui/checkbox";
import { inputClasses } from "@/components/ui/input";
import {
  getInsightSubscriptions,
  saveInsightSubscription,
  type InsightKind,
} from "@/lib/api/insights";
import { getNotificationsSettings } from "@/lib/api/notifications";
import { userMessage } from "@/lib/errors";
import { Link } from "@/lib/link";
import { uiText } from "@/lib/locale";
import { getSessionVersion, requireSessionVersion } from "@/lib/session-transport";

const kinds = Object.keys(insightTitles).filter((kind): kind is InsightKind =>
  Object.hasOwn(insightTitles, kind),
);

export function InsightNotificationSettings({ userId }: { userId: number }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <Button type="button" variant="outline" size="xs" onClick={() => setOpen(true)}>
        <Bell aria-hidden className="size-3.5" />
        {uiText("Insight notifications")}
      </Button>
      <Modal open={open} onClose={() => setOpen(false)} title={uiText("Insight notifications")}>
        {open && <SubscriptionEditor userId={userId} />}
      </Modal>
    </>
  );
}

function SubscriptionEditor({ userId }: { userId: number }) {
  const client = useQueryClient();
  const [selected, setSelected] = useState<number | null>(null);
  const settings = useQuery({
    queryKey: ["insight-notification-channels", userId],
    queryFn: ({ signal }) => getNotificationsSettings({ signal }),
    retry: false,
  });
  const channels = settings.data?.channels ?? [];
  const channel = channels.find(({ id }) => id === selected) ?? channels[0];
  const queryKey = ["insight-subscriptions", userId, channel?.id] as const;
  const preferences = useQuery({
    queryKey,
    queryFn: channel ? ({ signal }) => getInsightSubscriptions(channel.id, signal) : skipToken,
    retry: false,
  });
  const mutation = useMutation({
    mutationFn: async ({
      channelId,
      kind,
      enabled,
      authority,
    }: {
      channelId: number;
      kind: InsightKind;
      enabled: boolean;
      authority: number;
    }) => {
      requireSessionVersion(authority);
      await saveInsightSubscription(channelId, kind, enabled);
      requireSessionVersion(authority);
    },
    onSuccess: (_, { channelId }) =>
      client.invalidateQueries({ queryKey: ["insight-subscriptions", userId, channelId] }),
  });
  return (
    <div className="space-y-3">
      {settings.isPending && (
        <p role="status" className="text-sm text-muted-foreground">
          {uiText("Loading…")}
        </p>
      )}
      {settings.isError && (
        <p role="alert" className="text-sm text-destructive">
          {userMessage(settings.error)}
        </p>
      )}
      {settings.data && !channel && (
        <Link className="text-sm underline" href="/settings?section=notifications">
          {uiText("Configure a notification channel")}
        </Link>
      )}
      {channel && (
        <>
          <label className="block text-sm">
            {uiText("Notification channel")}
            <select
              className={inputClasses}
              value={channel.id}
              onChange={(event) => setSelected(Number(event.target.value))}
            >
              {channels.map(({ id, name }) => (
                <option key={id} value={id}>
                  {name}
                </option>
              ))}
            </select>
          </label>
          {preferences.data && (
            <div className="grid gap-2 sm:grid-cols-2">
              {kinds.map((kind) => (
                <label key={kind} className="flex items-center gap-2 text-sm">
                  <Checkbox
                    checked={preferences.data.includes(kind)}
                    disabled={mutation.isPending}
                    onChange={(event) =>
                      mutation.mutate({
                        channelId: channel.id,
                        kind,
                        enabled: event,
                        authority: getSessionVersion(),
                      })
                    }
                  />
                  {uiText(insightTitles[kind])}
                </label>
              ))}
            </div>
          )}
        </>
      )}
      {preferences.isError && (
        <p role="alert" className="text-sm text-destructive">
          {userMessage(preferences.error)}
        </p>
      )}
      {mutation.isError && (
        <p role="alert" className="text-sm text-destructive">
          {userMessage(mutation.error)}
        </p>
      )}
    </div>
  );
}
