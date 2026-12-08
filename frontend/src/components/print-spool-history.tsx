import { printSpoolLabel } from "@/components/print-spool-plan-state";
import { uiText } from "@/lib/locale";
import type { PrintSpoolHistory, PrintSpoolSnapshot } from "@/types/print-spools";

export function PrintSpoolHistoryDetails({ planned_spools, reported_spools }: PrintSpoolHistory) {
  if (!planned_spools?.length && !reported_spools?.length) return null;
  return (
    <dl className="space-y-1 text-sm">
      {!!planned_spools?.length && (
        <div>
          <dt className="font-medium">{uiText("Planned spools")}</dt>
          {planned_spools.map((spool) => (
            <dd
              key={`${spool.tool_key ?? "legacy"}:${spool.spool_id}`}
              className="text-muted-foreground"
            >
              <SpoolDetails spool={spool} />
            </dd>
          ))}
        </div>
      )}
      {!!reported_spools?.length && (
        <div>
          <dt className="font-medium">{uiText("Reported spools")}</dt>
          {reported_spools.map((spool) => (
            <dd key={`${spool.provider}:${spool.spool_id}`} className="text-muted-foreground">
              <SpoolDetails spool={spool} />
              {" · "}
              {spool.provider === "filaman" ? uiText("FilaMan") : uiText("Spoolman")}
            </dd>
          ))}
        </div>
      )}
    </dl>
  );
}

function SpoolDetails({ spool }: { spool: PrintSpoolSnapshot }) {
  const color = spool.color_hex?.replace(/^#/, "");
  return (
    <>
      {color && /^[\da-f]{6}$/i.test(color) && (
        <span
          className="mr-1.5 inline-block size-2 rounded-full border border-border"
          style={{ backgroundColor: `#${color}` }}
          title={`#${color}`}
        />
      )}
      {[spool.tool_key, printSpoolLabel(spool), spool.material, spool.slot_key]
        .filter(Boolean)
        .join(" · ")}
    </>
  );
}
