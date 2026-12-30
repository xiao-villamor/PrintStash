import { Button } from "@/components/ui/button";
import { EmptyState } from "@/components/ui/empty-state";
import { Printer3D } from "@/components/ui/printer-3d";
import { uiText } from "@/lib/locale";

export function NoPrinters({ onAdd }: { onAdd: (() => void) | null }) {
  return (
    <EmptyState
      icon={Printer3D}
      title={uiText("No printers configured yet.")}
      description={uiText("printers.emptyHelp")}
      action={
        onAdd ? (
          <Button size="xs" onClick={onAdd}>
            {uiText("Add your first printer")}
          </Button>
        ) : undefined
      }
      className="animate-panel-in rounded-lg border border-border bg-card shadow-sm"
    />
  );
}

export function NoMatchingPrinters({ onClear }: { onClear: () => void }) {
  return (
    <EmptyState
      icon={Printer3D}
      title={uiText("No matching printers")}
      action={
        <Button type="button" variant="outline" size="sm" onClick={onClear}>
          {uiText("Clear filters")}
        </Button>
      }
      className="rounded-lg border border-border bg-card"
    />
  );
}
