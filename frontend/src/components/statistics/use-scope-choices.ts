import { useQuery } from "@tanstack/react-query";

import type { ScopeChoices } from "@/components/statistics/dashboard-panel";
import { getMetricReport } from "@/lib/api/analytics";
import { searchCollections } from "@/lib/api/taxonomy";
import { useAuth } from "@/lib/auth-context";
import { usePrinters } from "@/lib/queries";
import type { OverviewWindows } from "@/lib/statistics-overview";

/** The printers, collections and materials a panel header can narrow to. */
export function useScopeChoices(windows: OverviewWindows | null): ScopeChoices {
  const { user } = useAuth();
  const printers = usePrinters();
  const collections = useQuery({
    queryKey: ["dashboard-collections"],
    queryFn: ({ signal }) => searchCollections("", "view", null, 50, { signal }),
    staleTime: 60_000,
  });
  const from = windows?.current.from.toISOString();
  const to = windows?.current.to.toISOString();
  const materials = useQuery({
    queryKey: ["dashboard-materials", from, to],
    queryFn: ({ signal }) => getMetricReport("material_consumption", { from, to }, signal),
    staleTime: 60_000,
  });
  const observed =
    materials.data && "rows" in materials.data
      ? materials.data.rows.flatMap((row) =>
          row.keys.material_type ? [String(row.keys.material_type)] : [],
        )
      : [];
  return {
    printers: (printers.data ?? []).map(({ id, name }) => ({ id, name })),
    collections: (collections.data?.items ?? []).map((item) => ({
      id: item.id,
      name: item.display_path,
    })),
    materials: [...new Set(observed)].sort((left, right) => left.localeCompare(right)),
    admin: user?.is_superuser ?? false,
    failures: {
      printers: printers.isError ? () => void printers.refetch() : undefined,
      collections: collections.isError ? () => void collections.refetch() : undefined,
      materials: materials.isError ? () => void materials.refetch() : undefined,
    },
  };
}
