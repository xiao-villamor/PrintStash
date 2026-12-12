import { OptionPicker } from "@/components/ui/option-picker";
import { formatGrams } from "@/lib/format";
import { uiText } from "@/lib/locale";
import {
  rowKey,
  spoolLabel,
  type SpoolPlanNotice,
  type SpoolPlanRow,
} from "@/features/printers/spool-plan";
import type { SpoolRead } from "@/types";

const NO_SPOOL = "none";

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
    case "not_loaded":
      return uiText("Spool #{value1} is not loaded on this printer.", {
        value1: String(notice.spoolId),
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
  const options = [
    { value: NO_SPOOL, label: uiText("No spool") } as const,
    ...inventory.map((spool) => ({
      value: spool.id,
      label: spoolLabel(spool),
      description: [
        spool.vendor_name,
        spool.location,
        spool.remaining_weight != null
          ? uiText("{value1} left", { value1: formatGrams(spool.remaining_weight) })
          : null,
      ]
        .filter(Boolean)
        .join(" · "),
    })),
  ];
  return (
    <fieldset className="queue-compose-group">
      <legend>{uiText("Spools")}</legend>
      <div className="grid gap-3">
        {rows.map((row) => {
          const key = rowKey(row);
          const notice = notices[key] ?? null;
          return (
            <div key={key} className="grid gap-1">
              <OptionPicker<number | typeof NO_SPOOL>
                label={rowLabel(row)}
                searchPlaceholder={uiText("Search spools")}
                value={notice?.kind === "selection_changed" ? null : (selection[key] ?? NO_SPOOL)}
                options={options}
                onChange={(value) => onChange(key, value === NO_SPOOL ? null : value)}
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
