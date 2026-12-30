import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { ConfirmModal } from "@/components/ui/confirm-modal";
import { Input } from "@/components/ui/input";
import { careKeys } from "@/features/printers/queries";
import {
  confirmDurationCorrection,
  confirmMaintenanceWindow,
  type ComparisonInsight,
  type DurationInsight,
} from "@/lib/api/insights";
import { userMessage } from "@/lib/errors";
import { uiText } from "@/lib/locale";
import { insightKeys } from "@/lib/queries/insights";
import { getSessionVersion, requireSessionVersion } from "@/lib/session-transport";

function localInput(date: Date) {
  return new Date(date.getTime() - date.getTimezoneOffset() * 60_000).toISOString().slice(0, 16);
}

export function MaintenanceConfirmation({
  finding,
  onClose,
}: {
  finding: ComparisonInsight;
  onClose: () => void;
}) {
  const [authority] = useState(getSessionVersion);
  const [opened] = useState(Date.now);
  const [observedThrough] = useState(finding.observed_through);
  const [startsAt, setStartsAt] = useState(() => localInput(new Date(Date.now() + 60 * 60_000)));
  const [endsAt, setEndsAt] = useState(() => localInput(new Date(Date.now() + 2 * 60 * 60_000)));
  const client = useQueryClient();
  const mutation = useMutation({
    mutationFn: async () => {
      requireSessionVersion(authority);
      await confirmMaintenanceWindow(finding.id, {
        observed_through: observedThrough,
        starts_at: new Date(startsAt).toISOString(),
        ends_at: new Date(endsAt).toISOString(),
        confirmed: true,
      });
      requireSessionVersion(authority);
    },
    onSuccess: async () => {
      await Promise.all([
        client.invalidateQueries({ queryKey: insightKeys }),
        client.invalidateQueries({ queryKey: careKeys.overview }),
      ]);
      onClose();
    },
  });
  return (
    <ConfirmModal
      open
      onClose={onClose}
      onConfirm={() => mutation.mutate()}
      busy={mutation.isPending}
      confirmDisabled={
        !(Date.parse(endsAt) > Date.parse(startsAt) && Date.parse(startsAt) > opened)
      }
      variant="default"
      title={uiText("Schedule maintenance")}
      description={uiText(
        "The printer will be unavailable for new queued jobs during this window.",
      )}
      confirmLabel={uiText("Schedule window")}
    >
      <div className="space-y-3">
        <label className="field-label">
          {uiText("Start date")}
          <Input
            type="datetime-local"
            value={startsAt}
            onChange={(event) => setStartsAt(event.target.value)}
          />
        </label>
        <label className="field-label">
          {uiText("End date")}
          <Input
            type="datetime-local"
            value={endsAt}
            onChange={(event) => setEndsAt(event.target.value)}
          />
        </label>
        {mutation.isError && (
          <p role="alert" className="text-sm text-destructive">
            {userMessage(mutation.error)}
          </p>
        )}
      </div>
    </ConfirmModal>
  );
}

export function DurationCorrection({
  finding,
  factor,
  onClose,
}: {
  finding: DurationInsight;
  factor: string;
  onClose: () => void;
}) {
  const [authority] = useState(getSessionVersion);
  const [observedThrough] = useState(finding.observed_through);
  const client = useQueryClient();
  const mutation = useMutation({
    mutationFn: async () => {
      requireSessionVersion(authority);
      await confirmDurationCorrection(finding.id, observedThrough);
      requireSessionVersion(authority);
    },
    onSuccess: async () => {
      onClose();
      await Promise.all([
        client.invalidateQueries({ queryKey: insightKeys }),
        client.invalidateQueries({ queryKey: ["queue-advice"] }),
      ]);
    },
  });
  return (
    <ConfirmModal
      open
      onClose={onClose}
      onConfirm={() => mutation.mutate()}
      busy={mutation.isPending}
      variant="default"
      title={uiText("Apply estimate correction")}
      description={uiText("Multiply matching queue estimates by {value1} on this printer.", {
        value1: factor,
      })}
      confirmLabel={uiText("Apply correction")}
    >
      {mutation.isError && (
        <p role="alert" className="text-sm text-destructive">
          {userMessage(mutation.error)}
        </p>
      )}
    </ConfirmModal>
  );
}
