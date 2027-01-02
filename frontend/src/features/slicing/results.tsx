import { noticeText } from "./notices";
import { useState } from "react";
import { CheckCircle2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { formatDuration, formatGrams, formatNumber } from "@/lib/format";
import { formatMoney } from "@/lib/currency";
import { formatEnergy } from "@/lib/electricity";
import { getErrorMessage } from "@/lib/errors";
import type { SlicePlan, SliceResult, SliceStatus } from "@/types/slicing";
import { inputFields, priceFields, priceInputs } from "./costs";
import { running } from "./queries";
import type { SliceText } from "./text";
import type { useCommands } from "./use-commands";

export type Commands = ReturnType<typeof useCommands>;

interface OutcomeProps {
  text: SliceText;
  status: SliceStatus;
  commands: Commands;
}

export function Estimates({
  text,
  result,
  status,
}: Pick<OutcomeProps, "text" | "status"> & { result: SliceResult }) {
  const { cost, grams, seconds, layers } = result;
  return (
    <>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="inline-flex items-center gap-2 font-semibold" role="status">
          <CheckCircle2 className="size-4 text-success" aria-hidden />
          {text(status.stage)}
        </h2>
        <span className="text-muted-foreground" title={text("layerTotal")}>
          {layers === 1 ? text("layerSingle") : text("layers", { count: formatNumber(layers) })}
        </span>
      </div>
      <dl className="grid grid-cols-3 gap-x-3 gap-y-2 [&_dt]:text-xs [&_dt]:text-muted-foreground [&_dd]:mt-1 [&_dd]:font-mono [&_dd]:text-lg [&_dd]:font-medium [&_dd]:tabular-nums">
        <div>
          <dt>{text("duration")}</dt>
          <dd>{formatDuration(seconds)}</dd>
        </div>
        <div>
          <dt>{text("material")}</dt>
          <dd>{formatGrams(grams)}</dd>
        </div>
        <div>
          <dt>{text("total")}</dt>
          <dd>
            {cost.total === null ? (
              <span aria-label={text("costUnknown")} title={text("costUnknown")}>
                —
              </span>
            ) : (
              formatMoney(cost.total, cost.currency)
            )}
          </dd>
        </div>
      </dl>
    </>
  );
}

export function CostDetails({
  text,
  result,
  target,
}: {
  text: SliceText;
  result: SliceResult;
  target: SlicePlan["target"];
}) {
  const inputs = priceInputs(target);
  const { cost, filament_cost } = result;
  return (
    <div className="space-y-4 p-4">
      <dl className="grid grid-cols-[minmax(0,1.3fr)_minmax(0,1fr)] items-baseline gap-x-3 gap-y-3 wrap-anywhere [&_dd]:text-end [&_dd]:tabular-nums [&_dt]:text-muted-foreground">
        {inputFields.map(
          (key) =>
            inputs[key] && (
              <div className="contents" key={key}>
                <dt>{text(key)}</dt>
                <dd>{inputs[key]}</dd>
              </div>
            ),
        )}
        {priceFields.map(([label, key]) => (
          <div className="contents" key={key}>
            <dt>{text(label)}</dt>
            <dd className="font-mono">{formatMoney(cost[key], cost.currency)}</dd>
          </div>
        ))}
        {cost.energy_kwh !== null && (
          <>
            <dt>{text("energy")}</dt>
            <dd className="font-mono">{formatEnergy(cost.energy_kwh)}</dd>
          </>
        )}
        <dt>{text("presetCost")}</dt>
        <dd className="font-mono">{formatMoney(filament_cost, null)}</dd>
      </dl>
      {cost.total === null && <p>{text("costUnknown")}</p>}
      <p className="text-sm text-muted-foreground">{text("costNote")}</p>
    </div>
  );
}

export function RevisionForm({
  text,
  status,
  commands,
  openRevisions,
}: OutcomeProps & { openRevisions: () => void }) {
  const [label, setLabel] = useState("");
  if (status.stage === "saved")
    return (
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p role="status">{text("savedNote")}</p>
        <Button size="sm" variant="outline" onClick={openRevisions}>
          {text("viewRevisions")}
        </Button>
      </div>
    );
  if (status.stage !== "completed") return null;
  if (status.plan.extras.length) return <p>{text("exportOnly")}</p>;
  return (
    <form
      className="space-y-3"
      onSubmit={(event) => {
        event.preventDefault();
        commands.save(status.id, label);
      }}
    >
      <label className="field-label block space-y-1.5">
        <span>{text("revisionName")}</span>
        <Input
          value={label}
          maxLength={70}
          disabled={Boolean(commands.busy)}
          onChange={(event) => setLabel(event.target.value)}
        />
      </label>
      <p className="text-sm text-muted-foreground">{text("policy")}</p>
      <Button
        className="w-full"
        type="submit"
        disabled={Boolean(commands.busy)}
        loading={commands.busy === "save"}
      >
        {text(commands.busy === "save" ? "saving" : "save")}
      </Button>
    </form>
  );
}

interface NoticeProps {
  text: SliceText;
  status: SliceStatus | null;
  commands: Commands;
}

export function Notices({ status, commands, text }: NoticeProps) {
  const { state } = commands;
  const warnings = new Set([
    ...(status?.plan.warnings ?? []),
    ...(status?.result?.warnings ?? []),
    ...(state.kind === "validated" ? state.warnings : []),
  ]);
  return (
    <>
      {status?.error && (
        <p role="alert" className="text-destructive">
          {getErrorMessage(status.error)}
        </p>
      )}
      {state.kind === "error" && (
        <p role="alert" className="text-destructive">
          {state.message}
        </p>
      )}
      {status?.plan.client_output?.warnings.map((message, index) => (
        <p key={index} className="wrap-anywhere text-muted-foreground">
          {message}
        </p>
      ))}
      {Array.from(warnings, (warning) => (
        <p key={warning} className="text-muted-foreground">
          {noticeText(text, warning)}
        </p>
      ))}
    </>
  );
}

export function Readiness({
  text,
  sequence,
  status,
  commands,
  mixed,
  ready,
  validate,
  enableSupport,
}: NoticeProps & {
  sequence?: { numbers: number[]; index: number } | null;
  mixed: boolean;
  ready: boolean;
  validate: () => void;
  enableSupport: () => void;
}) {
  const { state, busy } = commands;
  const active = running(status);
  const progress = state.kind === "working" ? state.progress : undefined;
  const label =
    progress === "sending"
      ? text("browserUploading")
      : progress !== undefined
        ? text("browserRunning", { value: formatNumber(Math.round(progress)) })
        : busy
          ? text(busy === "save" ? "saving" : busy === "add" ? "adding" : busy)
          : state.kind === "validated"
            ? text("valid")
            : status
              ? text(status.stage)
              : ready && state.kind !== "error"
                ? text("ready")
                : null;
  return (
    <div className="mt-auto shrink-0 space-y-2 border-t px-4 py-3">
      {sequence && (
        <div className="space-y-1">
          <p role="status" className="font-medium tabular-nums">
            {text("allProgress", {
              number: sequence.numbers[sequence.index],
              index: sequence.index + 1,
              total: sequence.numbers.length,
            })}
          </p>
          <p className="text-xs leading-relaxed text-muted-foreground">{text("allNote")}</p>
        </div>
      )}
      {(active || busy || sequence) && (
        <progress
          aria-label={text("progress")}
          max={100}
          value={progress !== undefined && progress !== "sending" ? progress : undefined}
          className="block h-1.5 w-full accent-primary"
        />
      )}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span role="status" className="font-medium">
          {label}
        </span>
        {!active && !sequence && (
          <Button size="sm" variant="outline" disabled={!ready} onClick={validate}>
            {text("check")}
          </Button>
        )}
      </div>
      <Notices text={text} commands={commands} status={status} />
      {ready &&
        status?.stage === "failed" &&
        status.error === "slicing_needs_support" &&
        !status.plan.configuration.settings.enable_support && (
          <Button size="sm" variant="outline" onClick={enableSupport}>
            {text(
              status.plan.configuration.settings.support_type === "tree(auto)"
                ? "enableTree"
                : "enableNormal",
            )}
          </Button>
        )}
      {mixed && <p className="text-muted-foreground">{text("extraNotice")}</p>}
    </div>
  );
}
