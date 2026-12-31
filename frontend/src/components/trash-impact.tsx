import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { ConfirmModal, type ConfirmModalProps } from "@/components/ui/confirm-modal";
import { readTrashImpact } from "@/lib/api/models";
import { ApiError } from "@/lib/errors";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import { getSessionVersion } from "@/lib/session-transport";
import type { TrashImpactRead } from "@/types";

const DENIED_STATUSES: readonly number[] = [401, 403];

const isDenied = (error: Error | null) =>
  error instanceof ApiError && DENIED_STATUSES.includes(error.status);

/**
 * Confirm moving Models or source files to Trash, once the reader knows which
 * Multipart Models lose a part. Until that answer arrives nothing can be confirmed;
 * each retry abandons the previous check, so a late answer to it counts for nothing.
 */
export function TrashConfirmModal({
  modelIds = [],
  sourceFileIds = [],
  ...modal
}: Omit<ConfirmModalProps, "children" | "confirmDisabled"> & {
  modelIds?: readonly number[];
  sourceFileIds?: readonly number[];
}) {
  useUiLocale();
  const [attempt, setAttempt] = useState(0);
  const asks = modal.open && modelIds.length + sourceFileIds.length > 0;
  const impact = useQuery({
    queryKey: ["trash-impact", getSessionVersion(), modelIds, sourceFileIds, attempt],
    queryFn: ({ signal }) => readTrashImpact(modelIds, sourceFileIds, signal),
    enabled: asks,
    staleTime: 0,
    gcTime: 0,
    retry: false,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  });
  const known = impact.isSuccess && !impact.isFetching;
  return (
    <ConfirmModal {...modal} confirmDisabled={asks && !known}>
      {asks &&
        (known ? (
          <DependentSets sets={impact.data.multipart_models} />
        ) : (
          <div className="flex flex-wrap items-center justify-between gap-3 text-sm">
            <p role="status" className="min-w-0 flex-1 text-muted-foreground">
              {uiText(
                !impact.isError
                  ? "trash.impact.checking"
                  : isDenied(impact.error)
                    ? "trash.impact.denied"
                    : "trash.impact.unknown",
              )}
            </p>
            <Button
              type="button"
              size="sm"
              variant="outline"
              disabled={modal.busy}
              onClick={() => setAttempt((current) => current + 1)}
            >
              {uiText("Retry")}
            </Button>
          </div>
        ))}
    </ConfirmModal>
  );
}

function DependentSets({ sets }: { sets: TrashImpactRead["multipart_models"] }) {
  if (sets.length === 0) return null;
  return (
    <section className="space-y-2 rounded-md border border-border p-3 text-sm">
      <h3 className="font-medium text-foreground">
        {uiText("trash.impact.usedIn", { count: sets.length })}
      </h3>
      <ul
        aria-label={uiText("trash.impact.usedIn", { count: sets.length })}
        className="max-h-40 space-y-1.5 overflow-y-auto overscroll-contain"
      >
        {sets.map((set) => (
          <li key={set.id}>
            <span className="block wrap-anywhere text-foreground">{set.name}</span>
            <span className="block text-muted-foreground">
              {uiText("trash.impact.parts", {
                available: String(set.available_part_count),
                remaining: String(set.remaining_part_count),
                count: set.part_count,
              })}
            </span>
          </li>
        ))}
      </ul>
      <p className="text-muted-foreground">{uiText("trash.impact.restore")}</p>
    </section>
  );
}
