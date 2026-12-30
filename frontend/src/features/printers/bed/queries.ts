import { queryOptions, useMutation, useQueryClient } from "@tanstack/react-query";

import {
  changeBedLabel,
  createBedLabel,
  getBedLabel,
  removeBedLabel,
  type BedLabel,
  type BedLabelAccess,
} from "@/lib/api/bed-labels";

const labelKey = (printer: number) => ["printers", printer, "bed-label"] as const;

export function bedLabelOptions(printer: number) {
  return queryOptions({
    queryKey: labelKey(printer),
    queryFn: ({ signal }) => getBedLabel(printer, signal),
    staleTime: 0,
  });
}

export function useBedLabelCommands(printer: number) {
  const client = useQueryClient();
  const accept = (label: BedLabel | null) => client.setQueryData(labelKey(printer), label);
  return {
    create: useMutation({
      mutationFn: (access: BedLabelAccess) => createBedLabel(printer, access),
      onSuccess: accept,
    }),
    change: useMutation({
      mutationFn: (access: BedLabelAccess) => changeBedLabel(printer, access),
      onSuccess: accept,
    }),
    remove: useMutation({
      mutationFn: () => removeBedLabel(printer),
      onSuccess: () => accept(null),
    }),
  };
}
