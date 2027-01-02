import { useId, useState } from "react";
import { Checkbox } from "@/components/ui/checkbox";
import { Button } from "@/components/ui/button";
import { ErrorState } from "@/components/ui/error-state";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Modal } from "@/components/ui/modal";
import { isUnknownOutcome, parseApiError, userMessage } from "@/lib/errors";
import { formatNumber } from "@/lib/format";
import { uiText } from "@/lib/locale";
import { toast } from "@/lib/toast";
import { useSnapshotImport, useSnapshotPreview } from "./queries";
import { InventoryTextContext, useLoadedInventoryText, useInventoryText } from "./text";

export function MigrationPreview() {
  const text = useLoadedInventoryText();
  const [open, setOpen] = useState(false);
  if (!text) return null;
  return (
    <InventoryTextContext value={text}>
      <Button type="button" size="sm" variant="outline" onClick={() => setOpen(true)}>
        {text("previewMigration")}
      </Button>
      {open && <SnapshotDialog open connected onClose={() => setOpen(false)} />}
    </InventoryTextContext>
  );
}

export function SnapshotDialog({
  open,
  onClose,
  connected = false,
}: {
  open: boolean;
  onClose: () => void;
  connected?: boolean;
}) {
  const text = useInventoryText();
  const [rows, setRows] = useState<unknown[] | null>([]);
  const [confirmed, setConfirmed] = useState(false);
  const [reading, setReading] = useState(false);
  const [problem, setProblem] = useState("");
  const preview = useSnapshotPreview();
  const summary = preview.data;
  const write = useSnapshotImport();
  const busy = reading || write.isPending;

  async function read(file: File | undefined | null) {
    setProblem("");
    setRows([]);
    setConfirmed(false);
    write.reset();
    preview.reset();
    if (file === undefined) return;
    setReading(true);
    try {
      if (file === null) {
        await preview.mutateAsync(null);
        setRows(null);
        return;
      }
      if (file.size > 8 * 1024 * 1024) {
        setProblem(text("badFile"));
        return;
      }
      const data: unknown = JSON.parse((await file.text()).replace(/^\uFEFF/, ""));
      if (!Array.isArray(data) || data.length === 0 || data.length > 1000) {
        setProblem(text("badFile"));
        return;
      }
      const result = await preview.mutateAsync(data);
      if (connected ? result.switch_token : !result.feeds && result.conflicts.length === 0)
        setRows(data);
    } catch (error) {
      setProblem(
        error instanceof SyntaxError
          ? text("badFile")
          : parseApiError(error).status === 422
            ? text("badSnapshot")
            : userMessage(error),
      );
    } finally {
      setReading(false);
    }
  }

  function submit() {
    if (connected && (!confirmed || !summary?.switch_token)) return;
    const request =
      connected && summary?.switch_token
        ? { snapshot: rows ?? undefined, preview: summary.switch_token }
        : rows;
    if (request === null) return;
    write.mutate(request, {
      onSuccess: (receipt) => {
        toast.success(
          text("imported", {
            created: formatNumber(receipt.created),
            unchanged: formatNumber(receipt.unchanged),
          }),
        );
        onClose();
      },
      onError: (error) => {
        if (isUnknownOutcome(error)) {
          setProblem(text("unconfirmed"));
          return;
        }
        const code = parseApiError(error).status;
        if (code === 409) {
          setConfirmed(false);
          preview.reset();
          setRows([]);
          setProblem(text(connected ? "switchChanged" : "importConflict"));
        } else if (code === 422) setProblem(text("badSnapshot"));
        else setProblem(userMessage(error));
      },
    });
  }

  return (
    <Modal
      open={open}
      onClose={onClose}
      dismissible={!busy}
      title={text(connected ? "previewMigration" : "importTitle")}
      footer={
        <>
          <Button variant="outline" type="button" disabled={busy} onClick={onClose}>
            {connected ? uiText("Close") : uiText("Cancel")}
          </Button>
          {connected && summary?.switch_token && (
            <Button
              type="button"
              disabled={busy || !confirmed || rows?.length === 0}
              loading={write.isPending}
              onClick={submit}
            >
              {text("switchLocal")}
            </Button>
          )}
          {!connected && (
            <Button
              type="button"
              loading={write.isPending}
              disabled={!rows?.length || busy}
              onClick={submit}
            >
              {text("importCount", { count: formatNumber(rows?.length ?? 0) })}
            </Button>
          )}
        </>
      }
    >
      <div className="space-y-4">
        <SnapshotSource connected={connected} busy={busy} read={read} />
        {summary && <SnapshotSummary summary={summary} live={rows === null} />}
        {connected && summary?.switch_token ? (
          <SwitchConsent confirmed={confirmed} onChange={setConfirmed} />
        ) : (
          <p className="text-sm">
            {text(
              connected && summary
                ? "switchBlocked"
                : connected || summary?.feeds
                  ? "previewNotice"
                  : "snapshotNotice",
            )}
          </p>
        )}
        {problem && <ErrorState message={problem} />}
      </div>
    </Modal>
  );
}

function SnapshotSource({
  connected,
  busy,
  read,
}: {
  connected: boolean;
  busy: boolean;
  read: (file: File | null | undefined) => Promise<void>;
}) {
  const text = useInventoryText();
  const id = useId();
  return (
    <>
      {connected && (
        <div className="space-y-2">
          <p className="text-sm">{text("connectedHelp")}</p>
          <Button type="button" variant="outline" disabled={busy} onClick={() => void read(null)}>
            {text("readServer")}
          </Button>
        </div>
      )}
      <p className="text-sm text-muted-foreground">{text("snapshotHelp")}</p>
      <FormField label={text("snapshotFile")} htmlFor={id}>
        <Input
          type="file"
          id={id}
          disabled={busy}
          accept=".json,application/json"
          onChange={(event) => {
            const file = event.target.files?.[0];
            event.target.value = "";
            void read(file);
          }}
        />
      </FormField>
    </>
  );
}

function SwitchConsent({
  confirmed,
  onChange,
}: {
  confirmed: boolean;
  onChange: (checked: boolean) => void;
}) {
  const text = useInventoryText();
  return (
    <label className="flex items-start gap-2 text-sm">
      <span className="shrink-0">
        <Checkbox checked={confirmed} onChange={onChange} ariaLabel={text("switchConsent")} />
      </span>
      {text("switchConsent")}
    </label>
  );
}

function SnapshotSummary({
  summary,
  live,
}: {
  live: boolean;
  summary: NonNullable<ReturnType<typeof useSnapshotPreview>["data"]>;
}) {
  const text = useInventoryText();
  return (
    <div role="status" className="space-y-1 text-sm">
      <p>
        {text(live ? "liveSummary" : summary.feeds ? "connectedSummary" : "snapshotPreview", {
          count: formatNumber(summary.new),
          archived: formatNumber(summary.archived),
          weight: formatNumber(summary.active_grams, { maximumFractionDigits: 3 }),
          unchanged: formatNumber(summary.unchanged),
        })}
      </p>
      {!!summary.tag_hints && <p>{text("tagHints", { count: formatNumber(summary.tag_hints) })}</p>}
      {summary.feeds && (
        <ul className="divide-y">
          {summary.feeds.length === 0 && <li>{text("noFeedLinks")}</li>}
          {summary.feeds.map((feed, index) => (
            <li className="flex flex-wrap justify-between gap-2 py-2" key={index}>
              <span className="wrap-anywhere">
                {feed.printer} · {feed.slot} ·{" "}
                {text("rollReference", { roll: String(feed.spool_id) })}
              </span>
              <span className="font-medium">{text(`feed.${feed.status}`)}</span>
            </li>
          ))}
        </ul>
      )}
      {summary.prints && summary.prints.length > 0 && (
        <section className="pt-3">
          <h3 className="font-medium">{text("activePlans")}</h3>
          <ul className="divide-y">
            {summary.prints.map((plan) => (
              <li
                key={plan.job_id + "-" + plan.tool_index}
                className="flex flex-wrap justify-between gap-2 py-2"
              >
                <span>
                  {text("printReference", { job: String(plan.job_id) })}
                  {plan.tool_index !== null && (
                    <> · {text("toolReference", { tool: String(plan.tool_index) })}</>
                  )}{" "}
                  · {text("rollReference", { roll: String(plan.spool_id) })}
                </span>
                <span className="font-medium">{text(`feed.${plan.status}`)}</span>
              </li>
            ))}
          </ul>
        </section>
      )}
      {summary.conflicts.length > 0 && (
        <p className="wrap-anywhere">
          {text("importConflict")} {summary.conflicts.map((id) => `#${id}`).join(", ")}
        </p>
      )}
    </div>
  );
}
