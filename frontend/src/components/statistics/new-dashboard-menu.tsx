import { ChevronDown, Plus } from "lucide-react";

import { ActionMenu } from "@/components/statistics/action-menu";
import { uiText } from "@/lib/locale";

export function NewDashboardMenu({
  autoFocus,
  onCreate,
  onImport,
}: {
  autoFocus: boolean;
  onCreate: () => void;
  onImport: () => void;
}) {
  return (
    <ActionMenu
      label={uiText("dashboards.new")}
      align="start"
      trigger={{
        autoFocus,
        variant: "ghost",
        size: "sm",
        className: "shrink-0 text-muted-foreground pointer-coarse:h-11",
        content: (
          <>
            <Plus aria-hidden className="size-4" />
            {uiText("dashboards.new")}
            <ChevronDown aria-hidden className="size-4" />
          </>
        ),
      }}
      actions={[
        { label: uiText("dashboards.newDashboard"), run: onCreate },
        { label: uiText("dashboards.importTitle"), run: onImport },
      ]}
    />
  );
}
