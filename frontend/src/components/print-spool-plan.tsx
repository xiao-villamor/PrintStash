import { Button } from "@/components/ui/button";
import { OptionPicker } from "@/components/ui/option-picker";
import { printSpoolLabel, type usePrintSpoolPlan } from "@/components/print-spool-plan-state";
import { formatGrams } from "@/lib/format";
import { uiText } from "@/lib/locale";
import { PrintSpoolHistoryDetails } from "./print-spool-history";

export function PrintSpoolPlanFields({
  tools,
  selections,
  choose,
  addTool,
  previous,
  inventory,
  unmatchedTools,
  locations,
}: ReturnType<typeof usePrintSpoolPlan>) {
  const options = [...inventory.values()].map((spool) => ({
    value: spool.id,
    label: printSpoolLabel({ spool_id: spool.id, name: spool.filament_name || spool.name }),
    description: [
      spool.vendor_name,
      spool.location,
      spool.remaining_weight == null ? null : formatGrams(spool.remaining_weight),
    ]
      .filter(Boolean)
      .join(" · "),
  }));
  return (
    <fieldset className="space-y-2">
      <legend className="text-sm font-medium">{uiText("Spools by tool")}</legend>
      {previous && <PrintSpoolHistoryDetails {...previous} />}
      {options.length > 0 ? (
        <>
          {tools.map((tool) => {
            const location = locations.get(tool);
            return (
              <div key={tool} className="space-y-1">
                <OptionPicker
                  label={uiText("Spool for {tool}", { tool })}
                  value={selections.get(tool)?.spool_id ?? null}
                  onChange={(value) => choose(tool, value === 0 ? null : value)}
                  options={[{ value: 0, label: uiText("No spool") }, ...options]}
                />
                {location && (
                  <p className="text-sm text-muted-foreground">
                    {uiText("Current spool location · {location}", { location })}
                  </p>
                )}
                {unmatchedTools.has(tool) && !selections.has(tool) && (
                  <p className="text-sm text-muted-foreground">
                    {uiText("Previous spool could not be matched")}
                  </p>
                )}
              </div>
            );
          })}
          {tools.length < 64 && (
            <Button type="button" size="xs" variant="outline" onClick={addTool}>
              {uiText("Add tool")}
            </Button>
          )}
        </>
      ) : (
        <p className="text-sm text-muted-foreground">{uiText("No spools available")}</p>
      )}
    </fieldset>
  );
}
