import { SpoolPicker } from "@/components/spool-picker";
import { uiText } from "@/lib/locale";
import { rowKey, type SpoolPlanNotice, type SpoolPlanRow } from "@/features/printers/spool-plan";
import type { SpoolRead } from "@/types";

function rowLabel(row: SpoolPlanRow): string {
  const tool =
    row.toolIndex === null
      ? uiText("Spool")
      : uiText("Tool {value1}", { value1: String(row.toolIndex) });
  return row.materialType ? `${tool} · ${row.materialType}` : tool;
}

function noticeText(notice: SpoolPlanNotice): string {
  switch (notice.kind) {
    case "unavailable":
      return uiText("Previous spool {value1} is no longer in the inventory.", {
        value1: notice.spoolName
          ? `${notice.spoolName} (#${notice.spoolId})`
          : `#${notice.spoolId}`,
      });
    case "from_report":
    case "previous":
      return uiText(
        notice.kind === "from_report"
          ? "spoolman.selection.reportedHint"
          : "spoolman.selection.plannedHint",
        { spool: notice.spoolName || `#${notice.spoolId}` },
      );
    case "selection_changed":
      return uiText("spoolman.selection.changed", {
        spool: notice.spoolName,
        clear: uiText("No spool"),
      });
  }
}

/** One spool per G-code tool, or one for the whole print, chosen from Spoolman. */
export function PrintSpoolPlanField({
  rows,
  inventory,
  selection,
  notices,
  onChange,
}: {
  rows: readonly SpoolPlanRow[];
  inventory: readonly SpoolRead[];
  selection: Readonly<Record<string, number | null>>;
  notices: Readonly<Record<string, SpoolPlanNotice | null>>;
  onChange: (key: string, spoolId: number | null) => void;
}) {
  return (
    <fieldset className="queue-compose-group">
      <legend className={rows.length === 1 ? "sr-only" : undefined}>{uiText("Spools")}</legend>
      <div className="grid gap-3">
        {rows.map((row) => {
          const key = rowKey(row);
          const notice = notices[key] ?? null;
          return (
            <div key={key} className="grid gap-1">
              <SpoolPicker
                label={rowLabel(row)}
                value={selection[key] ?? null}
                selectionChanged={notice?.kind === "selection_changed"}
                inventory={inventory}
                onChange={(value) => onChange(key, value)}
              />
              {notice && (
                <p
                  role={
                    notice.kind === "from_report" || notice.kind === "previous"
                      ? undefined
                      : "status"
                  }
                  className="text-xs text-muted-foreground"
                >
                  {noticeText(notice)}
                </p>
              )}
            </div>
          );
        })}
      </div>
    </fieldset>
  );
}
