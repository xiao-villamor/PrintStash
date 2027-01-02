import { ErrorState } from "@/components/ui/error-state";
import { inputClasses } from "@/components/ui/input";
import { ApiError, userMessage } from "@/lib/errors";
import { uiText } from "@/lib/locale";
import { cn } from "@/lib/utils";
import type { SlicingEngine } from "@/types/slicing";
import { engineDisplayLabel } from "./engine-preference";
import type { CatalogFailure } from "./queries";
import type { SliceText } from "./text";

export function EngineRefreshFailure({
  text,
  failure,
}: {
  text: SliceText;
  failure: CatalogFailure;
}) {
  const { error, onRetry, retrying } = failure;
  const denied = error instanceof ApiError && (error.status === 401 || error.status === 403);
  return (
    <ErrorState
      layout="inline"
      message={
        denied
          ? userMessage(error)
          : failure.kind === "offline"
            ? text("engineOfflineDraft", { name: failure.name })
            : text("refreshFailed")
      }
      onRetry={onRetry}
      retrying={retrying}
    />
  );
}

interface Props {
  text: SliceText;
  engines: SlicingEngine[];
  current: SlicingEngine | undefined;
  onSelect: (engine: SlicingEngine) => void;
}

export function EnginePicker({ text, engines, current, onSelect }: Props) {
  if (engines.length < 2 && current) return null;
  return (
    <label className="field-label block space-y-1">
      <span className="text-xs font-medium text-muted-foreground">{text("engine")}</span>
      <select
        aria-label={text("engine")}
        className={cn(inputClasses, "h-9 w-full truncate")}
        value={current?.id ?? ""}
        onChange={(event) => {
          const next = engines.find((row) => row.id === event.currentTarget.value);
          if (next) onSelect(next);
        }}
      >
        {!current && (
          <option disabled value="">
            {uiText("Unavailable")}
          </option>
        )}
        {engines.map((row) => (
          <option key={row.id} value={row.id}>
            {engineDisplayLabel(engines, row)} · {row.execution ? text(row.execution) : row.version}
          </option>
        ))}
      </select>
    </label>
  );
}
