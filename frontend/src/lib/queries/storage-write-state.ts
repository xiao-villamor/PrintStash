import { queryOptions } from "@tanstack/react-query";
import { getStorageWriteState } from "@/lib/api/config";

export const storageWriteStateKey = ["storage", "write-state"] as const;

/** Whether the Vault accepts new files, read by Home and refreshed by root enrollment. */
export function storageWriteStateOptions(userId: number | undefined) {
  return queryOptions({
    queryKey: [...storageWriteStateKey, userId],
    queryFn: async ({ signal }) => (await getStorageWriteState({ signal })).state,
  });
}
