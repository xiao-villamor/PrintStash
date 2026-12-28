import { useEffect } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { followModel } from "@/lib/events";
import type { DerivativeKind, DerivativeRead, DerivativeState } from "@/types";
import { noticeRefresh } from "./notice-refresh";

type Evidence = Pick<DerivativeRead, "kind" | "state">[] | { state: DerivativeState };

export const UNSETTLED: ReadonlySet<DerivativeState> = new Set(["pending", "queued", "running"]);

export const derivativeEvidenceKey = (fileId: number | null, kind: DerivativeKind) =>
  ["derivative-evidence", fileId, kind] as const;

function isSettled(evidence: Evidence | undefined, kind: DerivativeKind): boolean {
  if (evidence === undefined) return false;
  const states = Array.isArray(evidence)
    ? evidence.filter((row) => row.kind === kind).map((row) => row.state)
    : [evidence.state];
  return !states.some((state) => UNSETTLED.has(state));
}

/**
 * Read evidence again when its derivative changes, or when the subscription is
 * acknowledged before it settled: an earlier change was announced to nobody.
 */
export function useDerivativeEvidenceUpdates(
  modelId: number,
  fileId: number | null,
  kind: DerivativeKind,
) {
  const client = useQueryClient();
  useEffect(() => {
    if (fileId === null) return;
    const queryKey = derivativeEvidenceKey(fileId, kind);
    const refresh = noticeRefresh(client, queryKey);
    const unfollow = followModel(modelId, (notice) => {
      if (
        notice.type === "resync" ||
        notice.type === "derivative_policy" ||
        (notice.type === "subscribed" &&
          !isSettled(client.getQueryData<Evidence>(queryKey), kind)) ||
        (notice.type === "derivative" && notice.file_id === fileId && notice.kind === kind)
      )
        refresh.request();
    });
    return () => {
      refresh.stop();
      unfollow();
    };
  }, [client, modelId, fileId, kind]);
}
