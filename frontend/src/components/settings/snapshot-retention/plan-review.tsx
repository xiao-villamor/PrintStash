import { memo, type ReactNode } from "react";
import { localTimeZoneName } from "@/components/settings/backup-time";
import { formatBytes, formatDateTime } from "@/components/settings/settings-format";
import type { RetentionText } from "@/components/settings/snapshot-retention/text";
import { PERIODS, type Retention } from "@/components/settings/snapshot-retention/use-retention";
import { SettingsNotice } from "@/components/settings-card";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { ConfirmModal } from "@/components/ui/confirm-modal";
import {
  PRUNE_DELAY_HOURS,
  type PrunePreview,
  type PruneReview,
  type RetentionCandidate,
} from "@/lib/api/snapshot-retention";
import { formatNumber } from "@/lib/format";
import type { RetentionPlan } from "@/lib/queries/snapshot-retention";
import { clockTime, useCountdown } from "@/lib/use-countdown";

const Candidates = memo(function Candidates({
  candidates,
  text,
}: {
  candidates: RetentionCandidate[];
  text: RetentionText;
}) {
  return (
    <div
      tabIndex={0}
      role="region"
      aria-label={text("candidates")}
      className="max-h-72 overflow-auto rounded-md border border-border focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
    >
      <table className="w-full text-left text-sm">
        <thead className="sticky top-0 bg-card text-field text-muted-foreground">
          <tr>
            <th scope="col" className="px-3 py-2 font-medium">
              {text("column.created", { zone: localTimeZoneName() })}
            </th>
            <th scope="col" className="px-3 py-2 font-medium">
              {text("column.id")}
            </th>
          </tr>
        </thead>
        <tbody className="divide-y divide-border border-t border-border">
          {candidates.map(({ snapshot_id, created_at }) => (
            <tr key={snapshot_id} className="align-baseline">
              <th scope="row" className="whitespace-nowrap px-3 py-2 font-medium">
                <time dateTime={created_at}>{formatDateTime(created_at)}</time>
              </th>
              <td className="wrap-anywhere px-3 py-2 font-mono text-xs">{snapshot_id}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
});

function PruneFacts({ review, text }: { review: PruneReview; text: RetentionText }) {
  const facts = [
    {
      label: text("prune.stored"),
      value: formatBytes(review.stored_bytes),
      note: text("prune.packs", { count: formatNumber(review.stored_packs) }),
    },
    {
      label: text("prune.marked"),
      value: text("prune.upTo", { size: formatBytes(review.marked_bytes) }),
      note: text("prune.packs", { count: formatNumber(review.marked_packs) }),
    },
    { label: text("prune.new"), value: text("prune.unknown"), note: text("prune.unknown.why") },
  ];
  return (
    <dl className="grid gap-3 rounded-md border border-border p-3 sm:grid-cols-3">
      {facts.map(({ label, value, note }) => (
        <div key={label}>
          <dt className="text-field text-muted-foreground">{label}</dt>
          <dd className="mt-0.5 text-sm font-semibold tabular-nums">{value}</dd>
          <dd className="text-field text-muted-foreground">{note}</dd>
        </div>
      ))}
    </dl>
  );
}

function pruneDetail(prune: PrunePreview, text: RetentionText): string {
  switch (prune.status) {
    case "waiting":
      return text("space.waiting", { date: formatDateTime(prune.ready_at) });
    case "nothing_removed":
      return text("space.nothing_removed", { hours: PRUNE_DELAY_HOURS });
    case "check_required":
      return text("space.check_required", { hours: PRUNE_DELAY_HOURS });
    case "ready":
      return prune.marked_packs > 0
        ? text("space.second")
        : text("space.first", { hours: PRUNE_DELAY_HOURS });
  }
}

function Step({
  title,
  count,
  detail,
  action,
  children,
}: {
  title: string;
  count?: number;
  detail: string;
  action?: ReactNode;
  children?: ReactNode;
}) {
  return (
    <section className="grid gap-3 border-t border-border pt-5">
      <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
        <div className="min-w-0 flex-1 basis-60">
          <h3 className="flex items-center gap-2 text-sm font-semibold">
            {title}
            {count !== undefined && <Badge variant="secondary">{formatNumber(count)}</Badge>}
          </h3>
          <p className="mt-0.5 text-sm text-muted-foreground">{detail}</p>
        </div>
        {action}
      </div>
      {children}
    </section>
  );
}

export function PlanReview({
  name,
  plan: { policy, preview, validUntil },
  retention,
  text,
}: {
  name: string;
  plan: RetentionPlan;
  retention: Retention;
  text: RetentionText;
}) {
  const seconds = useCountdown(validUntil);
  const expired = seconds === 0;
  const {
    forget: { candidates },
    prune,
  } = preview;
  const pruneReview = prune.status === "ready" ? prune : null;
  const kept = [
    ...PERIODS.map((period) => ({ label: text(period), value: policy[period] })),
    { label: text("staying"), value: preview.protected_count },
  ];
  const expiredNote = expired && (
    <p role="alert" className="text-sm text-destructive">
      {text("expired")}
    </p>
  );
  return (
    <div className="grid gap-5">
      {expired ? (
        <SettingsNotice
          role="alert"
          tone="warning"
          title={text("expired")}
          action={
            <Button size="sm" onClick={() => void retention.preview()}>
              {text("again")}
            </Button>
          }
        />
      ) : (
        <p className="text-sm text-muted-foreground">
          {text("valid", { time: clockTime(seconds) })}
        </p>
      )}
      <dl className="grid grid-cols-2 gap-4 sm:grid-cols-4">
        {kept.map(({ label, value }) => (
          <div key={label}>
            <dt className="text-field text-muted-foreground">{label}</dt>
            <dd className="mt-0.5 text-lg font-semibold tabular-nums">{formatNumber(value)}</dd>
          </div>
        ))}
      </dl>
      <Step
        title={text("candidates")}
        count={candidates.length}
        detail={text(candidates.length > 0 ? "candidates.detail" : "candidates.none")}
        action={
          candidates.length > 0 && (
            <Button
              variant="danger"
              size="sm"
              disabled={expired}
              onClick={() => retention.ask("forget")}
            >
              {text("candidates.action")}
            </Button>
          )
        }
      >
        {candidates.length > 0 && <Candidates candidates={candidates} text={text} />}
      </Step>
      <Step
        title={text("space")}
        detail={pruneDetail(prune, text)}
        action={
          <Button
            variant="outline"
            size="sm"
            disabled={expired || pruneReview === null}
            onClick={() => retention.ask("prune")}
          >
            {text("space.action")}
          </Button>
        }
      >
        {pruneReview && <PruneFacts review={pruneReview} text={text} />}
      </Step>
      <ConfirmModal
        open={retention.confirming === "forget"}
        onClose={() => retention.ask(null)}
        onConfirm={() => void retention.cleanUp("forget")}
        confirmDisabled={expired}
        title={text("forget.title", { count: formatNumber(candidates.length) })}
        description={text("forget.description", { name })}
        confirmLabel={text("forget.confirm")}
      >
        <div className="grid gap-3">
          <Candidates candidates={candidates} text={text} />
          {expiredNote}
        </div>
      </ConfirmModal>
      <ConfirmModal
        open={retention.confirming === "prune"}
        onClose={() => retention.ask(null)}
        onConfirm={() => void retention.cleanUp("prune")}
        confirmDisabled={expired}
        title={text("prune.title", { name })}
        description={text("prune.description")}
        confirmLabel={text("prune.confirm")}
      >
        <div className="grid gap-3">
          <p className="text-sm">{pruneDetail(prune, text)}</p>
          {pruneReview && <PruneFacts review={pruneReview} text={text} />}
          {expiredNote}
        </div>
      </ConfirmModal>
    </div>
  );
}
