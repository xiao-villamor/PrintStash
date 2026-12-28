import { MoreHorizontal } from "lucide-react";

import { ActionMenu } from "@/components/statistics/action-menu";
import { uiText } from "@/lib/locale";

export function DashboardActions({
  onRename,
  onExport,
  onDelete,
}: {
  onRename: () => void;
  onExport: () => void;
  onDelete: () => void;
}) {
  return (
    <ActionMenu
      label={uiText("dashboards.dashboardActions")}
      trigger={{
        variant: "outline",
        size: "icon-sm",
        className: "size-8 pointer-coarse:size-11",
        content: <MoreHorizontal aria-hidden className="size-4" />,
      }}
      actions={[
        { label: uiText("Rename"), run: onRename },
        { label: uiText("Export"), run: onExport },
        {
          label: uiText("dashboards.deleteDashboard"),
          run: onDelete,
          destructive: true,
        },
      ]}
    />
  );
}
