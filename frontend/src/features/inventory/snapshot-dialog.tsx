import { useId, useState } from "react";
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
import { useInventoryText } from "./text";

export function SnapshotDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const text = useInventoryText();
  const id = useId();
  const [rows, setRows] = useState<unknown[]>([]);
  const [reading, setReading] = useState(false);
  const [problem, setProblem] = useState("");
  const preview = useSnapshotPreview();
  const summary = preview.data;
  const write = useSnapshotImport();
  const busy = reading || write.isPending;

  async function read(file: File | undefined) {
    setProblem("");
    setRows([]);
    write.reset();
    preview.reset();
    if (!file) return;
    setReading(true);
    try {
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
      if (result.conflicts.length === 0) setRows(data);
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
    write.mutate(rows, {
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
        if (code === 409) setProblem(text("importConflict"));
        else if (code === 422) setProblem(text("badSnapshot"));
        else setProblem(userMessage(error));
      },
    });
  }

  return (
    <Modal
      open={open}
      onClose={onClose}
      dismissible={!busy}
      title={text("importTitle")}
      footer={
        <>
          <Button variant="outline" type="button" disabled={busy} onClick={onClose}>
            {uiText("Cancel")}
          </Button>
          <Button
            type="button"
            loading={write.isPending}
            disabled={!rows.length || busy}
            onClick={submit}
          >
            {text("importCount", { count: formatNumber(rows.length) })}
          </Button>
        </>
      }
    >
      <div className="space-y-4">
        <p className="text-sm text-muted-foreground">{text("snapshotHelp")}</p>
        <FormField label={text("snapshotFile")} htmlFor={id}>
          <Input
            type="file"
            id={id}
            disabled={busy}
            accept=".json,application/json"
            onChange={(event) => void read(event.target.files?.[0])}
          />
        </FormField>
        {summary && (
          <div role="status" className="space-y-1 text-sm">
            <p>
              {text("snapshotPreview", {
                count: formatNumber(summary.new),
                archived: formatNumber(summary.archived),
                weight: formatNumber(summary.active_grams, { maximumFractionDigits: 3 }),
                unchanged: formatNumber(summary.unchanged),
              })}
            </p>
            {summary.conflicts.length > 0 && (
              <p className="wrap-anywhere">
                {text("importConflict")} {summary.conflicts.map((id) => `#${id}`).join(", ")}
              </p>
            )}
          </div>
        )}
        <p className="text-sm">{text("snapshotNotice")}</p>
        {problem && <ErrorState message={problem} />}
      </div>
    </Modal>
  );
}
