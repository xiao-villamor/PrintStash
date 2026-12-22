import { skipToken, useQuery } from "@tanstack/react-query";
import { getJson } from "@/lib/api/request";
import type { DerivativeRead, DerivativeState } from "@/types";
import { derivativeEvidenceKey, useDerivativeEvidenceUpdates } from "./derivative-evidence";

const UNREAD: ReadonlySet<DerivativeState> = new Set(["pending", "queued", "running"]);

export function useFileReading(modelId: number, fileId: number | null): boolean {
  const { data } = useQuery({
    queryKey: derivativeEvidenceKey(fileId, "metadata"),
    queryFn:
      fileId === null
        ? skipToken
        : ({ signal }) =>
            getJson<DerivativeRead[]>(`/api/v1/files/${fileId}/derivatives`, { signal }),
    retry: false,
  });
  useDerivativeEvidenceUpdates(modelId, fileId, "metadata");
  return data?.some((row) => row.kind === "metadata" && UNREAD.has(row.state)) ?? false;
}
