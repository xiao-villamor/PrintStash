import { useMutation, useQueryClient } from "@tanstack/react-query";

import { updateDashboard, type Dashboard, type DashboardPanel } from "@/lib/api/dashboards";

export const DASHBOARDS = ["statistics-dashboards"] as const;
const SAVE_PANELS = ["save-dashboard-panels"] as const;

export function useDashboardSaves() {
  const client = useQueryClient();
  const store = (next: Dashboard) =>
    client.setQueryData<Dashboard[]>(DASHBOARDS, (current) =>
      current?.map((entry) => (entry.id === next.id ? next : entry)),
    );
  const stored = (id: number) =>
    client.getQueryData<Dashboard[]>(DASHBOARDS)?.find((entry) => entry.id === id);

  const savePanels = useMutation({
    mutationKey: SAVE_PANELS,
    scope: { id: SAVE_PANELS[0] },
    mutationFn: ({ id, panels }: { id: number; panels: DashboardPanel[] }) => {
      const base = stored(id);
      if (!base) throw new Error("The dashboard is no longer listed");
      return updateDashboard(id, { panels, expected_updated_at: base.updated_at });
    },
    onMutate: ({ id, panels }) => {
      const current = stored(id);
      if (current) store({ ...current, panels });
    },
    onSuccess: (next) => {
      const waiting = client.isMutating({ mutationKey: SAVE_PANELS }) > 1;
      store(waiting ? { ...next, panels: stored(next.id)?.panels ?? next.panels } : next);
    },
    onError: () => void client.invalidateQueries({ queryKey: DASHBOARDS }),
  });
  return { store, savePanels };
}
